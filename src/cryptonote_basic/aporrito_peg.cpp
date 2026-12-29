// Copyright (c) 2026, The Aporrito Project
// All rights reserved.

#include "aporrito_peg.h"

#include <algorithm>
#include <limits>

#include "misc_log_ex.h"

#undef MONERO_DEFAULT_LOG_CATEGORY
#define MONERO_DEFAULT_LOG_CATEGORY "aporrito.peg"

namespace aporrito
{
  namespace
  {
    constexpr uint64_t ATOMIC_COIN = 1000000000000ULL; // 1e12

    uint64_t mul_div_u128(uint64_t a, uint64_t b, uint64_t denom)
    {
      if (denom == 0)
        return 0;
#if defined(__SIZEOF_INT128__)
      __uint128_t prod = static_cast<__uint128_t>(a) * static_cast<__uint128_t>(b);
      return static_cast<uint64_t>(prod / denom);
#else
      // Fallback for MSVC without __int128: double-precision scaled arithmetic
      long double res = (static_cast<long double>(a) * static_cast<long double>(b)) / static_cast<long double>(denom);
      return static_cast<uint64_t>(res);
#endif
    }

    uint64_t get_asset_price(const oracle_price_tuple &p, asset_id id)
    {
      switch (id)
      {
        case asset_id::RSV:   return p.rsv_usd;
        case asset_id::pUSDC: return p.usdc_usd;
        case asset_id::pBTC:  return p.btc_usd;
        case asset_id::pLTC:  return p.ltc_usd;
        default:              return 0;
      }
    }

    bool within_bps(uint64_t prev_val, uint64_t next_val, uint64_t max_bps)
    {
      if (prev_val == 0)
        return next_val > 0;
      const uint64_t diff = (next_val > prev_val) ? (next_val - prev_val) : (prev_val - next_val);
      return mul_div_u128(diff, 10000ULL, prev_val) <= max_bps;
    }

    uint64_t median_vec(std::vector<uint64_t> &v)
    {
      std::sort(v.begin(), v.end());
      return v[v.size() / 2];
    }
  }

  uint64_t compute_liabilities_usd_e8(const peg_supply_state &state, const oracle_price_tuple &prices)
  {
    const uint64_t l_usdc = mul_div_u128(state.supply_pusdc, prices.usdc_usd, ATOMIC_COIN);
    const uint64_t l_btc  = mul_div_u128(state.supply_pbtc,  prices.btc_usd,  ATOMIC_COIN);
    const uint64_t l_ltc  = mul_div_u128(state.supply_pltc,  prices.ltc_usd,  ATOMIC_COIN);
    return l_usdc + l_btc + l_ltc;
  }

  uint64_t compute_reserve_usd_e8(const peg_supply_state &state, const oracle_price_tuple &prices)
  {
    return mul_div_u128(state.supply_rsv, prices.rsv_usd, ATOMIC_COIN);
  }

  uint64_t compute_reserve_ratio_pct(const peg_supply_state &state, const oracle_price_tuple &prices)
  {
    const uint64_t L = compute_liabilities_usd_e8(state, prices);
    if (L == 0)
      return std::numeric_limits<uint64_t>::max();
    const uint64_t V = compute_reserve_usd_e8(state, prices);
    return mul_div_u128(V, 100ULL, L);
  }

  bool check_oracle_deviation(
    const oracle_price_tuple &prev,
    const oracle_price_tuple &next,
    uint64_t max_deviation_bps)
  {
    return within_bps(prev.usdc_usd, next.usdc_usd, max_deviation_bps)
        && within_bps(prev.btc_usd,  next.btc_usd,  max_deviation_bps)
        && within_bps(prev.ltc_usd,  next.ltc_usd,  max_deviation_bps)
        && within_bps(prev.rsv_usd,  next.rsv_usd,  max_deviation_bps);
  }

  bool medianize_oracle_proposals(
    const std::vector<oracle_price_tuple> &proposals,
    oracle_price_tuple &out_median)
  {
    if (proposals.empty())
      return false;
    std::vector<uint64_t> usdc, btc, ltc, rsv;
    usdc.reserve(proposals.size());
    btc.reserve(proposals.size());
    ltc.reserve(proposals.size());
    rsv.reserve(proposals.size());
    for (const auto &p : proposals)
    {
      if (p.usdc_usd == 0 || p.btc_usd == 0 || p.ltc_usd == 0 || p.rsv_usd == 0)
        continue;
      usdc.push_back(p.usdc_usd);
      btc.push_back(p.btc_usd);
      ltc.push_back(p.ltc_usd);
      rsv.push_back(p.rsv_usd);
    }
    if (usdc.empty())
      return false;
    out_median.usdc_usd = median_vec(usdc);
    out_median.btc_usd  = median_vec(btc);
    out_median.ltc_usd  = median_vec(ltc);
    out_median.rsv_usd  = median_vec(rsv);
    return true;
  }

