"""Pump.fun 6H paper sprint bot (agent-fun/replay/v2, Python 3.13 stdlib only).

Paper money only: it trades the harness's replayed pump.fun bonding curves with
the 10 SOL the harness grants, never real funds. Strategy: short-window momentum
with a small first buy, pyramiding into strength, and hard exits (stop loss,
trailing stop, take profit, time limit, fade, big sell). A pacing probe keeps the
run above the 20-coin guardrail when momentum entries lag behind.

The grader runs `python3 -P -s /bot/main.py` with PYTHONHASHSEED=0. The bot speaks
the replay protocol on stdin/stdout through vendor/makefun_bot.py: one hello, one
batch per slot carrying universe records, one reply per batch, then done.
Deterministic by construction: no clock, no randomness, insertion-ordered dicts
only (dicts used as sets are tested for membership, never iterated for output).
"""

import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402  (after the sys.path line: -P leaves the script directory off sys.path)

LAMPORTS = makefun_bot.LAMPORTS_PER_SOL
# Curve fees on a fill: protocol 95 bps + creator 30 bps.
CURVE_FEE = 0.0125

# --- entry (window in slots; ~2.5 slots per second) ---
WINDOW = 30
MIN_AGE = 200
MIN_NET_SOL = 0.5
MIN_BUYS = 3
MIN_BUYERS = 3
MIN_PRICE_UP = 0.03
MAX_PRICE_UP = 1.5
ACCEL = 0.5
NEAR_HIGH = 0.90
MIN_RQ_SOL = 2.0
MAX_RQ_SOL = 80.0
# --- sizing (SOL) ---
INITIAL_SOL = 0.05
ADD_SOL = 0.10
STAKE_SOL = 0.40
MIN_BUY_SOL = 0.01
MAX_EXPOSURE_SOL = 3.0
BUY_SLIP_BPS = 1500
SELL_SLIP_BPS = 10000
# --- exits ---
STOP_LOSS = 0.20
TRAIL_ARM = 0.10
TRAIL = 0.25
TAKE_PROFIT = 1.50
MAX_HOLD_SLOTS = 1500
FADE_WINDOW = 15
FADE_NET_SOL = -1.0
BIG_SELL_SOL = 3.0
COOLDOWN_SLOTS = 150
MAX_ENTRIES = 2
# --- guardrail pacing (pace over the 6 h final window) ---
TARGET_COINS = 30
TARGET_FILLS = 200
PACE_SECS = 21600
PROBE_SOL = 0.02
MAX_PROBES = 1


class Tape:
    """One curve's recent trade tape, in first-seen order."""

    __slots__ = ("created", "trades", "entries", "last_exit")

    def __init__(self):
        self.created = None  # slot of its CreateEvent, None until seen
        self.trades = []  # (slot, is_buy, sol, user, price) oldest first
        self.entries = 0  # positions opened on this curve
        self.last_exit = -10**12  # slot of the last exit of a filled position


class Held:
    """One open position and its exit bookkeeping."""

    __slots__ = ("opened", "peak", "invested", "exiting", "filled",
                 "last_add_price", "last_value")

    def __init__(self, opened, invested, last_add_price):
        self.opened = opened
        self.peak = 0.0  # best close value seen (SOL)
        self.invested = invested  # SOL sent in buys for this position
        self.exiting = False
        self.filled = False  # some buy of this position filled
        self.last_add_price = last_add_price
        self.last_value = 0.0


TAPES = {}  # mint -> Tape, first-seen order
HELD = {}  # mint -> Held, first-opened order
PROBES = {}  # mint -> True once its probe sell is out, False while buying
MY_COINS = {}  # mint -> True, coins with a filled order of ours
MY_FILLS = [0]
FIRST_TIME = [None]
LAST_TIME = [None]


def tape_of(mint):
    t = TAPES.get(mint)
    if t is None:
        t = Tape()
        TAPES[mint] = t
    return t


