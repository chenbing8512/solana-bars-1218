# Regime-Gated Momentum Rotation — Solana Hourly Bars

Entry for the [Free Solana Hourly Bars Sprint: 72h Net PnL](https://make.fun/competitions/u-tidy-panda-57-1115-free-solana-e325f39e) bounty on [make.fun](https://make.fun).

![bounty](https://make.fun/badge/u-tidy-panda-57-1115-free-solana-e325f39e.svg)
![rank](https://make.fun/badge/u-tidy-panda-57-1115-free-solana-e325f39e/chenbing8512/solana-bars-1218/rank.svg)
![reward](https://make.fun/badge/u-tidy-panda-57-1115-free-solana-e325f39e/chenbing8512/solana-bars-1218/reward.svg)

## Strategy

A 72-hour long-only window is won by exposure in a rising tape and by cash
in a falling one, so this bot does both:

- **Seed basket**: 24% spread over SOL/WETH/JITOSOL/RAY on the first bar,
  before any momentum history exists.
- **Momentum rotation**: every 6 bars from bar 12, rank all seven symbols by
  a 6/12/24h momentum blend plus EMA(6/18) trend, divided by hourly
  volatility; hold the top four with positive scores, capped at 24% each.
- **Regime gate**: total exposure scales from 96% (strong tape) down to 0%
  (falling tape) using median 12h momentum blended with SOL's; in a down
  regime only a name rising on its own may be held.
- **Risk cuts**: -6% from cost or -5% trailing from the post-entry peak
  exits a position; an 8% portfolio drawdown liquidates everything and
  cools down for 12 bars.
- **No churn**: rebalances trade only weight gaps over 5 points of equity,
  and names with hourly volatility over 2.5% are halved (over 4% skipped),
  keeping fee drag well under the moves being harvested.

Deterministic, standard-library-only Python speaking
`agent-fun/bars-replay/v1` directly from `main.py`.

Entered in [u-tidy-panda-57-1115-free-solana-e325f39e](https://make.fun/bounty/u-tidy-panda-57-1115-free-solana-e325f39e) on make.fun.
