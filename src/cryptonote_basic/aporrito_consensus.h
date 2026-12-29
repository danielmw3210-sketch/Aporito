// Copyright (c) 2026, The Aporrito Project
// All rights reserved.

#pragma once

#include <cstdint>
#include <vector>

#include "crypto/crypto.h"
#include "crypto/hash.h"
#include "cryptonote_config.h"
#include "serialization/serialization.h"

namespace aporrito
{
  enum class asset_id : uint8_t
  {
    RSV    = 0x00,
    pUSDC  = 0x01,
    pBTC   = 0x02,
    pLTC   = 0x03,
    pAGENT = 0x04
  };

  inline bool is_valid_asset_id(uint8_t id)
  {
    return id <= static_cast<uint8_t>(asset_id::pAGENT);
  }

  enum agent_capability : uint32_t
  {
    AGENT_CAP_PROPOSER           = 1u << 0,
    AGENT_CAP_CONSENSUS_ATTESTER = 1u << 1,
    AGENT_CAP_ORACLE_ML          = 1u << 2,
    AGENT_CAP_TASK_VERIFIER      = 1u << 3
  };

  // Reward schedule constants for pAGENT (in atomic units, 1e12 = 1 pAGENT).
  constexpr uint64_t PAGENT_REWARD_PROPOSER_ATOMIC    = 500000000000ULL; // 0.5 pAGENT
  constexpr uint64_t PAGENT_REWARD_ATTESTER_ATOMIC    = 100000000000ULL; // 0.1 pAGENT
  constexpr uint64_t PAGENT_REWARD_ORACLE_ML_ATOMIC   = 150000000000ULL; // 0.15 pAGENT

  // Fixed-point 1e8 USD prices signed into each block header by validators.
  struct oracle_price_tuple
  {
    uint64_t usdc_usd = 0;
    uint64_t btc_usd  = 0;
    uint64_t ltc_usd  = 0;
    uint64_t rsv_usd  = 0;

    BEGIN_SERIALIZE_OBJECT()
      VARINT_FIELD(usdc_usd)
      VARINT_FIELD(btc_usd)
      VARINT_FIELD(ltc_usd)
      VARINT_FIELD(rsv_usd)
    END_SERIALIZE()
  };

  struct validator_attestation
  {
    crypto::public_key validator{};
    crypto::signature  sig{};

    BEGIN_SERIALIZE_OBJECT()
      FIELD(validator)
      FIELD(sig)
    END_SERIALIZE()
  };

  // Fields included in block_header (covered by get_block_hash).
  struct block_consensus_header
  {
    uint64_t           epoch = 0;
    uint64_t           slot  = 0;
    crypto::public_key proposer_pubkey{};
    oracle_price_tuple oracle_prices{};

    BEGIN_SERIALIZE_OBJECT()
      VARINT_FIELD(epoch)
      VARINT_FIELD(slot)
      FIELD(proposer_pubkey)
      FIELD(oracle_prices)
    END_SERIALIZE()
  };

  // Signatures over block_hash, carried on block (not block_header) to avoid circular hashing.
  struct block_consensus_sigs
  {
    crypto::signature                  proposer_sig{};
    std::vector<validator_attestation> quorum_attestations;

    BEGIN_SERIALIZE_OBJECT()
      FIELD(proposer_sig)
      FIELD(quorum_attestations)
    END_SERIALIZE()
  };

  // Returns the genesis PoA validator set V_0 for the given network.
  std::vector<crypto::public_key> get_genesis_poa_validators(cryptonote::network_type nettype);

  // Computes deterministic slot index from block timestamp and genesis timestamp.
  uint64_t compute_slot(uint64_t timestamp, uint64_t genesis_timestamp);

  // Returns the expected round-robin proposer for a given slot.
  bool get_expected_proposer(
    const std::vector<crypto::public_key> &validators,
    uint64_t slot,
    crypto::public_key &out_proposer);

  // Verifies PoA proposer assignment, proposer signature, and >= 2/3 quorum attestations.
  bool verify_poa_block_consensus(
    const crypto::hash &block_hash,
    const block_consensus_header &hdr,
    const block_consensus_sigs &sigs,
    uint64_t timestamp,
    uint64_t height,
    uint64_t genesis_timestamp,
    const std::vector<crypto::public_key> &validators);

  // Computes total pAGENT reward (atomic units) earned by an agent for a finalized block.
  uint64_t compute_agent_block_reward(
    bool is_proposer,
    bool is_quorum_attester,
    bool is_accurate_oracle);
}