  bool apply_mint_peg(
    peg_supply_state &state,
    const oracle_price_tuple &prices,
    asset_id target_asset,
    uint64_t rsv_in_atomic,
    uint64_t &out_peg_minted_atomic,
    uint64_t &out_fee_rsv_atomic)
  {
    if (rsv_in_atomic == 0 || prices.rsv_usd == 0)
      return false;
    if (target_asset != asset_id::pUSDC && target_asset != asset_id::pBTC && target_asset != asset_id::pLTC)
      return false;

    const uint64_t r_pct = compute_reserve_ratio_pct(state, prices);
    if (r_pct <= APORRITO_RESERVE_RATIO_MIN_PCT)
    {
      MWARNING("TX_MINT_PEG rejected: reserve ratio " << r_pct << "% <= R_min " << APORRITO_RESERVE_RATIO_MIN_PCT << "%");
      return false;
    }

    const uint64_t p_asset = get_asset_price(prices, target_asset);
    if (p_asset == 0)
      return false;

    out_fee_rsv_atomic = mul_div_u128(rsv_in_atomic, APORRITO_PEG_FEE_BPS, 10000ULL);
    const uint64_t net_rsv = rsv_in_atomic - out_fee_rsv_atomic;
    out_peg_minted_atomic = mul_div_u128(net_rsv, prices.rsv_usd, p_asset);
    if (out_peg_minted_atomic == 0)
      return false;

    peg_supply_state next = state;
    if (next.supply_rsv < net_rsv)
      return false;
    next.supply_rsv -= net_rsv;

    if (target_asset == asset_id::pUSDC)      next.supply_pusdc += out_peg_minted_atomic;
    else if (target_asset == asset_id::pBTC)  next.supply_pbtc  += out_peg_minted_atomic;
    else if (target_asset == asset_id::pLTC)  next.supply_pltc  += out_peg_minted_atomic;

    // Enforce per-asset liability caps for volatile assets (pBTC <= 35%, pLTC <= 20%)
    const uint64_t next_L = compute_liabilities_usd_e8(next, prices);
    if (next_L > 0)
    {
      if (target_asset == asset_id::pBTC)
      {
        const uint64_t btc_l = mul_div_u128(next.supply_pbtc, prices.btc_usd, ATOMIC_COIN);
        if (mul_div_u128(btc_l, 100ULL, next_L) > APORRITO_PBTC_CAP_PCT)
          return false;
      }
      else if (target_asset == asset_id::pLTC)
      {
        const uint64_t ltc_l = mul_div_u128(next.supply_pltc, prices.ltc_usd, ATOMIC_COIN);
        if (mul_div_u128(ltc_l, 100ULL, next_L) > APORRITO_PLTC_CAP_PCT)
          return false;
      }
    }

    if (compute_reserve_ratio_pct(next, prices) < APORRITO_RESERVE_RATIO_MIN_PCT)
      return false;

    state = next;
    return true;
  }

  bool apply_burn_peg(
    peg_supply_state &state,
    const oracle_price_tuple &prices,
    asset_id source_asset,
    uint64_t peg_in_atomic,
    uint64_t &out_rsv_minted_atomic,
    uint64_t &out_fee_rsv_atomic)
  {
    if (peg_in_atomic == 0 || prices.rsv_usd == 0)
      return false;
    const uint64_t p_asset = get_asset_price(prices, source_asset);
    if (p_asset == 0)
      return false;

    const uint64_t gross_rsv = mul_div_u128(peg_in_atomic, p_asset, prices.rsv_usd);
    out_fee_rsv_atomic = mul_div_u128(gross_rsv, APORRITO_PEG_FEE_BPS, 10000ULL);
    out_rsv_minted_atomic = gross_rsv - out_fee_rsv_atomic;

    if (source_asset == asset_id::pUSDC)
    {
      if (state.supply_pusdc < peg_in_atomic) return false;
      state.supply_pusdc -= peg_in_atomic;
    }
    else if (source_asset == asset_id::pBTC)
    {
      if (state.supply_pbtc < peg_in_atomic) return false;
      state.supply_pbtc -= peg_in_atomic;
    }
    else if (source_asset == asset_id::pLTC)
    {
      if (state.supply_pltc < peg_in_atomic) return false;
      state.supply_pltc -= peg_in_atomic;
    }
    else
    {
      return false;
    }

    state.supply_rsv += out_rsv_minted_atomic;
    return true;
  }

  bool apply_mint_rsv(
    peg_supply_state &state,
    const oracle_price_tuple &prices,
    asset_id source_asset,
    uint64_t peg_in_atomic,
    uint64_t &out_rsv_minted_atomic)
  {
    if (compute_reserve_ratio_pct(state, prices) >= APORRITO_RESERVE_RATIO_MAX_PCT)
      return false;
    uint64_t fee = 0;
    return apply_burn_peg(state, prices, source_asset, peg_in_atomic, out_rsv_minted_atomic, fee);
  }

  bool apply_redeem_rsv(
    peg_supply_state &state,
    const oracle_price_tuple &prices,
    asset_id target_asset,
    uint64_t rsv_in_atomic,
    uint64_t &out_peg_out_atomic)
  {
    uint64_t fee = 0;
    return apply_mint_peg(state, prices, target_asset, rsv_in_atomic, out_peg_out_atomic, fee);
  }
}
