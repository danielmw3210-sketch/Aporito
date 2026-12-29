// Copyright (c) 2026, The Aporrito Project
// All rights reserved.

#pragma once

#include <cstdint>
#include <vector>

#include "aporrito_consensus.h"
#include "serialization/serialization.h"

namespace aporrito
{
  enum class peg_tx_type : uint8_t
  {
    TX_TRANSFER           = 0,
    TX_MINT_PEG           = 1,
    TX_BURN_PEG           = 2,
    TX_MINT_RSV           = 3,
    TX_REDEEM_RSV         = 4,
    TX_STAKE              = 5,
    TX_UNSTAKE            = 6,
    TX_SLASH_EQUIVOCATION = 7
  };

  // Circulating supply per asset in atomic units (1e12 = 1 coin).
  struct peg_supply_state
  {
    uint64_t supply_rsv    = 0;
    uint64_t supply_pusdc  = 0;
    uint64_t supply_pbtc   = 0;
    uint64_t supply_pltc   = 0;
    uint64_t supply_pagent = 0;

    BEGIN_SERIALIZE_OBJECT()
      VARINT_FIELD(supply_rsv)
      VARINT_FIELD(supply_pusdc)
      VARINT_FIELD(supply_pbtc)
      VARINT_FIELD(supply_pltc)
      VARINT_FIELD(supply_pagent)
    END_SERIALIZE()
  };

  // Computes total pegged liabilities in USD (scaled 1e8, rounded down).
  uint64_t compute_liabilities_usd_e8(const peg_supply_state &state, const oracle_price_tuple &prices);

  // Computes total RSV reserve value in USD (scaled 1e8).
  uint64_t compute_reserve_usd_e8(const peg_supply_state &state, const oracle_price_tuple &prices);

  // Computes reserve ratio R in percent (e.g., 400 = 400%). Returns UINT64_MAX if liabilities == 0.
  uint64_t compute_reserve_ratio_pct(const peg_supply_state &state, const oracle_price_tuple &prices);

  // Circuit breaker: verifies each asset price moved <= max_deviation_bps from prev.
  bool check_oracle_deviation(
    const oracle_price_tuple &prev,
    const oracle_price_tuple &next,
    uint64_t max_deviation_bps = APORRITO_ORACLE_MAX_DEVIATION_BPS);

  // Computes component-wise median of quorum oracle proposals.
  bool medianize_oracle_proposals(
    const std::vector<oracle_price_tuple> &proposals,
    oracle_price_tuple &out_median);

  // Validates and applies TX_MINT_PEG (RSV -> pAsset) or TX_MINT_PEG_PROFIT (agent profit mint).
  bool apply_mint_peg(
    peg_supply_state &state,
    const oracle_price_tuple &prices,
    asset_id target_asset,
    uint64_t rsv_in_atomic,
    uint64_t &out_peg_minted_atomic,
    uint64_t &out_fee_rsv_atomic);

  // Validates and applies TX_BURN_PEG (pAsset -> RSV). Always allowed.
  bool apply_burn_peg(
    peg_supply_state &state,
    const oracle_price_tuple &prices,
    asset_id source_asset,
    uint64_t peg_in_atomic,
    uint64_t &out_rsv_minted_atomic,
    uint64_t &out_fee_rsv_atomic);

  // Validates and applies TX_MINT_RSV (deposit pAsset -> RSV) when R < R_max.
  bool apply_mint_rsv(
    peg_supply_state &state,
    const oracle_price_tuple &prices,
    asset_id source_asset,
    uint64_t peg_in_atomic,
    uint64_t &out_rsv_minted_atomic);

  // Validates and applies TX_REDEEM_RSV (RSV -> pAsset) when R > R_min.
  bool apply_redeem_rsv(
    peg_supply_state &state,
    const oracle_price_tuple &prices,
    asset_id target_asset,
    uint64_t rsv_in_atomic,
    uint64_t &out_peg_out_atomic);
}
