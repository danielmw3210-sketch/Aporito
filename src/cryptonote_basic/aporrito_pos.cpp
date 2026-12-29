// Copyright (c) 2026, The Aporrito Project
// All rights reserved.

#include "aporrito_pos.h"

#include <algorithm>
#include <unordered_set>

#include "misc_log_ex.h"

#undef MONERO_DEFAULT_LOG_CATEGORY
#define MONERO_DEFAULT_LOG_CATEGORY "aporrito.pos"

namespace aporrito
{
  uint64_t pos_state::total_staked_rsv() const
  {
    uint64_t total = 0;
    for (const auto &kv : validators)
    {
      if (!kv.second.slashed)
        total += kv.second.staked_rsv;
    }
    return total;
  }

  bool pos_state::process_stake(const crypto::public_key &pubkey, uint64_t amount_rsv)
  {
    if (amount_rsv == 0)
      return false;

    auto &entry = validators[pubkey];
    entry.pubkey = pubkey;
    if (entry.slashed)
      return false;

    const uint64_t new_stake = entry.staked_rsv + amount_rsv;
    if (new_stake < APORRITO_MIN_VALIDATOR_STAKE)
    {
      MWARNING("Stake below MIN_VALIDATOR_STAKE");
      return false;
    }
    entry.staked_rsv = new_stake;
    return true;
  }

  bool pos_state::process_unstake(const crypto::public_key &pubkey, uint64_t amount_rsv, uint64_t current_epoch)
  {
    auto it = validators.find(pubkey);
    if (it == validators.end() || amount_rsv == 0 || it->second.staked_rsv < amount_rsv)
      return false;

    it->second.staked_rsv -= amount_rsv;
    unbonding_queue.push_back(unbonding_entry{pubkey, amount_rsv, current_epoch + APORRITO_UNBONDING_EPOCHS});
    return true;
  }

  std::vector<unbonding_entry> pos_state::release_unbonded(uint64_t current_epoch)
  {
    std::vector<unbonding_entry> released;
    auto it = unbonding_queue.begin();
    while (it != unbonding_queue.end())
    {
      if (it->unlock_epoch <= current_epoch)
      {
        released.push_back(*it);
        it = unbonding_queue.erase(it);
      }
      else
      {
        ++it;
      }
    }
    return released;
  }

  bool pos_state::check_pos_activation(uint64_t height, uint64_t current_epoch, uint64_t circulating_rsv)
  {
    if (pos_active)
      return true;
    if (height < APORRITO_POS_MIN_ACTIVATION_HEIGHT)
      return false;

    size_t eligible_count = 0;
    uint64_t total_stake = 0;
    for (const auto &kv : validators)
    {
      if (!kv.second.slashed && kv.second.staked_rsv >= APORRITO_MIN_VALIDATOR_STAKE)
      {
        ++eligible_count;
        total_stake += kv.second.staked_rsv;
      }
    }

    if (eligible_count < APORRITO_MIN_POS_VALIDATORS)
      return false;

    const uint64_t min_stake = (circulating_rsv * APORRITO_MIN_POS_TOTAL_STAKE_PCT) / 100ULL;
    if (total_stake < min_stake)
      return false;

    pos_active = true;
    activation_epoch = current_epoch + 1;
    MINFO("PoS activation triggered at height " << height << " for epoch " << activation_epoch);
    return true;
  }

  std::vector<validator_stake_entry> pos_state::get_active_validators(uint64_t current_epoch, size_t max_n) const
  {
    std::vector<validator_stake_entry> active;
    for (const auto &kv : validators)
    {
      const auto &v = kv.second;
      if (!v.slashed && v.jailed_until_epoch <= current_epoch && v.staked_rsv >= APORRITO_MIN_VALIDATOR_STAKE)
        active.push_back(v);
    }
    std::sort(active.begin(), active.end(), [](const validator_stake_entry &a, const validator_stake_entry &b) {
      if (a.staked_rsv != b.staked_rsv)
        return a.staked_rsv > b.staked_rsv;
      return memcmp(&a.pubkey, &b.pubkey, sizeof(crypto::public_key)) < 0;
    });
    if (active.size() > max_n)
      active.resize(max_n);
    return active;
  }

  bool pos_state::select_proposer(uint64_t slot, uint64_t current_epoch, crypto::public_key &out_proposer) const
  {
    const auto active = get_active_validators(current_epoch);
    if (active.empty())
      return false;

    uint64_t total_stake = 0;
    for (const auto &v : active)
      total_stake += v.staked_rsv;
    if (total_stake == 0)
      return false;

    const uint64_t target = slot % total_stake;
    uint64_t acc = 0;
    for (const auto &v : active)
    {
      acc += v.staked_rsv;
      if (target < acc)
      {
        out_proposer = v.pubkey;
        return true;
      }
    }
    out_proposer = active.front().pubkey;
    return true;
  }

  bool pos_state::verify_pos_quorum(
    const crypto::hash &block_hash,
    const std::vector<validator_attestation> &attestations,
    uint64_t current_epoch) const
  {
    const auto active = get_active_validators(current_epoch);
    if (active.empty())
      return false;

    uint64_t total_stake = 0;
    std::map<crypto::public_key, uint64_t> stake_map;
    for (const auto &v : active)
    {
      stake_map[v.pubkey] = v.staked_rsv;
      total_stake += v.staked_rsv;
    }

    std::unordered_set<crypto::public_key> seen;
    uint64_t attested_stake = 0;
    for (const auto &att : attestations)
    {
      auto it = stake_map.find(att.validator);
      if (it == stake_map.end())
        continue;
      if (!seen.insert(att.validator).second)
        continue;
      if (!crypto::check_signature(block_hash, att.validator, att.sig))
        return false;
      attested_stake += it->second;
    }

    // >= 2/3 of total active stake
    return attested_stake * APORRITO_POA_QUORUM_DEN >= total_stake * APORRITO_POA_QUORUM_NUM;
  }

  bool pos_state::process_slash_equivocation(
    const crypto::public_key &pubkey,
    const crypto::hash &block_hash_1,
    const crypto::signature &sig_1,
    const crypto::hash &block_hash_2,
    const crypto::signature &sig_2,
    uint64_t current_epoch,
    uint64_t &out_slashed_rsv)
  {
    if (block_hash_1 == block_hash_2)
      return false;

    auto it = validators.find(pubkey);
    if (it == validators.end() || it->second.slashed)
      return false;

    if (!crypto::check_signature(block_hash_1, pubkey, sig_1))
      return false;
    if (!crypto::check_signature(block_hash_2, pubkey, sig_2))
      return false;

    out_slashed_rsv = (it->second.staked_rsv * APORRITO_SLASH_EQUIVOCATION_PCT) / 100ULL;
    it->second.staked_rsv -= out_slashed_rsv;
    it->second.slashed = true;
    it->second.jailed_until_epoch = current_epoch + APORRITO_UNBONDING_EPOCHS;
    return true;
  }

  void pos_state::record_missed_slot(const crypto::public_key &pubkey, uint64_t current_epoch)
  {
    auto it = validators.find(pubkey);
    if (it == validators.end())
      return;
    ++it->second.missed_slots;
    if (it->second.missed_slots > APORRITO_MAX_MISSED_SLOTS_PER_EPOCH)
    {
      it->second.jailed_until_epoch = current_epoch + APORRITO_JAIL_EPOCHS;
      it->second.missed_slots = 0;
    }
  }
}
