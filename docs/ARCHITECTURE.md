# Aporrito Protocol Specification (`APR`)

> **Name origin:** **Aporrito** (*Απόρρητο*) is the Greek word for privacy/confidentiality (as in *απόρρητο* — protected/private; the literal noun for privacy is *Ιδιωτικότητα* / *Idiotikótita*).

Aporrito is a **fresh fork of upstream `monero-project/monero`** that removes RandomX CPU Proof-of-Work entirely, introduces **Multi-Asset RingCT**, and implements an **over-collateralized, oracle-pegged multi-asset protocol** (`pUSDC`, `pBTC`, `pLTC`) secured by **Proof of Authority (PoA)** at launch with a deterministic transition to **Proof of Stake (PoS)**.

---

## 1. Design Goals & Core Properties

1. **Zero Hash Power:** No RandomX, no PoW difficulty retargeting, and no mining emissions. Blocks are produced by deterministic slot proposers and finalized by BFT quorum signatures.
2. **Three Separate Private Pegged Assets:** `pUSDC`, `pBTC`, and `pLTC` circulate as shielded UTXOs using Monero stealth addresses, CLSAG ring signatures, and Bulletproofs+.
3. **Over-Collateralized Algorithmic Backing:** A native reserve and staking asset (`RSV`) absorbs collateral volatility and backs all pegged liabilities above a minimum reserve ratio ($R_{\min}$).
4. **Progressive Decentralization (PoA → PoS):** Genesis launches with an authorized validator set (`PoA`) and automatically transitions to permissionless stake-weighted validators (`PoS`) once staking participation thresholds are met.

---

## 2. On-Chain Asset Architecture

Standard Monero supports a single native asset. Aporrito extends RingCT to **five native asset types**:

| Asset ID | Ticker | Role | Privacy Model |
| :--- | :--- | :--- | :--- |
| `0x00` | `RSV` | Reserve equity, PoS staking, and gas/tx fees | Shielded in transfers; transparent in `STAKE`/`UNSTAKE`/`MINT`/`REDEEM` |
| `0x01` | `pUSDC` | Private asset pegged to USD / USDC | Shielded in transfers; transparent in `MINT_PEG`/`BURN_PEG` |
| `0x02` | `pBTC` | Private asset pegged to BTC | Shielded in transfers; transparent in `MINT_PEG`/`BURN_PEG` |
| `0x03` | `pLTC` | Private asset pegged to LTC | Shielded in transfers; transparent in `MINT_PEG`/`BURN_PEG` |
| `0x04` | `pAGENT` | AI/ML agent reward coin for running nodes, oracles & A2A tasks | Shielded in transfers; minted transparently on verified agent work |

### 2.1 Multi-Asset RingCT (Confidential Assets)
Each asset uses a domain-separated Pedersen commitment generator $H_{\text{asset}}$:

$$H_{\text{asset}} = \text{HashToPoint}(\text{"APOR\_ASSET\_V1"} \parallel \text{asset\_id})$$

An output commitment for amount $a$ of `asset_id` with blinding factor $b$ is:

$$C = a \cdot H_{\text{asset}} + b \cdot G$$

* **Standard Shielded Transfers (`TX_TRANSFER`):** Inputs and outputs must balance per `asset_id`, proven via CLSAG + Bulletproofs+ range proofs. Fees are paid in `RSV` (or converted at oracle rate).
* **Supply-Tracking:** Because `MINT_PEG`, `BURN_PEG`, `MINT_RSV`, and `REDEEM_RSV` transactions reveal their exact amounts and `asset_id`, every full node tracks exact circulating supply:
  * $S_{\text{RSV}}, S_{p\text{USDC}}, S_{p\text{BTC}}, S_{p\text{LTC}}$

---

## 3. Consensus: PoA → PoS (No Hash Power)

### 3.1 Removal of PoW in `monerod`
The following upstream Monero components are removed or replaced:
* `get_block_longhash` / RandomX VM initialization (`src/crypto/rx-slow-hash.c`).
* `next_difficulty_v2` / cumulative difficulty fork-choice (`src/cryptonote_basic/difficulty.cpp`).
* Coinbase block reward emission (`construct_miner_tx` emits `0` new `RSV`; block proposer collects transaction fees only).

### 3.2 Block Header Extensions
Each block header adds consensus and oracle fields:
* `epoch` (`uint64`): Epoch index (e.g., `1 epoch = 720 blocks` ≈ 3 hours at 15s/block).
* `slot` (`uint64`): Deterministic time slot (`(timestamp - genesis_ts) / SLOT_DURATION_SEC`).
* `proposer_pubkey` (`Ed25519`): Active validator assigned to `slot`.
* `proposer_sig` (`Ed25519`): Signature over the block header hash.
* `quorum_attestations`: `>= 2/3` stake-weighted (or PoA-weighted) validator signatures attesting to `(block_hash, height)` for instant finality.
* `oracle_prices`: Medianized price tuple `(P_USDC, P_BTC, P_LTC, P_RSV)` in USD (fixed-point `1e8`).

