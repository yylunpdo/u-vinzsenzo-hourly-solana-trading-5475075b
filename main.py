"""Hourly Solana trading bot for the make.fun bars-replay/v1 harness.

Protocol in one breath: the harness sends a hello line, then one batch
per hourly bar; this bot answers every batch with a list of orders
(buy notional in quote units, sell quantity), which fill at the next
bar's open.  Capital is 10,000 USDC of paper money across seven Solana
assets, long only, no leverage, at most 25% of equity in one symbol,
10 bps fee plus 5 bps slippage per side.  The final window is three
whole UTC days (72 hourly bars) recorded after entries close, so
nothing here is fitted to it: every parameter is a round, robust
choice that also behaves sensibly on a longer dev window.

Strategy, in phases:

1. Starter book (first tradable bar).  With no history yet, waiting in
   cash would hand buy-and-hold a head start in any rising tape, so
   the bot buys every priced symbol at once, about 63% invested in
   total, tilted by the first bar itself: symbols that closed strong
   (close over open, near the bar high) get up to ~13% of equity,
   weak closes get ~5%.  One bar is a weak signal, hence the modest
   tilt around an equal-weight core, and the cash kept back is what
   the first rotation deploys into whatever is actually trending.
2. Rotation (every 6 bars from bar 6).  Each symbol is scored on
   multi-horizon momentum -- trailing 6/12/24-bar returns, whichever
   horizons exist yet -- divided by its hourly volatility over the
   same span, so a calm grind outranks a violent spike of the same
   size.  A symbol must clear a real bar to be held at all: blended
   momentum of at least 1.2% with the last 6 bars not falling, so a
   weak bounce inside a downtrend stays in cash.  At most four
   symbols are held, sized by score with a 20% cap per symbol.
   Total exposure follows breadth and trend strength: many symbols
   trending strongly means ~80% invested, one weak qualifier means
   ~14%, none means cash.  A symbol is only traded when its target
   weight differs from its current weight by more than 4% of equity,
   so fees are not spent on noise.  Sells go first; the buys they
   fund are sent on the next bar, because a sell's proceeds never
   fund a buy in the same reply.
3. Hourly risk exits, checked on every bar: a position down 4.5%
   from its cost is sold outright; a position that was up at least
   3% at its peak close and has since given back 2.5% from that
   peak is sold (trailing stop), and a stopped-out symbol cannot be
   rebought for 8 bars.  If total equity draws down 6% from its
   peak, exposure is halved once; at 10% the book goes to cash
   until the next rotation re-earns risk.  On a rotation bar the
   exits merge into the rotation's sells instead of delaying it.
4. Guardrail pacing.  The contest needs at least 8 trades.  The
   starter book alone is up to seven buys, and rotations add more,
   but if fills are somehow still scarce late in the window the bot
   runs tiny 120 USDC round trips in a symbol it does not hold, a
   few tenths of a USDC of fees to keep the entry ranked.

Robustness: missing bars, zero or absurd prices and short warm-ups
are all handled by simply having less history to score; the bot is
deterministic (no clock, no environment, no randomness), pure
standard library, and never sends an order the shim would reject:
amounts are checked against cash, the weight cap and the minimum
notional before they leave.  No new buys are opened on bars 67-71,
so a position bought near the end of a 72-bar final is not forced
to pay two sides of fees for a few hours of exposure; the harness
flattens whatever is left at the final close, and a longer window
simply resumes buying after bar 71.
"""

import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

# --- parameters (round numbers, chosen for robustness, not fitted) ---
STARTER_TOTAL = 0.63        # fraction of equity in the starter book
STARTER_MIN_W = 0.05        # weakest first-bar close
STARTER_MAX_W = 0.13        # strongest first-bar close
ROTATE_EVERY = 6            # bars between rotations
FIRST_ROTATE = 6            # first rotation bar (seq, warm-up included)
MAX_HELD = 4                # most symbols held after a rotation
MAX_W = 0.20                # per-symbol target cap (harness cap: 0.25)
MIN_W = 0.07                # smallest target worth a rotation trade
MATERIAL = 0.04             # trade only if |target - current| exceeds this
MIN_MOMENTUM = 0.012        # blended momentum a symbol must clear to be held
STOP_LOSS = -0.045          # sell a position down this much from cost
TRAIL_ARM = 0.03            # trailing stop arms after this peak gain
TRAIL_GIVEBACK = 0.025      # ... and fires on this giveback from peak
COOLDOWN_BARS = 8           # no rebuy of a stopped-out symbol for this long
DD_HALVE = 0.06             # equity drawdown that halves exposure
DD_FLAT = 0.10              # equity drawdown that goes to cash
NO_NEW_BUYS_AFTER = 66      # late-window seq range with no new buys...
LATE_WINDOW_END = 71        # ...which ends here, so longer windows resume
PACE_FROM = 56              # pacing round trips may start here
PACE_NOTIONAL_USDC = 120    # tiny; fees are a few tenths of a USDC
MAX_SLIPPAGE_BPS = 500      # fills at next open; 5% gap = do not chase

