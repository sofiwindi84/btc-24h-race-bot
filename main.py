"""Dip-recovery bot for agent-fun/bars-replay/v1 (CBBTC/USDC, 1-minute bars).

Design, in words: the pool's price barely moves most minutes, so the bot
only trades real dislocations. It watches the highest close of the last
ninety bars and buys one small fixed slice when the price has fallen well
below that high while the market is actually moving. It adds one more
slice if the price falls further below its last fill. It sells the whole
position when the price recovers well above its average cost, when it
falls too far below that cost, or when it has held too long, and then
waits out a cooldown before looking for the next dip. It also skips
dead-flat stretches: when the average absolute 1-bar move is too small,
no trade could cover its own costs, so it stands aside. Every decision is
a pure function of the bars and fills seen so far: no clock, no
environment, no randomness, so two runs on the same data agree byte for
byte. Paper money only; nothing is traded for real.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SYMBOL = "CBBTC"
BPS = 10_000

# --- strategy thresholds (bars / basis points / quote units) ----------------
REF_BARS = 90              # trailing window for the high the dip is measured from
DIP_BPS = 48               # fall from the trailing high that marks a dip
SLICE_QUOTE = 150_000_000  # 150 USDC spent on each buy
CAP_QUOTE = 500_000_000    # 500 USDC: most the position may be worth
ADD_DROP_BPS = 28          # further fall below the last fill that adds one slice
MAX_ADDS = 1               # at most one averaging-down buy per position
BOUNCE_BPS = 70            # recovery above average cost that sells the position
STOP_BPS = 45              # fall below average cost that sells the position
HOLD_MAX_BARS = 90         # longest a position is held
COOLDOWN_BARS = 15         # bars to wait after an exit before re-entering
VOL_BARS = 12              # bars the activity filter averages over
VOL_MIN_BPS = 2            # mean |1-bar move| must clear this to trade
MIN_HISTORY = 12           # bars of history before the first entry
MAX_SLIPPAGE_BPS = 150     # bound on the move from the latest close, all-in
ENTRY_STOP_OFFSET = 1400   # no new entries at or after warmup + this many bars
FLATTEN_OFFSET = 1430      # force any position flat at or after warmup + this
MIN_NOTIONAL_FALLBACK = 1_000_000  # 1 USDC in quote units


class DipGridBot:
    def __init__(self):
        self.closes = []            # closes seen so far, ints at price_scale
        self.last_t = None          # close time of the last bar actually seen
        self.last_fill_price = None  # price of the most recent buy fill
        self.entry_seq = None       # batch seq whose fills opened the position
        self.adds = 0               # averaging-down buys in this position
        self.cooldown_until = -1    # no entries at or before this batch seq

    # -- fills --------------------------------------------------------------
    def _apply_fills(self, fills, seq, holding_qty):
        for fill in fills:
            if fill.get("symbol") != SYMBOL or fill.get("status") != "filled":
                continue
            if fill.get("side") == "buy":
                if self.entry_seq is None:
                    self.entry_seq = seq
                    self.adds = 0
                else:
                    self.adds += 1
                self.last_fill_price = int(fill["price"])
            elif fill.get("side") == "sell":
                if holding_qty <= 0:
                    self.entry_seq = None
                    self.adds = 0
                    self.last_fill_price = None
                    self.cooldown_until = seq + COOLDOWN_BARS

    # -- indicators ---------------------------------------------------------
    def _activity_bps(self):
        """Mean absolute 1-bar move over the last VOL_BARS bars, in bps."""
        if len(self.closes) <= VOL_BARS:
            return None
        total = 0
        for i in range(len(self.closes) - VOL_BARS, len(self.closes)):
            prev = self.closes[i - 1]
            if prev > 0:
                total += abs(self.closes[i] - prev) * BPS // prev
        return total // VOL_BARS

    def _average_price(self, state):
        """Average cost of the open position, in price-scale ints."""
        holding = state.positions.get(SYMBOL)
        if holding is None or holding.qty <= 0 or holding.cost <= 0:
            return None
        sym = state.symbols[SYMBOL]
        scale = 10 ** (sym["qty_scale"] + sym["price_scale"] - state.hello["capital"]["quote_scale"])
        return holding.cost * scale // holding.qty

    # -- decisions ------------------------------------------------------------
    def on_batch(self, state, batch):
        holding = state.positions.get(SYMBOL)
        qty = holding.qty if holding is not None else 0
        self._apply_fills(batch.get("fills", []), state.seq, qty)
        if qty > 0 and self.entry_seq is None:
            # Holding without a recorded fill (defensive): anchor on this batch.
            self.entry_seq = state.seq
            self.adds = 0
            close = state.close(SYMBOL)
            if close is not None:
                self.last_fill_price = close
        if qty <= 0:
            self.entry_seq = None
            self.adds = 0
            self.last_fill_price = None

        bar = state.latest.get(SYMBOL)
        if bar is None:
            return []
        if bar["t"] == self.last_t:
            # No new bar for the symbol this minute (a gap minute): never
            # count one bar twice, and place no orders into the unknown.
            return []
        self.last_t = bar["t"]
        close = int(bar["c"])
        self.closes.append(close)

        if state.warming_up:
            return []
        if qty > 0:
            return self._maybe_exit(state, close, qty)
        return self._maybe_enter(state, close)

    def _sell_all(self, qty):
        return [{
            "side": "sell",
            "symbol": SYMBOL,
            "qty": str(qty),
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
        }]

    def _buy_slice(self, state, qty):
        try:
            min_notional = int(state.hello["fees"]["min_notional_quote_units"])
        except (KeyError, TypeError, ValueError):
            min_notional = MIN_NOTIONAL_FALLBACK
        notion = SLICE_QUOTE
        room = state.weight_room(SYMBOL)
        if room > 0 and notion > room:
            notion = room
        held = state.value(SYMBOL, qty) if qty > 0 else 0
        if notion > CAP_QUOTE - held:
            notion = CAP_QUOTE - held
        if notion > state.cash:
            notion = state.cash
        if notion < min_notional:
            return []
        return [{
            "side": "buy",
            "symbol": SYMBOL,
            "notional_quote_units": notion,
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
        }]

    def _maybe_exit(self, state, close, qty):
        # 1. End-of-window flatten.
        if state.seq >= state.warmup_bars + FLATTEN_OFFSET:
            return self._sell_all(qty)
        avg = self._average_price(state)
        if avg is None:
            return []
        # 2. Stop-loss below average cost.
        if close * BPS <= avg * (BPS - STOP_BPS):
            return self._sell_all(qty)
        # 3. Recovery above average cost.
        if close * BPS >= avg * (BPS + BOUNCE_BPS):
            return self._sell_all(qty)
        # 4. Time limit.
        if self.entry_seq is not None and state.seq - self.entry_seq > HOLD_MAX_BARS:
            return self._sell_all(qty)
        # 5. One averaging-down buy, deeper below the last fill.
        if self.adds < MAX_ADDS and self.last_fill_price is not None:
            held = state.value(SYMBOL, qty)
            if held < CAP_QUOTE and close * BPS <= self.last_fill_price * (BPS - ADD_DROP_BPS):
                return self._buy_slice(state, qty)
        return []

    def _maybe_enter(self, state, close):
        if len(self.closes) < MIN_HISTORY:
            return []
        if state.seq >= state.warmup_bars + ENTRY_STOP_OFFSET:
            return []
        if state.seq <= self.cooldown_until:
            return []
        if state.cash <= 0:
            return []
        activity = self._activity_bps()
        if activity is None or activity <= VOL_MIN_BPS:
            return []
        ref = max(self.closes[-REF_BARS:])
        if close * BPS > ref * (BPS - DIP_BPS):
            return []
        return self._buy_slice(state, 0)


def on_batch(state, batch):
    return _BOT.on_batch(state, batch)


_BOT = DipGridBot()

if __name__ == "__main__":
    makefun_bars.run(on_batch)