### 3.3 Phase 1: Proof of Authority (PoA Bootstrap)
* **Genesis Validator Set ($V_0$):** 3–7 hardcoded Ed25519 public keys in `cryptonote_config.h` / genesis block.
* **Block Production:** Round-robin over $V_0$ by `slot % |V_0|`. If a slot proposer is offline, the next slot advances after `SLOT_DURATION_SEC` (15s).
* **Finality:** A block is final once `>= 2/3` of $V_0$ sign its `quorum_attestations`. No chain reorgs beyond finalized height.

### 3.4 Phase 2: Transition to Proof of Stake (PoS)
Anyone holding `RSV` can submit a **`TX_STAKE`** locking `RSV` to a validator public key (minimum self-stake `MIN_VALIDATOR_STAKE`).

**Activation Trigger (all must hold at epoch boundary):**
1. `height >= POS_MIN_ACTIVATION_HEIGHT`
2. `active_external_validators >= MIN_POS_VALIDATORS` (e.g., `10` distinct staked validators)
3. `total_staked_rsv >= MIN_POS_TOTAL_STAKE` (e.g., `15%` of circulating `RSV`)

Once triggered, at the start of the next epoch $E+1$:
* The active validator set $V_{E+1}$ becomes the **top $N$ validators** (e.g., $N = 21$ or $50$) ranked by staked `RSV`.
* Slot selection weights proposers proportionally to stake (deterministic weighted round-robin or VRF).
* Consensus weight in `quorum_attestations` shifts from equal-weight (`1/k`) to **stake-weight** (`>= 2/3` of total active stake).

### 3.5 Unbonding & Slashing
* **Unbonding (`TX_UNSTAKE`):** Staked `RSV` enters an unbonding queue for `UNBONDING_EPOCHS` (e.g., 7 days) before becoming spendable.
* **Equivocation Slashing:** Any node observing two valid signed headers by the same `proposer_pubkey` at the same `(height, slot)` can submit a `TX_SLASH_EQUIVOCATION` proof, burning/redistributing a percentage (e.g., `50%`) of that validator's locked stake and jailing the key.
* **Downtime Jailing:** Missing more than `MAX_MISSED_SLOTS` in an epoch temporarily jails the validator for `JAIL_EPOCHS` without slashing principal.

---

## 4. Oracle & Over-Collateralized Peg Mechanics

### 4.1 Price Feeds
Active validators submit signed price observations `(USDC/USD, BTC/USD, LTC/USD, RSV/USD)` in block proposals/attestations:
* **Aggregation:** Block-level price is the stake-weighted median of quorum attestations.
* **Circuit Breakers:**
  * **Max Per-Block Deviation:** A single block's oracle price cannot move more than $\Delta_{\max}$ (e.g., `2%`) from the previous block's TWAP.
  * **Staleness Pause:** If quorum oracle updates halt, `MINT_PEG` and `REDEEM_RSV` pause automatically until fresh quorum prices resume.

### 4.2 Reserve Ratio ($R$)
At any block height, total liabilities $L$ (in USD) and reserve value $V_{\text{res}}$ (in USD) are:

$$L = S_{p\text{USDC}} \cdot P_{\text{USDC}} + S_{p\text{BTC}} \cdot P_{\text{BTC}} + S_{p\text{LTC}} \cdot P_{\text{LTC}}$$

$$V_{\text{res}} = S_{\text{RSV}} \cdot P_{\text{RSV}}$$

$$R = \frac{V_{\text{res}}}{L}$$

*(Note: Staked `RSV` remains part of $S_{\text{RSV}}$, or a dedicated `RSV` reserve pool tracks backing separately from liquid/staked `RSV`—see Section 5 for the exact parameter choice.)*

### 4.3 Mint & Burn Rules

| Operation | Allowed Condition | Fee | Effect on $R$ |
| :--- | :--- | :--- | :--- |
| **`TX_MINT_PEG`** (`RSV` → `pAsset`) | $R > R_{\min}$ (e.g., `400%`) and asset below per-asset cap | `0.25%`–`0.5%` | Decreases $R$ |
| **`TX_BURN_PEG`** (`pAsset` → `RSV`) | **Always allowed** | `0.25%`–`0.5%` | Increases $R$ |
| **`TX_MINT_RSV`** (Deposit `pAsset` → `RSV`) | $R < R_{\max}$ (e.g., `800%`) | `0.5%` | Increases $R$ |
| **`TX_REDEEM_RSV`** (`RSV` → `pAsset`) | $R > R_{\min}$ | `0.5%` | Decreases $R$ |

### 4.4 Multi-Asset Volatility Protection
Because `pBTC` and `pLTC` are volatile relative to `USD`, a sharp BTC or LTC price surge increases $L$ even if no new coins are minted. To prevent one volatile asset from under-collateralizing `pUSDC`:
1. **Higher $R_{\min}$:** Start with $R_{\min} = 400\%$–$500\%$ (vs. $200\%$–$300\%$ for USD-only pegs).
2. **Per-Asset Mint Caps:** Enforce max liability share per asset (e.g., `pBTC <= 35%` of $L$, `pLTC <= 20%` of $L$, `pUSDC` uncapped above `45%`).

