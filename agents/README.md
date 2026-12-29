# Aporrito Autonomous ML Agents (`pAGENT`), Kraken Trading & A2A Gossip

This directory contains the autonomous ML agent swarm that operates Aporrito PoA/PoS nodes under your PoA validator identity, trades spot markets on Kraken, mints profited pegged assets (`pUSDC`, `pBTC`, `pLTC`), learns online from trade outcomes, gossips model weights over A2A, and earns **`pAGENT` (`0x04`)** rewards.

## Modules

- [`aporrito_agent.py`](aporrito_agent.py): Main PoA/PoS agent runner, ML oracle (`IsolationForest` + `Ridge` + PyTorch `OracleConfidenceNet`), reserve-ratio (`R > 400%`) peg minter, and A2A mesh coordinator.
- [`kraken_trader.py`](kraken_trader.py): Async Kraken REST v0 client (live HMAC-SHA512 & paper trading) with Profit-to-Mint bridging for `XBTUSD` (`pBTC`), `LTCUSD` (`pLTC`), and `USDCUSD` (`pUSDC`).
- [`gossip_learner.py`](gossip_learner.py): Online PyTorch `TradingPolicyNet` + scikit-learn `SGDRegressor` with reputation-weighted FedAvg gossip aggregation.

## Quick Start (Local Multi-Agent Simulation)

```bash
.venv\Scripts\python.exe agents\aporrito_agent.py --simulate --agents 5 --slots 16
```

## Live Node + Kraken Mode

Set `APORRITO_POA_PUBKEY`, `APORRITO_POA_SECRET`, `KRAKEN_API_KEY`, and `KRAKEN_API_SECRET`, then run:

```bash
.venv\Scripts\python.exe agents\aporrito_agent.py --rpc-url http://127.0.0.1:19081/json_rpc --kraken-live
```