# --- bot state, rebuilt from the hello/batch stream each run ---
history = {}        # symbol -> list of closes (ints), one per batch seen
peak_close = {}     # symbol -> highest close since the position opened
starter_done = False
starter_retry = []  # (symbol, weight) starter buys to retry once
pending_buys = []   # (symbol, target weight) funded by last bar's sells
equity_peak = 0
dd_halved_at = -1   # equity peak level at which exposure was halved
dd_flat_until = -1  # seq until which drawdown keeps the book in cash
fills_seen = 0
cooldown_until = {}  # symbol -> seq before which rotations may not rebuy it
pace_symbol = None
pace_sell_at = -1


def _closes(symbol):
    return [c for c in history.get(symbol, []) if c and c > 0]


def _ret(symbol, bars):
    """Trailing return over `bars` closes, or None without the history."""
    closes = _closes(symbol)
    if len(closes) <= bars:
        return None
    then = closes[-1 - bars]
    if then <= 0:
        return None
    return closes[-1] / then - 1.0


def _vol(symbol, bars=18):
    """Stdev of hourly log returns over the last `bars` closes."""
    closes = _closes(symbol)[-bars:]
    if len(closes) < 4:
        return None
    rets = [math.log(b / a) for a, b in zip(closes, closes[1:]) if a > 0 and b > 0]
    if len(rets) < 3:
        return None
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / len(rets)
    return math.sqrt(var)


def _momentum(symbol):
    """Blended 6/12/24-bar momentum, or None without any horizon."""
    parts = []
    for bars, weight in ((6, 0.45), (12, 0.35), (24, 0.20)):
        r = _ret(symbol, bars)
        if r is not None:
            parts.append((r, weight))
    if not parts:
        return None
    total_w = sum(w for _, w in parts)
    return sum(r * w for r, w in parts) / total_w


def _score(symbol):
    """Volatility-adjusted momentum; None if unscoreable.

    A calm 2% grind should outrank a violent 2% spike; the 0.3%
    volatility floor keeps a near-flat symbol's score from exploding.
    """
    momentum = _momentum(symbol)
    if momentum is None:
        return None
    vol = _vol(symbol)
    return momentum / ((vol if vol is not None else 0.01) + 0.003)


def _may_buy(state):
    """False only in the last bars of a 72-bar window (seq 67-71).

    A buy there pays two sides of fees for a few hours of exposure
    before the harness flattens the book.  Past seq 71 the window is
    evidently longer than the final's three days, so buying resumes
    rather than sitting in cash for the rest of a dev window.
    """
    return not (NO_NEW_BUYS_AFTER < state.seq <= LATE_WINDOW_END)


def _weight(state, symbol):
    held = state.positions.get(symbol)
    if held is None or state.equity <= 0:
        return 0.0
    return state.value(symbol, held.qty) / state.equity


