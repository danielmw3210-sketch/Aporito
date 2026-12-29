#!/usr/bin/env python3
"""
Online ML Learner & A2A Gossip Weight Aggregator (PyTorch + scikit-learn).

Each Aporrito agent:
  1. Extracts rolling market features (returns, volatility, momentum, z-score).
  2. Predicts trade action (buy / hold / sell) with a PyTorch TradingPolicyNet.
  3. Learns online from realized Kraken trade outcomes via AdamW + replay buffer.
  4. Broadcasts signed model weights over A2A gossip and merges peer weights
     using reputation-weighted FedAvg (filtering anomalous weight norms).
"""

from __future__ import annotations

import copy
from collections import deque
from typing import Deque, Dict, List, Tuple

import numpy as np
import torch
import torch.nn as nn
import torch.optim as optim
from sklearn.linear_model import SGDRegressor


FEATURE_DIM = 6


class TradingPolicyNet(nn.Module):
    """3-class trading policy network: [0=HOLD, 1=BUY, 2=SELL]."""

    def __init__(self, in_dim: int = FEATURE_DIM) -> None:
        super().__init__()
        self.net = nn.Sequential(
            nn.Linear(in_dim, 32),
            nn.LayerNorm(32),
            nn.GELU(),
            nn.Linear(32, 16),
            nn.GELU(),
            nn.Linear(16, 3),
        )

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return self.net(x)


class OnlineGossipLearner:
    """Online PyTorch + scikit-learn learner with A2A federated weight gossip."""

    def __init__(self, agent_id: str, lr: float = 3e-3, seed: int = 42) -> None:
        self.agent_id = agent_id
        torch.manual_seed(seed)
        self.policy = TradingPolicyNet(FEATURE_DIM)
        self.optimizer = optim.AdamW(self.policy.parameters(), lr=lr, weight_decay=1e-4)
        self.loss_fn = nn.CrossEntropyLoss()
        self.price_history: Deque[float] = deque(maxlen=64)
        self.replay: Deque[Tuple[np.ndarray, int, float]] = deque(maxlen=128)
        self.return_regressor = SGDRegressor(loss="huber", penalty="l2", alpha=1e-4, random_state=seed)
        self._reg_fitted = False
        self.win_rate: float = 0.5
        self.wins: int = 0
        self.losses: int = 0
        self.gossip_rounds: int = 0

    def extract_features(self, price: float) -> np.ndarray:
        self.price_history.append(price)
        arr = np.array(self.price_history, dtype=np.float64)
        if len(arr) < 4:
            return np.zeros(FEATURE_DIM, dtype=np.float32)

        rets = np.diff(arr) / np.maximum(arr[:-1], 1e-8)
        r1 = rets[-1]
        r3 = float(np.mean(rets[-3:]))
        r8 = float(np.mean(rets[-8:])) if len(rets) >= 8 else r3
        vol = float(np.std(rets[-12:])) if len(rets) >= 4 else 1e-4
        ma = float(np.mean(arr[-12:]))
        z_price = (price - ma) / max(float(np.std(arr[-12:])), 1e-6)
        momentum = (price - arr[0]) / max(arr[0], 1e-8)

        feats = np.array([r1 * 100.0, r3 * 100.0, r8 * 100.0, vol * 100.0, z_price, momentum * 100.0], dtype=np.float32)
        return np.clip(feats, -10.0, 10.0)

    def predict_action(self, features: np.ndarray) -> Tuple[int, float]:
        """Returns (signal in {1=buy, 0=hold, -1=sell}, confidence in [0, 1])."""
        self.policy.eval()
        with torch.no_grad():
            x = torch.from_numpy(features).unsqueeze(0)
            logits = self.policy(x)
            probs = torch.softmax(logits, dim=-1).squeeze(0)
            cls = int(torch.argmax(probs).item())
            conf = float(probs[cls].item())

        # Combine with scikit-learn SGD return forecast when fitted
        if self._reg_fitted:
            pred_ret = float(self.return_regressor.predict(features.reshape(1, -1))[0])
            if pred_ret > 0.001 and cls == 0:
                cls = 1
                conf = max(conf, 0.58)
            elif pred_ret < -0.001 and cls == 0:
                cls = 2
                conf = max(conf, 0.58)

        signal_map = {0: 0, 1: 1, 2: -1}
        return signal_map[cls], conf

    def learn_from_trade(self, features: np.ndarray, realized_pnl_usd: float) -> float:
        """Online update from a closed trade outcome."""
        if realized_pnl_usd > 0:
            self.wins += 1
            target_cls = 1  # Reinforce buy/entry on winning trade
        else:
            self.losses += 1
            target_cls = 2  # Reinforce exit/avoid on losing trade

        total = self.wins + self.losses
        self.win_rate = self.wins / max(total, 1)

        # Update scikit-learn online regressor
        y_ret = np.array([np.clip(realized_pnl_usd / 1000.0, -1.0, 1.0)], dtype=np.float64)
        self.return_regressor.partial_fit(features.reshape(1, -1), y_ret)
        self._reg_fitted = True

        # Store in replay & run mini-batch AdamW step
        self.replay.append((features, target_cls, realized_pnl_usd))
        self.policy.train()
        batch = list(self.replay)[-16:]
        xb = torch.from_numpy(np.stack([b[0] for b in batch]))
        yb = torch.tensor([b[1] for b in batch], dtype=torch.long)

        self.optimizer.zero_grad()
        loss = self.loss_fn(self.policy(xb), yb)
        loss.backward()
        torch.nn.utils.clip_grad_norm_(self.policy.parameters(), 1.0)
        self.optimizer.step()
        return float(loss.item())

    def export_gossip_weights(self) -> Dict[str, List[float]]:
        """Serialize model parameters to JSON-friendly dict for A2A gossip."""
        return {k: v.detach().cpu().numpy().flatten().tolist() for k, v in self.policy.state_dict().items()}

    def merge_gossip_weights(self, peer_packets: List[Tuple[float, Dict[str, List[float]]]]) -> bool:
        """
        Reputation-weighted FedAvg over peer gossip weights.
        Rejects peers with non-finite or extreme L2 norm weights.
        """
        if not peer_packets:
            return False

        local_state = self.policy.state_dict()
        valid_peers: List[Tuple[float, Dict[str, torch.Tensor]]] = []

        for score, raw_weights in peer_packets:
            if score <= 0:
                continue
            try:
                parsed: Dict[str, torch.Tensor] = {}
                norm_sq = 0.0
                for k, ref_tensor in local_state.items():
                    arr = np.array(raw_weights[k], dtype=np.float32).reshape(ref_tensor.shape)
                    if not np.all(np.isfinite(arr)):
                        raise ValueError("Non-finite weight")
                    norm_sq += float(np.sum(arr * arr))
                    parsed[k] = torch.from_numpy(arr)
                if norm_sq > 1e5:
                    continue
                valid_peers.append((score, parsed))
            except Exception:
                continue

        if not valid_peers:
            return False

        # Blend 70% local + 30% reputation-weighted peer average
        total_score = sum(s for s, _ in valid_peers)
        new_state = copy.deepcopy(local_state)
        for k in new_state:
            if not new_state[k].is_floating_point():
                continue
            peer_avg = sum((s / total_score) * p[k] for s, p in valid_peers)
            new_state[k] = 0.70 * local_state[k] + 0.30 * peer_avg

        self.policy.load_state_dict(new_state)
        self.gossip_rounds += 1
        return True
