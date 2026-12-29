// Copyright (c) 2026, The Aporrito Project
// All rights reserved.

#pragma once

#include <cstdint>
#include <map>
#include <vector>

#include "aporrito_consensus.h"
#include "serialization/serialization.h"

namespace aporrito
{
  struct validator_stake_entry
  {
    crypto::public_key pubkey{};
    uint64_t           staked_rsv = 0;
    uint64_t           jailed_until_epoch = 0;
    uint64_t           missed_slots = 0;
    bool               slashed = false;

    BEGIN_SERIALIZE_OBJECT()
      FIELD(pubkey)
      VARINT_FIELD(staked_rsv)
      VARINT_FIELD(jailed_until_epoch)
      VARINT_FIELD(missed_slots)
      FIELD(slashed)
    END_SERIALIZE()
  };

  struct unbonding_entry
  {
    crypto::public_key pubkey{};
    uint64_t           amount_rsv = 0;
    uint64_t           unlock_epoch = 0;

    BEGIN_SERIALIZE_OBJECT()
      FIELD(pubkey)
      VARINT_FIELD(amount_rsv)
      VARINT_FIELD(unlock_epoch)
    END_SERIALIZE()
  };

  struct pos_state
  {
    bool                                               pos_active = false;
    uint64_t                                           activation_epoch = 0;
    std::map<crypto::public_key, validator_stake_entry> validators;
    std::vector<unbonding_entry>                       unbonding_queue;

    uint64_t total_staked_rsv() const;

    bool process_stake(const crypto::public_key &pubkey, uint64_t amount_rsv);
    bool process_unstake(const crypto::public_key &pubkey, uint64_t amount_rsv, uint64_t current_epoch);
    std::vector<unbonding_entry> release_unbonded(uint64_t current_epoch);

    // Checks PoA -> PoS activation trigger at epoch boundary.
    bool check_pos_activation(uint64_t height, uint64_t current_epoch, uint64_t circulating_rsv);

    // Returns top N unjailed, unslashed validators sorted by stake descending.
    std::vector<validator_stake_entry> get_active_validators(uint64_t current_epoch, size_t max_n = APORRITO_MAX_VALIDATORS) const;

    // Deterministic stake-weighted proposer selection.
    bool select_proposer(uint64_t slot, uint64_t current_epoch, crypto::public_key &out_proposer) const;

    // Verifies >= 2/3 stake-weighted quorum attestations.
    bool verify_pos_quorum(
      const crypto::hash &block_hash,
      const std::vector<validator_attestation> &attestations,
      uint64_t current_epoch) const;

    // Slashes 50% stake and jails validator on valid double-signing proof.
    bool process_slash_equivocation(
      const crypto::public_key &pubkey,
      const crypto::hash &block_hash_1,
      const crypto::signature &sig_1,
      const crypto::hash &block_hash_2,
      const crypto::signature &sig_2,
      uint64_t current_epoch,
      uint64_t &out_slashed_rsv);

    void record_missed_slot(const crypto::public_key &pubkey, uint64_t current_epoch);
  };
}
