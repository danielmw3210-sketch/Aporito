// Copyright (c) 2026, The Aporrito Project
// All rights reserved.

#include "aporrito_consensus.h"

#include <algorithm>
#include <unordered_set>

#include "misc_log_ex.h"
#include "string_tools.h"

#undef MONERO_DEFAULT_LOG_CATEGORY
#define MONERO_DEFAULT_LOG_CATEGORY "aporrito.consensus"

namespace aporrito
{
  namespace
  {
    // Placeholder deterministic genesis PoA validator public keys (replace before mainnet launch).
    const char *const GENESIS_VALIDATORS_MAINNET[] = {
      "0000000000000000000000000000000000000000000000000000000000000001",
      "0000000000000000000000000000000000000000000000000000000000000002",
      "0000000000000000000000000000000000000000000000000000000000000003"
    };

    bool parse_pubkey_hex(const char *hex, crypto::public_key &out)
    {
      return epee::string_tools::hex_to_pod(hex, out);
    }
  }

  std::vector<crypto::public_key> get_genesis_poa_validators(cryptonote::network_type nettype)
  {
    std::vector<crypto::public_key> result;
    (void)nettype;
    for (const char *hex : GENESIS_VALIDATORS_MAINNET)
    {
      crypto::public_key pk{};
      if (parse_pubkey_hex(hex, pk))
        result.push_back(pk);
    }
    return result;
  }

  uint64_t compute_slot(uint64_t timestamp, uint64_t genesis_timestamp)
  {
    if (timestamp <= genesis_timestamp)
      return 0;
    return (timestamp - genesis_timestamp) / APORRITO_SLOT_DURATION_SEC;
  }

  bool get_expected_proposer(
    const std::vector<crypto::public_key> &validators,
    uint64_t slot,
    crypto::public_key &out_proposer)
  {
    if (validators.empty())
      return false;
    out_proposer = validators[slot % validators.size()];
    return true;
  }

  bool verify_poa_block_consensus(
    const crypto::hash &block_hash,
    const block_consensus_header &hdr,
    const block_consensus_sigs &sigs,
    uint64_t timestamp,
    uint64_t height,
    uint64_t genesis_timestamp,
    const std::vector<crypto::public_key> &validators)
  {
    // Genesis block (height 0) is anchored directly by config::GENESIS_TX / GENESIS_NONCE.
    if (height == 0)
      return true;

    if (validators.empty())
    {
      MERROR("PoA validator set is empty");
      return false;
    }

    const uint64_t expected_slot = compute_slot(timestamp, genesis_timestamp);
    if (hdr.slot != expected_slot)
    {
      MERROR_VER("Block slot mismatch at height " << height << ": got " << hdr.slot << ", expected " << expected_slot);
      return false;
    }

    const uint64_t expected_epoch = height / APORRITO_EPOCH_BLOCKS;
    if (hdr.epoch != expected_epoch)
    {
      MERROR_VER("Block epoch mismatch at height " << height << ": got " << hdr.epoch << ", expected " << expected_epoch);
      return false;
    }

    crypto::public_key expected_proposer{};
    if (!get_expected_proposer(validators, hdr.slot, expected_proposer))
      return false;

    if (hdr.proposer_pubkey != expected_proposer)
    {
      MERROR_VER("Unexpected PoA proposer at height " << height << ", slot " << hdr.slot);
      return false;
    }

    if (!crypto::check_signature(block_hash, hdr.proposer_pubkey, sigs.proposer_sig))
    {
      MERROR_VER("Invalid PoA proposer signature at height " << height);
      return false;
    }

    // Verify >= 2/3 unique validator attestations over block_hash.
    std::unordered_set<crypto::public_key> seen_validators;
    size_t valid_attestations = 0;
    for (const auto &att : sigs.quorum_attestations)
    {
      if (std::find(validators.begin(), validators.end(), att.validator) == validators.end())
        continue;
      if (!seen_validators.insert(att.validator).second)
        continue;
      if (!crypto::check_signature(block_hash, att.validator, att.sig))
      {
        MERROR_VER("Invalid quorum attestation signature at height " << height);
        return false;
      }
      ++valid_attestations;
    }

    // Ceiling of (2 * N) / 3
    const size_t required = (validators.size() * APORRITO_POA_QUORUM_NUM + APORRITO_POA_QUORUM_DEN - 1) / APORRITO_POA_QUORUM_DEN;
    if (valid_attestations < required)
    {
      MERROR_VER("Insufficient PoA quorum attestations at height " << height << ": " << valid_attestations << " < " << required);
      return false;
    }

    return true;
  }

  uint64_t compute_agent_block_reward(
    bool is_proposer,
    bool is_quorum_attester,
    bool is_accurate_oracle)
  {
    uint64_t total = 0;
    if (is_proposer)
      total += PAGENT_REWARD_PROPOSER_ATOMIC;
    if (is_quorum_attester)
      total += PAGENT_REWARD_ATTESTER_ATOMIC;
    if (is_accurate_oracle)
      total += PAGENT_REWARD_ORACLE_ML_ATOMIC;
    return total;
  }
}
