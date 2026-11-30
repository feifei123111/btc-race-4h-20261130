"""Scalping cbBTC bot for the make.fun 4h BTC race (btc-race-4h-20261129-1500).

The race ranks only bots that fill at least 20 orders on its 4-hour
window, while every fill pays a 4 bps fee, 2 bps of modelled slippage and
constant-product impact. Those two facts pull in opposite directions, so
the bot has two components that share one account:

- A trend engine, the profit seeker. When the fast EMA sits over the
  slow one and the last half hour has real upward momentum, it buys a
  large slice of equity and rides the move behind a trailing stop. On a
  quiet window it simply stays out, which is most of the battle: cash
  loses nothing to fees.
- A pace scalper, the bar keeper. The race wants 20 fills inside its
  first 240 bars, so the bot tracks a pace target (20 fills by bar 240
  of the phase, then no more) and, while behind it, buys the sharp
  one-bar downward steps in the smallest size the venue allows and sells
  the bounce a few bars later. On this pool a sudden drop is the one
  short-horizon pattern that has historically bounced, and at 100 USDC
  a round trip's costs are near their floor. Its thresholds are scaled
  to the realised one-bar volatility (v2): a fixed 0.15% dip is two
  sigmas on the dev window but seven in a dead-quiet one, where v1
  stalled below the fill bar; in quiet regimes the scalper also cycles
  faster and its desperation tiers key off the pace deficit.

A drawdown breaker flattens everything and parks the bot if the window
turns hostile. All decisions are a deterministic function of the bars
seen so far: no clock, no randomness, no files, no network.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bars  # noqa: E402

SYMBOL = "CBBTC"

# --- trend engine -----------------------------------------------------------
T_EMA_FAST = 10          # fast EMA for the trend entry
T_EMA_SLOW = 40          # slow EMA for the trend entry
T_MOM_BARS = 20          # momentum lookback for the trend entry
T_ENTRY_MOM = 0.0030     # min momentum to enter a trend trade (0.30%)
T_REGIME_BARS = 120      # regime lookback: the two hours behind must not fall
T_TRAIL = 0.0035         # exit this far under the peak close since entry
T_STOP = 0.0030          # exit this far under the entry reference close
T_HOLD = 35              # trend time stop, in bars (v2: 120 -> 35; a momentum
                         # trade that has not worked within half an hour is
                         # dead weight, and the shorter stop frees the bot
                         # for the next signal)
T_FRACTION = 0.60        # share of equity spent on a trend entry
T_COOLDOWN = 25          # bars after a trend exit before the next trend entry

# --- pace scalper -----------------------------------------------------------
P_EMA = 20               # reference average for dip depth
P_DROP = 0.0015          # one-bar drop that arms a pace buy (0.15%)
P_DROP_LATE = 0.0008     # looser drop when well behind pace (0.08%)
P_DROP_LAST = 0.0005     # last-resort drop late in the window (0.05%)
P_LAST_BAR = 150         # bar from which the last-resort drop may fire
P_HOLD_LAST = 8          # time stop for last-resort positions, in bars
P_LATE_BAR = 195         # bar from which any downtick under the EMA may fire
P_FINAL_BAR = 220        # bar from which any close under the EMA may fire
P_TP = 0.0020            # pace take-profit above the entry reference close
P_SL = 0.0030            # pace stop below the entry reference close
P_HOLD = 12              # pace time stop, in bars
P_START_BAR = 40         # first bar (of the phase) a pace buy may fire
P_TARGET = 20            # fills to reach by P_DEADLINE bars into the phase
P_DEADLINE = 240         # the race window's length in bars

# --- pace scalper, volatility adaptation (v2) -------------------------------
# On the dev window one bar moves about 0.07%, so a fixed 0.15% drop
# threshold is about two sigmas. In a dead-quiet race window one bar may
# move only 0.02%: the same fixed threshold is then seven sigmas and
# almost never fires, which is how v1 stalled at 9 fills there. So the
# drop threshold and the take-profit are scaled to the realised one-bar
# volatility, the hold shrinks in quiet regimes (cycle time is what the
# 20-fill bar really charges), and the desperation tiers key off the
# pace deficit, not only off the clock.
VOL_BARS = 40            # one-bar returns kept for the volatility estimate
P_DROP_VOL_K = 2.0       # drop threshold = this many sigmas, capped as before
P_DROP_FLOOR = 0.0003    # never demand less than a 0.03% dip
P_TP_VOL_K = 6.0         # take-profit = this many sigmas, floored and capped
P_TP_FLOOR = 0.0008      # quiet-regime take-profit floor (0.08%)
P_QUIET_SIGMA = 0.00035  # below this one-bar sigma the regime counts as quiet
P_HOLD_QUIET = 5         # pace time stop in a quiet regime, in bars
P_PANIC_BAR = 100        # from here, far behind pace, any downtick under
                         # the average fires (v1 waited until bar 195)

# --- shared -----------------------------------------------------------------
COOLDOWN_BARS = 2        # bars to wait after an exit before entering again
MAX_ENTRIES = 90         # cap on entries per window
BREAKER_DRAWDOWN = 0.06  # flatten and halt at this equity drawdown
MAX_SLIPPAGE_BPS = 1500  # generous: fills normally land within ~15 bps
MIN_NOTIONAL = 100_000_000  # 100 USDC in quote units (the venue minimum)


class Bot:
    """All mutable bot state; rebuilt from scratch on every hello."""

    def __init__(self):
        self.closes = []          # every CBBTC close seen (price_scale units)
        self.rets = []            # recent one-bar returns (volatility estimate)
        self.last_sigma = None    # latest volatility estimate
        self.cur_tp = None        # take-profit of the open pace position
        self.ema_t_fast = None
        self.ema_t_slow = None
        self.ema_p = None
        self.mode = None          # "trend" or "pace" for the open position
        self.hold_limit = None    # time stop for the open position, in bars
        self.entry_ref = None     # close at the bar the current entry was decided on
        self.entry_seq = None     # seq of that bar
        self.peak_close = None    # highest close since the current entry
        self.fills = 0            # orders decided so far (buys + sells)
        self.cooldown_until = -1  # first seq at which a new entry is allowed
        self.trend_cooldown_until = -1  # first seq for the next trend entry
        self.peak_equity = None   # highest equity seen (quote units)
        self.halted = False       # drawdown breaker latch
        self.entries_used = 0

    def _update_indicators(self, close):
        if self.closes:
            self.rets.append(close / self.closes[-1] - 1.0)
            if len(self.rets) > VOL_BARS:
                del self.rets[: len(self.rets) - VOL_BARS]
        self.closes.append(close)
        for attr, n in (("ema_t_fast", T_EMA_FAST), ("ema_t_slow", T_EMA_SLOW), ("ema_p", P_EMA)):
            k = 2.0 / (n + 1)
            cur = getattr(self, attr)
            setattr(self, attr, float(close) if cur is None else cur + k * (close - cur))

    def _momentum(self, bars):
        """Price change over the last `bars` bars, or None while warming up."""
        if len(self.closes) < bars + 1:
            return None
        return self.closes[-1] / self.closes[-bars - 1] - 1.0

    def _sigma(self):
        """Stdev of the recent one-bar returns, or None while warming up."""
        n = len(self.rets)
        if n < 20:
            return None
        mean = sum(self.rets) / n
        return (sum((r - mean) ** 2 for r in self.rets) / n) ** 0.5


_S = Bot()


def on_hello(state):
    global _S
    _S = Bot()
    _S.peak_equity = state.equity


def on_batch(state, batch):
    s = _S
    bar = None
    for b in batch["bars"]:
        if b["symbol"] == SYMBOL:
            bar = b
    if bar is not None:
        s._update_indicators(int(bar["c"]))
    if state.warming_up or bar is None:
        return []

    close = int(bar["c"])
    s.last_sigma = s._sigma()
    holding = state.positions.get(SYMBOL)
    held_qty = holding.qty if holding is not None else 0
    elapsed = state.seq - state.warmup_bars  # bars into the scored phase

    # Drawdown breaker: track the peak; flatten and park on a bad window.
    if s.peak_equity is None or state.equity > s.peak_equity:
        s.peak_equity = state.equity
    if (
        not s.halted
        and s.peak_equity
        and state.equity < s.peak_equity * (1.0 - BREAKER_DRAWDOWN)
    ):
        s.halted = True
        if held_qty > 0:
            return [_sell(s, held_qty)]
        return []
    if s.halted:
        return []

    if held_qty > 0:
        if s.peak_close is None or close > s.peak_close:
            s.peak_close = close
        exit_now = False
        if s.mode == "trend":
            if s.peak_close is not None and close <= s.peak_close * (1.0 - T_TRAIL):
                exit_now = True
            if s.entry_ref is not None and close <= s.entry_ref * (1.0 - T_STOP):
                exit_now = True
            if s.entry_seq is not None and state.seq - s.entry_seq >= T_HOLD:
                exit_now = True
        else:  # pace position: out fast, win or lose
            tp = s.cur_tp if s.cur_tp is not None else P_TP
            if s.entry_ref is not None and close >= s.entry_ref * (1.0 + tp):
                exit_now = True
            elif s.entry_ref is not None and close <= s.entry_ref * (1.0 - P_SL):
                exit_now = True
            hold = s.hold_limit if s.hold_limit is not None else P_HOLD
            if s.entry_seq is not None and state.seq - s.entry_seq >= hold:
                exit_now = True
        if exit_now:
            if s.mode == "trend":
                s.trend_cooldown_until = state.seq + T_COOLDOWN
            s.mode = None
            s.hold_limit = None
            s.cur_tp = None
            s.entry_ref = None
            s.entry_seq = None
            s.peak_close = None
            quiet = s.last_sigma is not None and s.last_sigma < P_QUIET_SIGMA
            s.cooldown_until = state.seq + (1 if quiet else COOLDOWN_BARS)
            return [_sell(s, held_qty)]
        return []

    # Flat: trend entry first (it is the one that pays), pace entry second.
    if state.seq < s.cooldown_until or s.entries_used >= MAX_ENTRIES:
        return []
    mode = None
    notional = None
    hold_limit = None
    if len(s.closes) >= T_EMA_SLOW + T_REGIME_BARS and state.seq >= s.trend_cooldown_until:
        mom = s._momentum(T_MOM_BARS)
        regime = s._momentum(T_REGIME_BARS)
        if (
            mom is not None
            and mom >= T_ENTRY_MOM
            and regime is not None
            and regime >= 0.0
            and s.ema_t_fast is not None
            and s.ema_t_slow is not None
            and s.ema_t_fast > s.ema_t_slow
        ):
            mode = "trend"
            notional = int(min(state.cash, T_FRACTION * state.equity))
    if mode is None and elapsed >= P_START_BAR and s.fills < P_TARGET:
        # Behind pace? The target grows linearly to P_TARGET by P_DEADLINE.
        due = min(P_TARGET, (P_TARGET * elapsed) // P_DEADLINE + 2)
        if s.fills < due and len(s.closes) >= P_EMA + 1 and s.ema_p is not None:
            one_bar = close / s.closes[-2] - 1.0
            deficit = due - s.fills
            sigma = s.last_sigma
            thr = P_DROP if deficit <= 4 else P_DROP_LATE
            if sigma is not None:
                # Scale the dip demand to the regime's own noise: two
                # sigmas here is what 0.15% was on the dev window.
                thr = min(thr, max(P_DROP_FLOOR, P_DROP_VOL_K * sigma))
            last_resort = False
            any_tick = False
            any_close = False
            if elapsed >= P_LAST_BAR and deficit > 4:
                thr = min(thr, P_DROP_LAST)  # window running out: smaller dips
                last_resort = True
            if elapsed >= P_PANIC_BAR and deficit >= 3:
                any_tick = True  # far behind: any downtick under the average
                last_resort = True
            if elapsed >= P_LATE_BAR and deficit > 2:
                any_tick = True
                last_resort = True
            if elapsed >= P_FINAL_BAR and deficit > 0:
                any_close = True  # any close at all will do
                last_resort = True
            if any_close or (close < s.ema_p and (any_tick or one_bar <= -thr)):
                mode = "pace"
                notional = MIN_NOTIONAL
                if last_resort:
                    hold_limit = P_HOLD_LAST
                    if sigma is not None and sigma < P_QUIET_SIGMA:
                        hold_limit = P_HOLD_QUIET + 1  # desperation, but fast
                elif sigma is not None and sigma < P_QUIET_SIGMA:
                    hold_limit = P_HOLD_QUIET  # cycle faster while it is quiet
                if sigma is not None:
                    s.cur_tp = min(P_TP, max(P_TP_FLOOR, P_TP_VOL_K * sigma))
    if mode is None or notional is None or notional < MIN_NOTIONAL:
        return []
    s.mode = mode
    s.hold_limit = hold_limit
    s.entry_ref = close
    s.entry_seq = state.seq
    s.peak_close = close
    s.entries_used += 1
    s.fills += 1
    return [
        {
            "side": "buy",
            "symbol": SYMBOL,
            "notional_quote_units": notional,
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
        }
    ]


def _sell(s, qty):
    s.fills += 1
    return {
        "side": "sell",
        "symbol": SYMBOL,
        "qty": qty,
        "max_slippage_bps": MAX_SLIPPAGE_BPS,
    }


if __name__ == "__main__":
    makefun_bars.run(on_batch, on_hello=on_hello)
