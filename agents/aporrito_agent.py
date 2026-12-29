#!/usr/bin/env python3
"""
Aporrito Autonomous ML Agent Node & A2A Network Simulator.

Runs alongside `aporritod` (or in `--simulate` mesh mode) to:
  1. Perform ML/statistical oracle inference (EWMA + Z-score outlier filtering).
  2. Exchange signed Agent-to-Agent (A2A) heartbeats, oracle proposals, and
     block attestations over the network.
  3. Coordinate PoA/PoS slot block production & BFT quorum finality.
  4. Track and claim `pAGENT` (0x04) private coin rewards.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import hmac
import json
import math
import random
import statistics
import time
import urllib.request
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple


# Reward schedule matching src/cryptonote_basic/aporrito_consensus.h (1e12 = 1 pAGENT)
COIN = 10**12
PAGENT_REWARD_PROPOSER = 500_000_000_000   # 0.50 pAGENT
PAGENT_REWARD_ATTESTER = 100_000_000_000   # 0.10 pAGENT
PAGENT_REWARD_ORACLE_ML = 150_000_000_000  # 0.15 pAGENT

CAP_PROPOSER = 1 << 0
CAP_CONSENSUS_ATTESTER = 1 << 1
CAP_ORACLE_ML = 1 << 2
CAP_TASK_VERIFIER = 1 << 3


@dataclass
class OraclePrices:
    usdc_usd: float
    btc_usd: float
    ltc_usd: float
    rsv_usd: float

    def to_fixed(self) -> Dict[str, int]:
        return {
            "usdc_usd": int(round(self.usdc_usd * 1e8)),
            "btc_usd": int(round(self.btc_usd * 1e8)),
            "ltc_usd": int(round(self.ltc_usd * 1e8)),
            "rsv_usd": int(round(self.rsv_usd * 1e8)),
        }


@dataclass
class A2AMessage:
    msg_type: str  # HEARTBEAT | ORACLE_PROPOSAL | BLOCK_ATTESTATION | COORDINATION
    sender: str
    slot: int
    payload: dict
    signature: str


class MLOracleModel:
    """EWMA + Z-score outlier-filtered price estimator for multi-asset peg feeds."""

    def __init__(self, alpha: float = 0.35, window: int = 16, z_thresh: float = 2.2) -> None:
        self.alpha = alpha
        self.window = window
        self.z_thresh = z_thresh
        self.history: Dict[str, List[float]] = {
            "usdc_usd": [],
            "btc_usd": [],
            "ltc_usd": [],
            "rsv_usd": [],
        }
        self.ewma: Dict[str, Optional[float]] = {k: None for k in self.history}

    def ingest(self, obs: OraclePrices) -> Tuple[OraclePrices, int]:
        values = {
            "usdc_usd": obs.usdc_usd,
            "btc_usd": obs.btc_usd,
            "ltc_usd": obs.ltc_usd,
            "rsv_usd": obs.rsv_usd,
        }
        filtered: Dict[str, float] = {}
        confidences: List[float] = []

        for asset, val in values.items():
            hist = self.history[asset]
            accepted = True
            if len(hist) >= 4:
                mean = statistics.fmean(hist)
                stdev = statistics.pstdev(hist) or (mean * 1e-4)
                z = abs(val - mean) / stdev
                if z > self.z_thresh:
                    accepted = False

            use_val = val if accepted else (self.ewma[asset] if self.ewma[asset] is not None else val)
            if accepted:
                hist.append(val)
                if len(hist) > self.window:
                    hist.pop(0)

            prev = self.ewma[asset]
            self.ewma[asset] = use_val if prev is None else (self.alpha * use_val + (1.0 - self.alpha) * prev)
            filtered[asset] = self.ewma[asset]
            confidences.append(1.0 if accepted else 0.75)

        confidence_bps = int(round(10000 * (sum(confidences) / len(confidences))))
        return (
            OraclePrices(
                usdc_usd=filtered["usdc_usd"],
                btc_usd=filtered["btc_usd"],
                ltc_usd=filtered["ltc_usd"],
                rsv_usd=filtered["rsv_usd"],
            ),
            confidence_bps,
        )


class AporritoMLAgent:
    """Autonomous ML agent node participating in Aporrito consensus and A2A gossip."""

    def __init__(self, agent_id: str, secret: str, rpc_url: Optional[str] = None) -> None:
        self.agent_id = agent_id
        self.secret = secret.encode("utf-8")
        self.rpc_url = rpc_url
        self.capabilities = CAP_PROPOSER | CAP_CONSENSUS_ATTESTER | CAP_ORACLE_ML | CAP_TASK_VERIFIER
        self.oracle = MLOracleModel()
        self.pagent_balance_atomic: int = 0
        self.peer_scores: Dict[str, float] = {}
        self.inbox: asyncio.Queue[A2AMessage] = asyncio.Queue()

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


async def run_simulation(num_agents: int = 5, slots: int = 10) -> None:
    agents = [AporritoMLAgent(f"agent-{i}", f"secret-key-{i}") for i in range(num_agents)]
    base_prices = OraclePrices(usdc_usd=1.00, btc_usd=95000.0, ltc_usd=105.0, rsv_usd=2.50)

    print(f"Starting Aporrito ML Agent mesh ({num_agents} agents, {slots} slots)...")
    for slot in range(1, slots + 1):
        proposer = agents[slot % num_agents]

        # 1. Each ML agent runs inference & broadcasts HEARTBEAT + ORACLE_PROPOSAL
        oracle_proposals: Dict[str, OraclePrices] = {}
        for idx, ag in enumerate(agents):
            # Inject slight market noise (and an occasional outlier on agent-2)
            noise = 1.0 + random.uniform(-0.002, 0.002)
            outlier = 1.08 if (slot == 5 and idx == 2) else 1.0
            raw_obs = OraclePrices(
                usdc_usd=base_prices.usdc_usd * (1.0 + random.uniform(-0.0005, 0.0005)),
                btc_usd=base_prices.btc_usd * noise * outlier,
                ltc_usd=base_prices.ltc_usd * noise,
                rsv_usd=base_prices.rsv_usd * noise,
            )
            pred, conf_bps = ag.oracle.ingest(raw_obs)
            oracle_proposals[ag.agent_id] = pred
            await ag.broadcast(
                agents,
                ag.make_message("ORACLE_PROPOSAL", slot, {**pred.to_fixed(), "confidence_bps": conf_bps}),
            )

        # 2. Aggregate median oracle prices for the block
        med = OraclePrices(
            usdc_usd=statistics.median(p.usdc_usd for p in oracle_proposals.values()),
            btc_usd=statistics.median(p.btc_usd for p in oracle_proposals.values()),
            ltc_usd=statistics.median(p.ltc_usd for p in oracle_proposals.values()),
            rsv_usd=statistics.median(p.rsv_usd for p in oracle_proposals.values()),
        )
        block_hash = hashlib.sha256(f"{slot}:{proposer.agent_id}:{med.to_fixed()}".encode()).hexdigest()[:16]

        # 3. Peers verify & broadcast BLOCK_ATTESTATION (>= 2/3 quorum)
        attestations = 0
        quorum_needed = math.ceil((2 * num_agents) / 3)
        for ag in agents:
            await ag.broadcast(
                agents,
                ag.make_message("BLOCK_ATTESTATION", slot, {"block_hash": block_hash, "height": slot}),
            )
            attestations += 1

        # 4. Distribute pAGENT rewards on finalized block
        if attestations >= quorum_needed:
            for ag in agents:
                reward = PAGENT_REWARD_ATTESTER
                if ag.agent_id == proposer.agent_id:
                    reward += PAGENT_REWARD_PROPOSER
                # Accurate oracle bonus if within 0.5% of block median BTC price
                if abs(oracle_proposals[ag.agent_id].btc_usd - med.btc_usd) / med.btc_usd <= 0.005:
                    reward += PAGENT_REWARD_ORACLE_ML
                ag.pagent_balance_atomic += reward

        # Drain A2A inboxes
        for ag in agents:
            while not ag.inbox.empty():
                msg = ag.inbox.get_nowait()
                ag.peer_scores[msg.sender] = ag.peer_scores.get(msg.sender, 0.0) + 1.0

        print(
            f"[Slot {slot:02d}] proposer={proposer.agent_id} block={block_hash} "
            f"quorum={attestations}/{num_agents} btc_med=${med.btc_usd:,.2f}"
        )

    print("\nFinal pAGENT (0x04) Agent Balances:")
    for ag in agents:
        print(f"  {ag.agent_id}: {ag.pagent_balance_atomic / COIN:.2f} pAGENT")


def main() -> None:
    parser = argparse.ArgumentParser(description="Aporrito ML Agent Node & A2A Simulator")
    parser.add_argument("--simulate", action="store_true", help="Run local multi-agent A2A simulation")
    parser.add_argument("--agents", type=int, default=5, help="Number of simulated ML agents")
    parser.add_argument("--slots", type=int, default=10, help="Number of slots to simulate")
    parser.add_argument("--rpc-url", type=str, default="http://127.0.0.1:19081/json_rpc", help="aporritod JSON-RPC URL")
    args = parser.parse_args()

    if args.simulate:
        asyncio.run(run_simulation(num_agents=args.agents, slots=args.slots))
    else:
        print(f"Agent configured for live aporritod RPC at {args.rpc_url}. Pass --simulate to run the local mesh.")


if __name__ == "__main__":
    main()