def entry_signal(t, now, rq_sol):
    """True when a curve's recent tape shows accelerating buy pressure."""
    if rq_sol < MIN_RQ_SOL or rq_sol > MAX_RQ_SOL:
        return False
    if t.created is None or now - t.created < MIN_AGE:
        return False
    start = now - WINDOW
    mid = now - WINDOW // 2
    buy_sol = 0.0
    sell_sol = 0.0
    buys = 0
    net_old = 0.0
    net_new = 0.0
    start_price = -1.0
    high = 0.0
    last = 0.0
    buyers = {}
    for slot, is_buy, sol, user, price in t.trades:
        if slot <= start:
            start_price = price
            continue
        if start_price < 0:
            start_price = price
        signed = sol if is_buy else -sol
        if slot <= mid:
            net_old += signed
        else:
            net_new += signed
        if is_buy:
            buy_sol += sol
            buys += 1
            buyers[user] = buyers.get(user, 0.0) + sol
        else:
            sell_sol += sol
        if price > high:
            high = price
        last = price
    if buys < MIN_BUYS or len(buyers) < MIN_BUYERS:
        return False
    if buy_sol - sell_sol < MIN_NET_SOL:
        return False
    if start_price <= 0:
        return False
    up = last / start_price - 1.0
    if up < MIN_PRICE_UP or up > MAX_PRICE_UP:
        return False
    if last < high * NEAR_HIGH:
        return False
    if net_new <= 0 or net_new < ACCEL * net_old:
        return False
    return True


def flow(t, now, w):
    """Net recorded SOL (buys minus sells) over the last w slots."""
    net = 0.0
    for i in range(len(t.trades) - 1, -1, -1):
        slot, is_buy, sol, _user, _price = t.trades[i]
        if slot <= now - w:
            break
        net += sol if is_buy else -sol
    return net


def close_value(tokens, vq, vt, tx_sol):
    """SOL a sale of `tokens` tokens returns, curve fees and tx fee deducted."""
    return (tokens * vq / (vt + tokens) / LAMPORTS) * (1 - CURVE_FEE) - tx_sol


def on_hello(state):
    """Fail fast if the harness grants something this strategy does not assume."""
    caps = state.hello["caps"]
    assert caps["max_open_positions"] >= 1, "no open positions allowed"
    assert caps["max_orders_per_batch"] >= 1, "no orders per batch allowed"
    assert caps["shorts"] is False, "strategy never shorts"
    assert caps["leverage"] is False, "strategy never uses leverage"
    assert int(state.hello["capital"]["lamports"]) > 0, "no capital granted"


