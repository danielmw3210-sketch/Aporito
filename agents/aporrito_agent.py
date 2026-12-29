#!/usr/bin/env python3
"""
Aporrito Autonomous ML Agent Node, Kraken Trader, Profit-to-Mint & A2A Gossip Runner.

Operates an Aporrito PoA/PoS node under the operator's PoA validator identity:
  1. Runs ML oracle inference (IsolationForest anomaly rejection + Ridge/PyTorch smoothing).
  2. Trades spot pairs (XBTUSD, LTCUSD, USDCUSD) on Kraken (live or paper mode).
  3. On winning trades, mints the profited pegged asset (pBTC, pLTC, pUSDC) subject to
     over-collateralized Reserve Ratio (R > 400%) and per-asset caps.
  4. Learns online from realized PnL (PyTorch TradingPolicyNet + SGDRegressor) and
     gossips signed model weights over the A2A mesh (reputation-weighted FedAvg).
  5. Produces & attests PoA/PoS blocks and earns `pAGENT` (0x04) rewards.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import hmac
import json
import math
import os
import random
import statistics
import urllib.request
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

import numpy as np
import torch
import torch.nn as nn
from sklearn.ensemble import IsolationForest
from sklearn.linear_model import Ridge

from gossip_learner import OnlineGossipLearner
from kraken_trader import KrakenAgentTrader, KrakenClient


# Reward schedule matching src/cryptonote_basic/aporrito_consensus.h (1e12 = 1 pAGENT)
COIN = 10**12
PAGENT_REWARD_PROPOSER = 500_000_000_000   # 0.50 pAGENT
PAGENT_REWARD_ATTESTER = 100_000_000_000   # 0.10 pAGENT
PAGENT_REWARD_ORACLE_ML = 150_000_000_000  # 0.15 pAGENT

CAP_PROPOSER = 1 << 0
CAP_CONSENSUS_ATTESTER = 1 << 1
CAP_ORACLE_ML = 1 << 2
CAP_TASK_VERIFIER = 1 << 3

RESERVE_RATIO_MIN_PCT = 400.0
PBTC_CAP_PCT = 35.0
PLTC_CAP_PCT = 20.0

ASSETS = ("usdc_usd", "btc_usd", "ltc_usd", "rsv_usd")
KRAKEN_PAIRS = ("XBTUSD", "LTCUSD", "USDCUSD")


@dataclass
class OraclePrices:
    usdc_usd: float
    btc_usd: float
    ltc_usd: float
    rsv_usd: float

    def to_array(self) -> np.ndarray:
        return np.array([self.usdc_usd, self.btc_usd, self.ltc_usd, self.rsv_usd], dtype=np.float64)

    def to_fixed(self) -> Dict[str, int]:
        return {
            "usdc_usd": int(round(self.usdc_usd * 1e8)),
            "btc_usd": int(round(self.btc_usd * 1e8)),
            "ltc_usd": int(round(self.ltc_usd * 1e8)),
            "rsv_usd": int(round(self.rsv_usd * 1e8)),
        }


@dataclass
class A2AMessage:
    msg_type: str  # HEARTBEAT | ORACLE_PROPOSAL | BLOCK_ATTESTATION | GOSSIP_WEIGHTS
    sender: str
    slot: int
    payload: dict
    signature: str


class PegReserveLedger:
    """Tracks on-chain RSV reserve and pegged asset supplies (pUSDC, pBTC, pLTC, pAGENT)."""

    def __init__(self, initial_rsv: float = 500_000.0) -> None:
        self.supply: Dict[str, float] = {
            "RSV": initial_rsv,
            "pUSDC": 10_000.0,
            "pBTC": 0.25,
            "pLTC": 50.0,
            "pAGENT": 0.0,
        }

    def reserve_ratio_pct(self, prices: OraclePrices) -> float:
        liabilities = (
            self.supply["pUSDC"] * prices.usdc_usd
            + self.supply["pBTC"] * prices.btc_usd
            + self.supply["pLTC"] * prices.ltc_usd
        )
        if liabilities <= 0:
            return float("inf")
        reserve_usd = self.supply["RSV"] * prices.rsv_usd
        return (reserve_usd / liabilities) * 100.0

    def try_mint_profit_peg(self, ticker: str, amount_asset: float, prices: OraclePrices) -> bool:
        """Mint profited pegged asset if R > 400% and per-asset liability cap holds."""
        if amount_asset <= 0 or ticker not in ("pUSDC", "pBTC", "pLTC"):
            return False

        # Simulate post-mint state
        next_supply = dict(self.supply)
        next_supply[ticker] += amount_asset
        liabilities = (
            next_supply["pUSDC"] * prices.usdc_usd
            + next_supply["pBTC"] * prices.btc_usd
            + next_supply["pLTC"] * prices.ltc_usd
        )
        reserve_usd = next_supply["RSV"] * prices.rsv_usd
        if liabilities > 0 and (reserve_usd / liabilities) * 100.0 < RESERVE_RATIO_MIN_PCT:
            return False

        if ticker == "pBTC" and liabilities > 0:
            if ((next_supply["pBTC"] * prices.btc_usd) / liabilities) * 100.0 > PBTC_CAP_PCT:
                return False
        if ticker == "pLTC" and liabilities > 0:
            if ((next_supply["pLTC"] * prices.ltc_usd) / liabilities) * 100.0 > PLTC_CAP_PCT:
                return False

        self.supply[ticker] = next_supply[ticker]
        return True


class OracleConfidenceNet(nn.Module):
    """Lightweight PyTorch MLP scoring multi-asset price vector consistency [0, 1]."""

    def __init__(self, in_features: int = 4) -> None:
        super().__init__()
        self.net = nn.Sequential(
            nn.Linear(in_features, 16),
            nn.ReLU(),
            nn.Linear(16, 8),
            nn.ReLU(),
            nn.Linear(8, 1),
            nn.Sigmoid(),
        )

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return self.net(x)


class MLOracleModel:
    """
    Hybrid ML oracle engine:
      - scikit-learn IsolationForest detects multi-asset cross-feed anomalies.
      - scikit-learn Ridge regression + EWMA forecasts/smooths each asset feed.
      - PyTorch OracleConfidenceNet scores normalized price deviations.
    """

    def __init__(self, alpha: float = 0.35, window: int = 24) -> None:
        self.alpha = alpha
        self.window = window
        self.history: List[np.ndarray] = []
        self.ewma: Optional[np.ndarray] = None
        self.anomaly_detector = IsolationForest(contamination=0.1, random_state=42)
        self.regressors = [Ridge(alpha=1.0) for _ in range(len(ASSETS))]
        self.confidence_net = OracleConfidenceNet(in_features=len(ASSETS))
        self.confidence_net.eval()

    def ingest(self, obs: OraclePrices) -> Tuple[OraclePrices, int, bool]:
        vec = obs.to_array()
        is_anomaly = False

        if len(self.history) >= 8:
            hist_mat = np.vstack(self.history)
            self.anomaly_detector.fit(hist_mat)
            if self.anomaly_detector.predict(vec.reshape(1, -1))[0] == -1:
                is_anomaly = True

        if is_anomaly and self.ewma is not None:
            filtered = self.ewma.copy()
        else:
            if len(self.history) >= 6:
                hist_mat = np.vstack(self.history)
                X = np.arange(len(hist_mat), dtype=np.float64).reshape(-1, 1)
                next_x = np.array([[float(len(hist_mat))]], dtype=np.float64)
                ridge_pred = np.array(
                    [self.regressors[i].fit(X, hist_mat[:, i]).predict(next_x)[0] for i in range(len(ASSETS))]
                )
                blended = 0.7 * vec + 0.3 * ridge_pred
            else:
                blended = vec

            self.ewma = blended if self.ewma is None else (self.alpha * blended + (1.0 - self.alpha) * self.ewma)
            filtered = self.ewma.copy()
            self.history.append(vec)
            if len(self.history) > self.window:
                self.history.pop(0)

        with torch.no_grad():
            rel_dev = np.abs(vec - filtered) / np.maximum(filtered, 1e-8)
            t_in = torch.tensor(rel_dev, dtype=torch.float32).unsqueeze(0)
            nn_score = float(self.confidence_net(t_in).item())

        base_conf = 0.65 if is_anomaly else 0.95
        confidence_bps = int(round(10000 * min(1.0, max(0.1, 0.7 * base_conf + 0.3 * nn_score))))

        return (
            OraclePrices(
                usdc_usd=float(filtered[0]),
                btc_usd=float(filtered[1]),
                ltc_usd=float(filtered[2]),
                rsv_usd=float(filtered[3]),
            ),
            confidence_bps,
            is_anomaly,
        )


class AporritoMLAgent:
    """Autonomous ML agent node: PoA/PoS validator + Kraken trader + online gossip learner."""

    def __init__(
        self,
        agent_id: str,
        poa_pubkey: str,
        secret: str,
        rpc_url: Optional[str] = None,
        kraken_live: bool = False,
        seed: int = 42,
    ) -> None:
        self.agent_id = agent_id
        self.poa_pubkey = poa_pubkey
        self.secret = secret.encode("utf-8")
        self.rpc_url = rpc_url
        self.capabilities = CAP_PROPOSER | CAP_CONSENSUS_ATTESTER | CAP_ORACLE_ML | CAP_TASK_VERIFIER
        self.oracle = MLOracleModel()
        self.trader = KrakenAgentTrader(agent_id, KrakenClient(paper=not kraken_live))
        self.learner = OnlineGossipLearner(agent_id, seed=seed)
        self.pagent_balance_atomic: int = 0
        self.peer_scores: Dict[str, float] = {}
        self.inbox: asyncio.Queue[A2AMessage] = asyncio.Queue()
        self._last_features: Dict[str, np.ndarray] = {}

    def sign(self, payload: dict) -> str:
        raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hmac.new(self.secret, raw, hashlib.sha256).hexdigest()

    def make_message(self, msg_type: str, slot: int, payload: dict) -> A2AMessage:
        return A2AMessage(
            msg_type=msg_type,
            sender=self.agent_id,
            slot=slot,
            payload=payload,
            signature=self.sign({"msg_type": msg_type, "slot": slot, **payload}),
        )

    def rpc_call(self, method: str, params: Optional[dict] = None) -> dict:
        if not self.rpc_url:
            raise RuntimeError("No rpc_url configured")
        body = json.dumps({"jsonrpc": "2.0", "id": "0", "method": method, "params": params or {}}).encode("utf-8")
        req = urllib.request.Request(self.rpc_url, data=body, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=5) as resp:
            return json.loads(resp.read().decode("utf-8"))

    async def broadcast(self, peers: List["AporritoMLAgent"], msg: A2AMessage) -> None:
        for peer in peers:
            await peer.inbox.put(msg)


async def run_simulation(
    num_agents: int = 5,
    slots: int = 16,
    poa_pubkey: str = "poa-operator-pubkey-0001",
    poa_secret: str = "poa-operator-secret",
    kraken_live: bool = False,
) -> None:
    agents = [
        AporritoMLAgent(
            agent_id=f"agent-{i}",
            poa_pubkey=poa_pubkey,
            secret=f"{poa_secret}-{i}",
            kraken_live=kraken_live,
            seed=100 + i,
        )
        for i in range(num_agents)
    ]
    ledger = PegReserveLedger(initial_rsv=500_000.0)
    # Simulated evolving spot market prices (random walk with drift)
    market = OraclePrices(usdc_usd=1.00, btc_usd=95000.0, ltc_usd=105.0, rsv_usd=2.50)

    print(
        f"Starting Aporrito PoA Agent Swarm ({num_agents} agents, {slots} slots, "
        f"PoA={poa_pubkey[:16]}...) [numpy={np.__version__}, torch={torch.__version__}]"
    )

    for slot in range(1, slots + 1):
        # Evolve market prices
        market = OraclePrices(
            usdc_usd=market.usdc_usd * (1.0 + random.uniform(-0.0003, 0.0003)),
            btc_usd=market.btc_usd * (1.0 + random.uniform(-0.004, 0.0055)),
            ltc_usd=market.ltc_usd * (1.0 + random.uniform(-0.005, 0.006)),
            rsv_usd=market.rsv_usd * (1.0 + random.uniform(-0.002, 0.003)),
        )
        proposer = agents[slot % num_agents]

        # 1. ML Oracle Inference & ORACLE_PROPOSAL broadcast
        oracle_proposals: Dict[str, OraclePrices] = {}
        anomalies: List[str] = []
        for idx, ag in enumerate(agents):
            noise = 1.0 + random.uniform(-0.0015, 0.0015)
            outlier = 1.12 if (slot == 10 and idx == 2) else 1.0
            raw_obs = OraclePrices(
                usdc_usd=market.usdc_usd * (1.0 + random.uniform(-0.0003, 0.0003)),
                btc_usd=market.btc_usd * noise * outlier,
                ltc_usd=market.ltc_usd * noise,
                rsv_usd=market.rsv_usd * noise,
            )
            pred, conf_bps, is_anomaly = ag.oracle.ingest(raw_obs)
            if is_anomaly:
                anomalies.append(ag.agent_id)
            oracle_proposals[ag.agent_id] = pred
            await ag.broadcast(
                agents,
                ag.make_message("ORACLE_PROPOSAL", slot, {**pred.to_fixed(), "confidence_bps": conf_bps}),
            )

        # 2. Aggregate median oracle prices
        med = OraclePrices(
            usdc_usd=statistics.median(p.usdc_usd for p in oracle_proposals.values()),
            btc_usd=statistics.median(p.btc_usd for p in oracle_proposals.values()),
            ltc_usd=statistics.median(p.ltc_usd for p in oracle_proposals.values()),
            rsv_usd=statistics.median(p.rsv_usd for p in oracle_proposals.values()),
        )
        block_hash = hashlib.sha256(f"{slot}:{proposer.agent_id}:{poa_pubkey}:{med.to_fixed()}".encode()).hexdigest()[:16]

        # 3. Kraken Trading, Profit-to-Mint & Online Learning
        minted_events: List[str] = []
        pair_prices = {"XBTUSD": market.btc_usd, "LTCUSD": market.ltc_usd, "USDCUSD": market.usdc_usd}
        for ag in agents:
            pair = KRAKEN_PAIRS[(slot + int(ag.agent_id.split("-")[1])) % len(KRAKEN_PAIRS)]
            px = pair_prices[pair]
            feats = ag.learner.extract_features(px)
            signal, conf = ag.learner.predict_action(feats)
            # Encourage initial exploration in early slots
            if slot <= 4 and pair not in ag.trader.open_positions:
                signal, conf = 1, 0.65

            if signal == 1 and pair not in ag.trader.open_positions:
                ag._last_features[pair] = feats

            trade_res = await ag.trader.step(pair, signal, conf, px, slot)
            if trade_res is not None:
                train_feats = ag._last_features.get(pair, feats)
                ag.learner.learn_from_trade(train_feats, trade_res.realized_profit_usd)
                if trade_res.realized_profit_asset > 0:
                    if ledger.try_mint_profit_peg(trade_res.asset_ticker, trade_res.realized_profit_asset, med):
                        trade_res.minted_peg_amount = trade_res.realized_profit_asset
                        ag.trader.minted_assets[trade_res.asset_ticker] += trade_res.realized_profit_asset
                        minted_events.append(
                            f"{ag.agent_id}:+{trade_res.minted_peg_amount:.6f} {trade_res.asset_ticker}"
                        )

        # 4. A2A Model Weight Gossip every 4 slots
        if slot % 4 == 0:
            for ag in agents:
                weights = ag.learner.export_gossip_weights()
                await ag.broadcast(
                    agents,
                    ag.make_message("GOSSIP_WEIGHTS", slot, {"win_rate": ag.learner.win_rate, "weights": weights}),
                )

        # 5. PoA Quorum Attestation & pAGENT Rewards
        attestations = 0
        quorum_needed = math.ceil((2 * num_agents) / 3)
        for ag in agents:
            await ag.broadcast(
                agents,
                ag.make_message("BLOCK_ATTESTATION", slot, {"block_hash": block_hash, "height": slot, "poa": poa_pubkey}),
            )
            attestations += 1

        if attestations >= quorum_needed:
            for ag in agents:
                reward = PAGENT_REWARD_ATTESTER
                if ag.agent_id == proposer.agent_id:
                    reward += PAGENT_REWARD_PROPOSER
                if abs(oracle_proposals[ag.agent_id].btc_usd - med.btc_usd) / med.btc_usd <= 0.005:
                    reward += PAGENT_REWARD_ORACLE_ML
                ag.pagent_balance_atomic += reward
                ledger.supply["pAGENT"] += reward / COIN

        # 6. Drain A2A inboxes & run FedAvg gossip merge
        for ag in agents:
            peer_weights: List[Tuple[float, dict]] = []
            while not ag.inbox.empty():
                msg = ag.inbox.get_nowait()
                ag.peer_scores[msg.sender] = ag.peer_scores.get(msg.sender, 0.0) + 1.0
                if msg.msg_type == "GOSSIP_WEIGHTS" and msg.sender != ag.agent_id:
                    score = max(0.1, float(msg.payload.get("win_rate", 0.5)))
                    peer_weights.append((score, msg.payload["weights"]))
            if peer_weights:
                ag.learner.merge_gossip_weights(peer_weights)

        r_pct = ledger.reserve_ratio_pct(med)
        anom_note = f" anomalies={anomalies}" if anomalies else ""
        mint_note = f" minted=[{', '.join(minted_events)}]" if minted_events else ""
        print(
            f"[Slot {slot:02d}] proposer={proposer.agent_id} block={block_hash} "
            f"quorum={attestations}/{num_agents} btc=${med.btc_usd:,.2f} R={r_pct:.1f}%{anom_note}{mint_note}"
        )

    print("\nFinal Agent Summary (PoA Node + Kraken Profit-Mint + Gossip Learning):")
    for ag in agents:
        minted_str = ", ".join(f"{k}={v:.6f}" for k, v in ag.trader.minted_assets.items() if v > 0) or "none"
        print(
            f"  {ag.agent_id}: pAGENT={ag.pagent_balance_atomic / COIN:.2f} | "
            f"PnL=${ag.trader.total_realized_usd:+.2f} | Minted=[{minted_str}] | "
            f"WinRate={ag.learner.win_rate*100:.0f}% | GossipRounds={ag.learner.gossip_rounds}"
        )
    print(f"\nProtocol Supply: {ledger.supply}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Aporrito ML Agent Node, Kraken Trader & A2A Gossip Runner")
    parser.add_argument("--simulate", action="store_true", help="Run local multi-agent PoA + Kraken + Gossip simulation")
    parser.add_argument("--agents", type=int, default=5, help="Number of autonomous ML agents")
    parser.add_argument("--slots", type=int, default=16, help="Number of slots to simulate")
    parser.add_argument(
        "--poa-pubkey",
        type=str,
        default=os.environ.get("APORRITO_POA_PUBKEY", "poa-operator-pubkey-0001"),
        help="Your PoA validator public key",
    )
    parser.add_argument(
        "--poa-secret",
        type=str,
        default=os.environ.get("APORRITO_POA_SECRET", "poa-operator-secret"),
        help="Your PoA validator signing secret",
    )
    parser.add_argument("--kraken-live", action="store_true", help="Use live Kraken API (requires KRAKEN_API_KEY/SECRET)")
    parser.add_argument("--rpc-url", type=str, default="http://127.0.0.1:19081/json_rpc", help="aporritod JSON-RPC URL")
    args = parser.parse_args()

    if args.simulate:
        asyncio.run(
            run_simulation(
                num_agents=args.agents,
                slots=args.slots,
                poa_pubkey=args.poa_pubkey,
                poa_secret=args.poa_secret,
                kraken_live=args.kraken_live,
            )
        )
    else:
        print(
            f"Agent configured for live aporritod RPC at {args.rpc_url} "
            f"(PoA={args.poa_pubkey}, kraken_live={args.kraken_live}). Pass --simulate to run the local mesh."
        )


if __name__ == "__main__":
    main()
