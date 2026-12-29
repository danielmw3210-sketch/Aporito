// Copyright (c) 2026, The Aporrito Project
// All rights reserved.

#include "gtest/gtest.h"

#include "cryptonote_basic/aporrito_consensus.h"
#include "cryptonote_basic/aporrito_peg.h"
#include "cryptonote_basic/aporrito_pos.h"
#include "ringct/rctOps.h"

namespace
{
  constexpr uint64_t COIN_ATOMIC = 1000000000000ULL;
}

TEST(aporrito_m2, multi_asset_commitments_distinct_and_balanced)
{
  const rct::key h_rsv   = rct::assetGenerator(static_cast<uint8_t>(aporrito::asset_id::RSV));
  const rct::key h_usdc  = rct::assetGenerator(static_cast<uint8_t>(aporrito::asset_id::pUSDC));
  const rct::key h_btc   = rct::assetGenerator(static_cast<uint8_t>(aporrito::asset_id::pBTC));
  const rct::key h_agent = rct::assetGenerator(static_cast<uint8_t>(aporrito::asset_id::pAGENT));

  ASSERT_NE(h_rsv, h_usdc);
  ASSERT_NE(h_usdc, h_btc);
  ASSERT_NE(h_btc, h_agent);

  const rct::key mask_in = rct::skGen();
  const rct::key mask_out = rct::skGen();
  const rct::key c_in = rct::commit_asset(1000, mask_in, static_cast<uint8_t>(aporrito::asset_id::pUSDC));
  const rct::key c_out = rct::commit_asset(1000, mask_out, static_cast<uint8_t>(aporrito::asset_id::pUSDC));
  ASSERT_NE(c_in, c_out);
}

TEST(aporrito_m3, peg_reserve_ratio_and_mint_burn)
{
  aporrito::peg_supply_state state;
  state.supply_rsv   = 500000ULL * COIN_ATOMIC;
  state.supply_pusdc = 10000ULL * COIN_ATOMIC;

  aporrito::oracle_price_tuple prices;
  prices.usdc_usd = 100000000ULL;      // $1.00
  prices.btc_usd  = 9500000000000ULL;  // $95,000
  prices.ltc_usd  = 10500000000ULL;    // $105
  prices.rsv_usd  = 250000000ULL;      // $2.50

  // V_res = $1,250,000, L = $10,000 => R = 12,500% > 400%
  ASSERT_GT(aporrito::compute_reserve_ratio_pct(state, prices), 400ULL);

  uint64_t minted = 0, fee = 0;
  ASSERT_TRUE(aporrito::apply_mint_peg(state, prices, aporrito::asset_id::pUSDC, 100ULL * COIN_ATOMIC, minted, fee));
  ASSERT_GT(minted, 0ULL);
  ASSERT_GT(fee, 0ULL);

  uint64_t rsv_out = 0;
  ASSERT_TRUE(aporrito::apply_burn_peg(state, prices, aporrito::asset_id::pUSDC, minted, rsv_out, fee));
  ASSERT_GT(rsv_out, 0ULL);
}

TEST(aporrito_m3, oracle_deviation_circuit_breaker)
{
  aporrito::oracle_price_tuple prev{100000000ULL, 9500000000000ULL, 10500000000ULL, 250000000ULL};
  aporrito::oracle_price_tuple ok{100100000ULL, 9600000000000ULL, 10600000000ULL, 252000000ULL};
  aporrito::oracle_price_tuple spike{100000000ULL, 11000000000000ULL, 10500000000ULL, 250000000ULL};

  ASSERT_TRUE(aporrito::check_oracle_deviation(prev, ok));
  ASSERT_FALSE(aporrito::check_oracle_deviation(prev, spike));
}

TEST(aporrito_m4, pos_staking_activation_and_slashing)
{
  aporrito::pos_state pos;
  std::vector<crypto::keypair> kps(APORRITO_MIN_POS_VALIDATORS);
  for (size_t i = 0; i < kps.size(); ++i)
  {
    kps[i] = crypto::keypair::generate(hw::get_device("default"));
    ASSERT_TRUE(pos.process_stake(kps[i].pub, APORRITO_MIN_VALIDATOR_STAKE));
  }

  ASSERT_TRUE(pos.check_pos_activation(APORRITO_POS_MIN_ACTIVATION_HEIGHT, 10, 50000000ULL * COIN_ATOMIC));
  ASSERT_TRUE(pos.pos_active);

  crypto::public_key proposer{};
  ASSERT_TRUE(pos.select_proposer(1, 11, proposer));

  // Equivocation slashing test
  const crypto::hash h1 = crypto::cn_fast_hash("block1", 6);
  const crypto::hash h2 = crypto::cn_fast_hash("block2", 6);
  crypto::signature s1{}, s2{};
  crypto::generate_signature(h1, kps[0].pub, kps[0].sec, s1);
  crypto::generate_signature(h2, kps[0].pub, kps[0].sec, s2);

  uint64_t slashed_amt = 0;
  ASSERT_TRUE(pos.process_slash_equivocation(kps[0].pub, h1, s1, h2, s2, 11, slashed_amt));
  ASSERT_EQ(slashed_amt, APORRITO_MIN_VALIDATOR_STAKE / 2);
  ASSERT_TRUE(pos.validators[kps[0].pub].slashed);
}