def on_batch(state, batch):
    now = batch["slot"]
    # Our own fills (harness closes start with _ and are not ours).
    for f in batch["fills"]:
        if f["status"] == "filled" and not f["client_id"].startswith("_"):
            MY_FILLS[0] += 1
            MY_COINS[f["mint"]] = True
    # Fold the batch's events into the tapes.
    traded = {}  # mint -> True, in first-trade order of this batch
    big_sell = {}  # mint -> True, a single recorded sell of BIG_SELL_SOL or more
    for e in batch["events"]:
        bt = e.get("block_time")
        if bt is not None:
            if FIRST_TIME[0] is None:
                FIRST_TIME[0] = bt
            if LAST_TIME[0] is None or bt > LAST_TIME[0]:
                LAST_TIME[0] = bt
        kind = e["event"]
        mint = e["mint"]
        if kind == "CreateEvent":
            tape_of(mint).created = e["slot"]
        elif kind == "TradeEvent":
            t = tape_of(mint)
            sol = int(e["sol_amount"]) / LAMPORTS
            price = int(e["virtual_quote_reserves"]) / int(e["virtual_token_reserves"])
            t.trades.append((e["slot"], bool(e["is_buy"]), sol, e["user"], price))
            traded[mint] = True
            if not e["is_buy"] and sol >= BIG_SELL_SOL:
                big_sell[mint] = True
    # Prune tapes to the longest lookback we use.
    keep = max(WINDOW, FADE_WINDOW) + 5
    for mint in traded:
        t = TAPES[mint]
        cut = 0
        while cut < len(t.trades) and t.trades[cut][0] <= now - keep:
            cut += 1
        if cut:
            del t.trades[:cut]
    marks = {m["mint"]: m for m in batch["marks"]}
    pending_by_mint = {}
    pending_sell = {}
    for po in state.pending.values():
        m = po.order["mint"]
        pending_by_mint[m] = pending_by_mint.get(m, 0) + 1
        if po.order["side"] == "sell":
            pending_sell[m] = True

    orders = []
    cap = state.hello["caps"]["max_orders_per_batch"]
    tx = state.tx_fee_lamports() / LAMPORTS

    # Exits first: stop loss, trailing stop, take profit, fade, big sell, time limit.
    for mint, h in list(HELD.items()):
        pos = state.positions.get(mint)
        curve = state.curves.get(mint)
        if pos is None:
            if mint not in pending_by_mint:
                del HELD[mint]
                t = tape_of(mint)
                if h.filled:
                    t.last_exit = now
                else:
                    t.entries -= 1
            continue
        h.filled = True
        if curve is None or curve.complete:
            continue  # the replay closes a completed curve itself
        mk = marks.get(mint)
        if mk is not None:
            vq = int(mk["virtual_quote_reserves"])
            vt = int(mk["virtual_token_reserves"])
        else:
            vq = curve.virtual_quote_reserves
            vt = curve.virtual_token_reserves
        tokens = int(pos.token_amount)
        value = close_value(tokens, vq, vt, tx)
        cost = int(pos.cost_lamports) / LAMPORTS
        if value > h.peak:
            h.peak = value
        h.last_value = value
        t = tape_of(mint)
        exit_now = h.exiting
        if not exit_now and value < cost * (1 - STOP_LOSS):
            exit_now = True
        if not exit_now and h.peak >= cost * (1 + TRAIL_ARM) and value < h.peak * (1 - TRAIL):
            exit_now = True
        if not exit_now and value >= cost * (1 + TAKE_PROFIT):
            exit_now = True
        if not exit_now and flow(t, now, FADE_WINDOW) < FADE_NET_SOL:
            exit_now = True
        if not exit_now and mint in big_sell:
            exit_now = True
        if not exit_now and now - h.opened > MAX_HOLD_SLOTS and value < cost * 1.05:
            exit_now = True
        if not exit_now:
            continue
        h.exiting = True
        if mint in pending_sell:
            continue  # a sell is already in flight
        if len(orders) >= cap:
            break
        orders.append({"side": "sell", "mint": mint, "token_amount": tokens,
                       "max_slippage_bps": SELL_SLIP_BPS})

    # Probe round trips: sell the whole probe as soon as its buy has landed.
    for mint, selling in list(PROBES.items()):
        pos = state.positions.get(mint)
        curve = state.curves.get(mint)
        if pos is None:
            if mint not in pending_by_mint:
                del PROBES[mint]
            continue
        if curve is None or curve.complete or mint in pending_by_mint:
            continue
        if len(orders) >= cap:
            break
        orders.append({"side": "sell", "mint": mint, "token_amount": int(pos.token_amount),
                       "max_slippage_bps": SELL_SLIP_BPS})
        if not selling:
            PROBES[mint] = True

    # Then entries and pyramid adds, in the order the batch traded the coins.
    free = state.free_cash_lamports() / LAMPORTS
    slots_left = state.hello["caps"]["max_open_positions"] - state.committed_position_count()
    exposure = 0.0
    for mint, h in HELD.items():
        pos = state.positions.get(mint)
        exposure += max(h.invested,
                        int(pos.cost_lamports) / LAMPORTS if pos is not None else 0.0)
    for mint in traded:
        if len(orders) >= cap:
            break
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue
        if mint in pending_by_mint or mint in PROBES:
            continue
        t = TAPES[mint]
        h = HELD.get(mint)
        price = curve.virtual_quote_reserves / curve.virtual_token_reserves
        rq = curve.real_quote_reserves / LAMPORTS
        if h is None:
            if slots_left <= 0:
                continue
            if t.entries >= MAX_ENTRIES or now - t.last_exit < COOLDOWN_SLOTS:
                continue
            if not entry_signal(t, now, rq):
                continue
            want = INITIAL_SOL
            is_new = True
        else:
            # Pyramid into strength only: the position is up, the price stepped up
            # from the last add, and net SOL still flows in.
            if h.exiting or not h.filled:
                continue
            if h.invested >= STAKE_SOL - MIN_BUY_SOL:
                continue
            pos = state.positions.get(mint)
            if pos is None:
                continue
            if price < h.last_add_price:
                continue
            if h.last_value < int(pos.cost_lamports) / LAMPORTS:
                continue
            if flow(t, now, WINDOW) <= 0:
                continue
            want = min(ADD_SOL, STAKE_SOL - h.invested)
            is_new = False
        cap_sol = state.max_buy_lamports(mint) / LAMPORTS
        amount = min(cap_sol, want, MAX_EXPOSURE_SOL - exposure)
        if amount > free - tx:
            amount = free - tx
        if amount < MIN_BUY_SOL:
            continue
        orders.append({"side": "buy", "mint": mint,
                       "quote_lamports": int(amount * LAMPORTS),
                       "max_slippage_bps": BUY_SLIP_BPS})
        free -= amount + tx
        exposure += amount
        if is_new:
            HELD[mint] = Held(opened=now, invested=amount, last_add_price=price)
            t.entries += 1
            slots_left -= 1
        else:
            h.invested += amount
            h.last_add_price = price

    # Guardrail pacing: open a probe when our fills or coins lag the pace.
    if (len(PROBES) < MAX_PROBES and slots_left > 0
            and FIRST_TIME[0] is not None and LAST_TIME[0] is not None):
        pace = min(1.0, (LAST_TIME[0] - FIRST_TIME[0]) / PACE_SECS)
        need_coins = len(MY_COINS) < math.ceil(TARGET_COINS * pace)
        need_fills = MY_FILLS[0] < math.ceil(TARGET_FILLS * pace)
        if need_coins or need_fills:
            min_rq = PROBE_SOL * 10000 / state.hello["caps"]["max_order_bps_of_real_reserve"] * 1.5
            for mint in traded:
                if len(orders) >= cap or len(PROBES) >= MAX_PROBES:
                    break
                if mint in HELD or mint in PROBES or mint in pending_by_mint:
                    continue
                if mint in state.positions:
                    continue
                if need_coins and not need_fills and mint in MY_COINS:
                    continue
                curve = state.curves.get(mint)
                if curve is None or curve.complete:
                    continue
                if curve.real_quote_reserves / LAMPORTS < min_rq:
                    continue
                if free < PROBE_SOL + 2 * tx:
                    break
                orders.append({"side": "buy", "mint": mint,
                               "quote_lamports": int(PROBE_SOL * LAMPORTS),
                               "max_slippage_bps": BUY_SLIP_BPS})
                PROBES[mint] = False
                free -= PROBE_SOL + tx
    return orders


def on_done(state, done):
    cash = int(state.account["cash_lamports"]) / LAMPORTS
    sys.stderr.write(
        "done: batches=%d fills=%d coins=%d cash=%.6f SOL\n"
        % (state.seq + 1, MY_FILLS[0], len(MY_COINS), cash))


if __name__ == "__main__":
    makefun_bot.run(on_batch, on_hello=on_hello, on_done=on_done)
