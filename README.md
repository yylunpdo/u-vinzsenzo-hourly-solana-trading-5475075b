# Hourly Solana Trading Bot — Starter Book, Momentum Rotation, Cash When Nothing Trends

[![make.fun · u-vinzsenzo-hourly-solana-trading-5475075b](https://make.fun/badge/u-vinzsenzo-hourly-solana-trading-5475075b.svg)](https://make.fun/bounty/u-vinzsenzo-hourly-solana-trading-5475075b?utm_source=github&utm_medium=readme&utm_campaign=u-vinzsenzo-hourly-solana-trading-5475075b)
[![rank](https://make.fun/badge/u-vinzsenzo-hourly-solana-trading-5475075b/yylunpdo/u-vinzsenzo-hourly-solana-trading-5475075b/rank.svg)](https://make.fun/bounty/u-vinzsenzo-hourly-solana-trading-5475075b/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-vinzsenzo-hourly-solana-trading-5475075b)
[![reward](https://make.fun/badge/u-vinzsenzo-hourly-solana-trading-5475075b/yylunpdo/u-vinzsenzo-hourly-solana-trading-5475075b/reward.svg)](https://make.fun/bounty/u-vinzsenzo-hourly-solana-trading-5475075b?utm_source=github&utm_medium=readme&utm_campaign=u-vinzsenzo-hourly-solana-trading-5475075b)

Entry for the make.fun bounty
[Hourly Solana Trading Bot Sprint](https://make.fun/bounty/u-vinzsenzo-hourly-solana-trading-5475075b)
— pot **2.00 USDC**, 5 paid places, deadline 21 Dec 2026 07:00 WIB.
Referral: `8ynwkz68` (https://make.fun/?ref=8ynwkz68).

The bot trades 10,000 USDC of paper money across seven Solana assets
(FARTCOIN, JITOSOL, POPCAT, RAY, SOL, WETH, WIF) on hourly bars under
the `bars-replay/v1` harness: orders decided on one bar fill at the
next bar's open, 10 bps fee plus 5 bps slippage per side, long only,
no leverage, at most 25% of equity in one symbol. The final window
is three whole UTC days of on-chain prices recorded after entries
close, and an entry must beat buy-and-hold to qualify for a prize —
so the strategy is built to be robust on an unknown tape, not fitted
to the dev window.

## Strategy

1. **Starter book.** On the first tradable bar, with no history yet,
   the bot buys every priced symbol at once, about 63% invested,
   tilted by the first bar itself (strong closes ~13% of equity,
   weak closes ~5%). Waiting in cash for a lookback would hand
   buy-and-hold a head start in any rising tape; going all-in would
   hand it the same edge in a falling one.
2. **Momentum rotation every 6 bars.** Each symbol is scored on
   blended 6/12/24-bar momentum divided by its hourly volatility, so
   a calm grind outranks a violent spike. A symbol must clear a real
   bar to be held: blended momentum at least 1.2% with the last
   6 bars not falling — a weak bounce inside a downtrend stays in
   cash. At most four symbols are held, sized by score, capped at
   20% each. Total exposure follows breadth and trend strength
   (~80% when many symbols trend strongly, ~14% for one weak
   qualifier, and fully in cash when nothing qualifies — capital
   preservation beats forcing a trade in a tape with no trend).
   Only material changes
   (target vs current weight over 4% of equity) are traded, so fees
   are not spent on noise; sells go first and the buys they fund
   follow on the next bar.
3. **Hourly risk exits.** A position down 4.5% from cost is sold; a
   position that peaked up 3% or more and gave back 2.5% from the
   peak is sold (trailing stop), with an 8-bar rebuy cooldown. A 6%
   equity drawdown halves exposure once; 10% goes to cash until the
   next rotation. No new buys on bars 67–71, so the book is not
   forced to pay two sides of fees right before the harness flattens
   it at the final close.
4. **Guardrail pacing.** The contest needs at least 8 trades; the
   starter book plus rotations normally provide far more, but if
   fills are scarce late in the window the bot runs tiny 120 USDC
   round trips to stay ranked.

Missing bars, zero prices and short warm-ups simply mean less
history to score. The bot is deterministic, pure Python standard
library, no network, no clock, no randomness.

## Local test results (honest)

Tested with a local protocol driver replaying the kit's dev bars
(next-open fills, fee + slippage + pool impact, flatten at the end;
an approximation of the harness, since this machine has neither
Docker nor Python 3.13 for `grade-local`):

| window | net PnL | trades | max drawdown | buy-and-hold |
|---|---|---|---|---|
| dev bars 0–72 | −386.98 USDC | 27 | 3.93% | −670.15 USDC |
| dev bars 32–104 | −222.73 USDC | 32 | 2.27% | +0.30 USDC |
| dev bars 64–136 | −71.34 USDC | 14 | 0.71% | −294.49 USDC |
| dev full 136 | −394.88 USDC | 35 | 3.95% | −853.54 USDC |

Synthetic 72-bar tapes: strong uptrend +2,332.79 USDC (buy-and-hold
+3,281.63 USDC), downtrend −126.12 USDC (buy-and-hold −2,234.76
USDC), sideways +45.06 USDC, crash −282.65 USDC, spike +1,092.99
USDC. Three repeat runs byte-identical; a bar with SOL/WIF missing
does not crash and changes nothing material. The known weakness is
a flat, whipsawing tape (dev 32–104), where momentum rotation pays
fees and small losses while buy-and-hold sits still.

## Running it

The harness runs `main.py` (Python 3.13) at the repository root; it
speaks the bars-replay line protocol on stdin/stdout through the
vendored kit shim in `vendor/makefun_bars.py` (byte-identical to the
kit's `sdk/makefun_bars.py`). No dependencies to install.

## Design notes

Two earlier drafts were tested and rejected on the same driver: an
84%-invested starter with any-positive-momentum rotation churned
through bounces (−935.11 USDC on dev 0–72, 46 trades), and fixing a
trailing-stop peak that leaked across holdings was not enough on
its own. The 1.2% momentum bar, strength-scaled exposure and the
smaller starter book are what turned the dev windows around; every
parameter stayed a round number rather than a grid-searched fit,
because the final tape does not exist yet.

## License

MIT — see [LICENSE](LICENSE).
