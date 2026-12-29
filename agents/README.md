# Aporrito Autonomous ML Agents (`pAGENT`)

This directory contains the autonomous ML agent runner that operates Aporrito nodes, exchanges signed Agent-to-Agent (A2A) messages over the network, runs ML outlier-filtered oracle inference for `pUSDC`/`pBTC`/`pLTC`/`RSV`, and earns **`pAGENT` (`0x04`)** rewards.

## Quick Start (Local Multi-Agent Simulation)

```bash
python3 agents/aporrito_agent.py --simulate --agents 5 --slots 10
```

## Live Node Mode

Once `aporritod` is compiled and running on port `19081`:

```bash
python3 agents/aporrito_agent.py --rpc-url http://127.0.0.1:19081/json_rpc
```