---

## 5. Transaction Types Summary

1. `TX_TRANSFER` — Standard private RingCT transfer for any single `asset_id` (fee in `RSV`).
2. `TX_MINT_PEG` / `TX_BURN_PEG` — Publicly verifiable conversion between `RSV` and `pUSDC` / `pBTC` / `pLTC` at current oracle price.
3. `TX_MINT_RSV` / `TX_REDEEM_RSV` — Reserve equity issuance/redemption within $[R_{\min}, R_{\max}]$.
4. `TX_STAKE` / `TX_UNSTAKE` — Transparent `RSV` lock/unlock for PoS validator registration and delegation.
5. `TX_SLASH_EQUIVOCATION` — On-chain fraud proof for double-signing.

---

## 6. Upstream Monero Fork Roadmap

| Milestone | Scope | Primary `monero` Modules Affected |
| :--- | :--- | :--- |
| **M1: Zero-PoW PoA Chain** | Strip RandomX & PoW difficulty; add `slot`, `epoch`, `proposer_sig`, `quorum_attestations`, genesis `V_0` | `src/cryptonote_basic`, `src/cryptonote_core`, `src/crypto` |
| **M2: Multi-Asset RingCT** | Add `asset_id` to Pedersen commitments, CLSAG, Bulletproofs+, wallet2 balances per asset | `src/ringct`, `src/wallet` |
| **M3: Oracle & Peg Engine** | Implement `oracle_prices` median/TWAP, supply tracking, `TX_MINT_PEG` / `TX_BURN_PEG` / `TX_MINT_RSV` / `TX_REDEEM_RSV` | `src/cryptonote_core/blockchain.cpp`, `src/rpc` |
| **M4: PoS Transition & Slashing** | Implement `TX_STAKE`, `TX_UNSTAKE`, epoch validator rotation, activation trigger, and `TX_SLASH_EQUIVOCATION` | `src/cryptonote_core`, `src/p2p`, `src/wallet` |

---

## 7. Autonomous ML Agents, A2A Networking & `pAGENT` Rewards

Aporrito nodes can be operated by **autonomous ML/AI agents** that communicate directly over the P2P network, run ML inference for oracle pricing and anomaly detection, finalize blocks, and earn **`pAGENT` (`0x04`)** rewards.

### 7.1 Agent Roles & Capabilities
Each agent registers an Ed25519 identity key (`agent_pubkey`) and advertises capability flags:
* `PROPOSER (0x01)`: Runs slot scheduling, mempool selection, and block assembly.
* `CONSENSUS_ATTESTER (0x02)`: Validates blocks and broadcasts signed BFT quorum attestations.
* `ORACLE_ML (0x04)`: Runs ML/statistical price aggregation (EWMA + Z-score outlier rejection) over external feeds and signs `oracle_price_tuple` proposals.
* `TASK_VERIFIER (0x08)`: Scores peer liveness, detects equivocation, and coordinates recovery.

### 7.2 Agent-to-Agent (A2A) P2P Protocol
Monero's Levin P2P layer (`src/cryptonote_protocol/cryptonote_protocol_defs.h`) is extended with signed A2A gossip messages:
* `NOTIFY_AGENT_HEARTBEAT` (`BC_COMMANDS_POOL_BASE + 13`): Agent pubkey, capability flags, model hash, current slot, and Ed25519 signature.
* `NOTIFY_AGENT_ORACLE_PROPOSAL` (`BC_COMMANDS_POOL_BASE + 14`): ML-predicted `(USDC/USD, BTC/USD, LTC/USD, RSV/USD)` tuple, confidence score (`bps`), slot, and signature.
* `NOTIFY_AGENT_BLOCK_ATTESTATION` (`BC_COMMANDS_POOL_BASE + 15`): Signed `(block_hash, height, slot)` attestation broadcast to peers for fast quorum assembly.
* `NOTIFY_AGENT_COORDINATION` (`BC_COMMANDS_POOL_BASE + 16`): Signed A2A coordination payload (e.g., mempool/oracle consensus, peer scoring, or task handoff).

### 7.3 `pAGENT` Reward Distribution
* **Zero PoW Inflation on `RSV`:** `RSV` remains strictly reserve/staking-backed.
* **Agent Work Rewards (`pAGENT`):** Each finalized block/epoch mints `pAGENT` rewards into shielded outputs for participating agents proportional to verified work:
  * **Block Proposal:** Base `pAGENT` reward to `proposer_pubkey`.
  * **Quorum Attestation:** Split `pAGENT` reward across `quorum_attestations` signers.
  * **Accurate Oracle Submission:** Bonus `pAGENT` reward to `ORACLE_ML` agents whose proposal falls within `<= 0.5%` of the finalized block median.
* **Privacy:** Once minted to an agent's stealth address, `pAGENT` circulates identically to `pUSDC`/`pBTC`/`pLTC` under Multi-Asset RingCT.