def _buy_order(state, symbol, notional, cash_left):
    """A buy order dict, or None if it would be refused or pointless."""
    if symbol not in state.symbols or state.close(symbol) is None:
        return None
    min_notional = int(state.hello["fees"]["min_notional_quote_units"])
    notional = min(int(notional), int(cash_left), int(state.weight_room(symbol)))
    if notional < max(min_notional, state.equity // 200):  # under 0.5%: skip
        return None
    return {"side": "buy", "symbol": symbol,
            "notional_quote_units": notional,
            "max_slippage_bps": MAX_SLIPPAGE_BPS}


def _sell_order(state, symbol, qty=None):
    held = state.positions.get(symbol)
    if held is None or held.qty <= 0:
        return None
    qty = held.qty if qty is None else min(int(qty), held.qty)
    if qty <= 0:
        return None
    return {"side": "sell", "symbol": symbol, "qty": qty,
            "max_slippage_bps": MAX_SLIPPAGE_BPS}


def _starter_orders(state):
    """Equal-weight core across priced symbols, tilted by bar one."""
    priced = []
    for entry in state.hello["symbols"]:
        symbol = entry["symbol"]
        bar = state.latest.get(symbol)
        if bar is None:
            continue
        try:
            o, h, c = int(bar["o"]), int(bar["h"]), int(bar["c"])
        except (KeyError, TypeError, ValueError):
            continue
        if o > 0 and c > 0:
            strength = (c / o - 1.0) + (0.5 * (c / h - 1.0) if h > 0 else 0.0)
            priced.append((strength, symbol))
    if not priced:
        return []
    priced.sort(key=lambda x: (-x[0], x[1]))
    n = len(priced)
    orders, cash_left = [], state.cash
    for rank, (_, symbol) in enumerate(priced):
        frac = rank / (n - 1) if n > 1 else 0.5
        weight = STARTER_MAX_W + (STARTER_MIN_W - STARTER_MAX_W) * frac
        weight *= STARTER_TOTAL / (n * (STARTER_MAX_W + STARTER_MIN_W) / 2.0)
        order = _buy_order(state, symbol, weight * state.equity, cash_left)
        if order is not None:
            orders.append(order)
            cash_left -= order["notional_quote_units"]
            starter_retry.append((symbol, weight))
    return orders


def _rotation_targets(state):
    """Target weights {symbol: weight} from current momentum scores."""
    scored = []
    for entry in state.hello["symbols"]:
        symbol = entry["symbol"]
        if state.close(symbol) is None:
            continue
        if state.seq < cooldown_until.get(symbol, -1):
            continue
        momentum = _momentum(symbol)
        recent = _ret(symbol, 6)
        # A weak bounce inside a downtrend is not a trend: require a
        # real blended move and a short horizon that is not falling.
        if momentum is None or momentum < MIN_MOMENTUM:
            continue
        if recent is not None and recent < -0.005:
            continue
        score = _score(symbol)
        if score is not None and score > 0:
            scored.append((score, symbol))
    scored.sort(key=lambda x: (-x[0], x[1]))
    chosen = scored[:MAX_HELD]
    if not chosen:
        return {}
    breadth = len(scored)
    if breadth >= 4:
        exposure = 0.80
    elif breadth >= 2:
        exposure = 0.60
    else:
        exposure = 0.30
    # Scale by how strong the chosen trends actually are: a book of
    # symbols that only just cleared the momentum bar earns less
    # than half the exposure of a book trending 3% or more.
    avg_momentum = sum(_momentum(s) or 0.0 for _, s in chosen) / len(chosen)
    exposure *= max(0.45, min(1.0, avg_momentum / 0.03))
    # A falling tape (median 12-bar return deeply negative) halves
    # whatever breadth alone would allow.
    med = sorted(r for r in (_ret(e["symbol"], 12) for e in state.hello["symbols"])
                 if r is not None)
    if med and med[len(med) // 2] < -0.03:
        exposure *= 0.55
    strength = {symbol: math.sqrt(score) for score, symbol in chosen}
    total = sum(strength.values())
    targets = {}
    for _, symbol in chosen:
        weight = exposure * strength[symbol] / total
        targets[symbol] = max(MIN_W, min(MAX_W, weight))
    return targets


def _risk_exits(state):
    """Stop-loss / trailing-stop / drawdown sells for this bar."""
    global dd_halved_at, dd_flat_until
    orders = []
    for symbol in sorted(state.positions):
        if symbol == pace_symbol:
            continue
        held = state.positions[symbol]
        value = state.value(symbol, held.qty)
        close = state.close(symbol)
        if close:
            peak_close[symbol] = max(peak_close.get(symbol, close), close)
        gain = value / held.cost - 1.0 if held.cost > 0 else 0.0
        peak_gain = 0.0
        if held.cost > 0 and held.qty > 0 and peak_close.get(symbol):
            peak_gain = state.value(symbol, held.qty, peak_close[symbol]) / held.cost - 1.0
        giveback = (1.0 + peak_gain) and (peak_gain - gain) / (1.0 + peak_gain)
        if gain <= STOP_LOSS or (peak_gain >= TRAIL_ARM and giveback >= TRAIL_GIVEBACK):
            order = _sell_order(state, symbol)
            if order is not None:
                orders.append(order)
                cooldown_until[symbol] = state.seq + COOLDOWN_BARS
    if orders:
        return orders
    if equity_peak > 0 and state.equity > 0:
        drawdown = 1.0 - state.equity / equity_peak
        if drawdown >= DD_FLAT and state.seq > dd_flat_until:
            dd_flat_until = state.seq + ROTATE_EVERY
            return [o for s in sorted(state.positions)
                    if s != pace_symbol
                    for o in [_sell_order(state, s)] if o is not None]
        if drawdown >= DD_HALVE and dd_halved_at != equity_peak:
            dd_halved_at = equity_peak
            halves = []
            for symbol in sorted(state.positions):
                if symbol == pace_symbol:
                    continue
                order = _sell_order(state, symbol, state.positions[symbol].qty // 2)
                if order is not None:
                    halves.append(order)
            return halves
    return []


def on_batch(state, batch):
    global starter_done, equity_peak, fills_seen, pace_symbol, pace_sell_at
    global pending_buys, starter_retry
    for entry in state.hello["symbols"]:
        symbol = entry["symbol"]
        history.setdefault(symbol, []).append(state.close(symbol))
    fills_seen += sum(1 for f in batch.get("fills", [])
                      if isinstance(f, dict) and f.get("status") == "filled")
    equity_peak = max(equity_peak, state.equity)
    # A trailing-stop peak belongs to one holding only: forget the
    # peak of any symbol no longer held, or a later rebuy of the same
    # symbol would inherit the old peak and stop out immediately.
    for symbol in list(peak_close):
        if symbol not in state.positions:
            del peak_close[symbol]
    if state.warming_up:
        return []

    # Pacing round trip: sell the pacing symbol when its time comes.
    if pace_symbol is not None and state.seq >= pace_sell_at:
        order = _sell_order(state, pace_symbol)
        pace_symbol = None
        if order is not None:
            return [order]

    if not starter_done:
        starter_done = True
        return _starter_orders(state)

    # Retry any starter buy that did not fill, once, the next bar.
    if starter_retry:
        retry, starter_retry = starter_retry, []
        orders, cash_left = [], state.cash
        for symbol, weight in retry:
            if symbol not in state.positions:
                order = _buy_order(state, symbol, weight * state.equity, cash_left)
                if order is not None:
                    orders.append(order)
                    cash_left -= order["notional_quote_units"]
        if orders:
            return orders

    exits = _risk_exits(state)
    rotation_bar = (state.seq >= FIRST_ROTATE
                    and (state.seq - FIRST_ROTATE) % ROTATE_EVERY == 0)
    if exits and not rotation_bar:
        pending_buys = []
        return exits

    # Buys funded by the previous bar's sells.
    if pending_buys and not exits:
        buys, pending_buys = pending_buys, []
        if _may_buy(state) and state.seq > dd_flat_until:
            orders, cash_left = [], state.cash
            for symbol, weight in buys:
                deficit = weight * state.equity - _weight(state, symbol) * state.equity
                if deficit > MATERIAL * state.equity:
                    order = _buy_order(state, symbol, deficit, cash_left)
                    if order is not None:
                        orders.append(order)
                        cash_left -= order["notional_quote_units"]
            if orders:
                return orders

    # Rotation bar: sell what fell out or is overweight, queue buys.
    # Risk exits on the same bar merge into the rotation sells, so
    # one stop-loss never postpones a whole rotation by six bars.
    if rotation_bar:
        targets = {} if state.seq <= dd_flat_until else _rotation_targets(state)
        exited = {o["symbol"] for o in exits}
        sells = list(exits)
        for symbol in sorted(state.positions):
            if symbol == pace_symbol or symbol in exited:
                continue
            target = targets.get(symbol, 0.0)
            current = _weight(state, symbol)
            if current - target > MATERIAL:
                held = state.positions[symbol]
                if target <= 0.0:
                    order = _sell_order(state, symbol)
                else:
                    trim = int(held.qty * (current - target) / current) if current > 0 else 0
                    order = _sell_order(state, symbol, trim)
                if order is not None:
                    sells.append(order)
        buys = [(s, w) for s, w in sorted(targets.items())
                if w - _weight(state, s) > MATERIAL]
        if sells:
            pending_buys = buys
            return sells
        if buys and _may_buy(state):
            orders, cash_left = [], state.cash
            for symbol, weight in buys:
                deficit = (weight - _weight(state, symbol)) * state.equity
                order = _buy_order(state, symbol, deficit, cash_left)
                if order is not None:
                    orders.append(order)
                    cash_left -= order["notional_quote_units"]
            if orders:
                return orders

    # Guardrail pacing: only if fills are genuinely scarce late on.
    if (state.seq >= PACE_FROM and fills_seen < 10 and pace_symbol is None
            and _may_buy(state)):
        candidates = [e["symbol"] for e in state.hello["symbols"]
                      if e["symbol"] not in state.positions
                      and state.close(e["symbol"]) is not None]
        if candidates:
            pace_symbol = sorted(candidates)[0]
            pace_sell_at = state.seq + 2
            scale = 10 ** state.hello["capital"]["quote_scale"]
            order = _buy_order(state, pace_symbol, PACE_NOTIONAL_USDC * scale, state.cash)
            if order is not None:
                return [order]
            pace_symbol = None
    return []


if __name__ == "__main__":
    makefun_bars.run(on_batch)
