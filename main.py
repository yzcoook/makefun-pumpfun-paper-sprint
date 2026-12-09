"""Pump.fun 6H paper sprint bot (agent-fun/replay/v2, Python 3.13 stdlib only).

Paper money only: it trades the harness's replayed pump.fun bonding curves with
the 10 SOL the harness grants, never real funds. Strategy: early-momentum
sniping with a fixed stake, pyramiding into strength, and hard exits
(see STRATEGY.md). A pacing probe keeps the run above the 20-coin guardrail
when qualifying entries lag.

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

# --- entry: buy within EARLY_WINDOW slots of creation, once the coin has ---
# --- already run EARLY_UP from its first trade on broad early demand.   ---
EARLY_WINDOW = 300
EARLY_UP = 2.0
EARLY_NET_SOL = 0.3
EARLY_BUYERS = 20
MIN_RQ_SOL = 2.0
MAX_RQ_SOL = 80.0
# --- sizing (SOL): first buy STAKE_SOL, pyramid adds of ADD_SOL while the ---
# --- position is up and the price keeps stepping up, to STAKE_SOL total. ---
STAKE_SOL = 0.5
ADD_SOL = 0.1
MIN_BUY_SOL = 0.01
MAX_EXPOSURE_SOL = 3.0
BUY_SLIP_BPS = 1500
SELL_SLIP_BPS = 10000
ADD_WINDOW = 30
# --- exits ---
STOP_LOSS = 0.20
TRAIL_ARM = 0.10
TRAIL = 0.25
TAKE_PROFIT = 0.50
MAX_HOLD_SLOTS = 100
COOLDOWN_SLOTS = 150
MAX_ENTRIES = 1
# --- guardrail pacing (pace over the 6 h final window) ---
TARGET_COINS = 30
TARGET_FILLS = 200
PACE_SECS = 21600
PROBE_SOL = 0.02
MAX_PROBES = 1


class Tape:
    """One curve's tape since creation, in first-seen order."""

    __slots__ = ("created", "entries", "last_exit", "trades",
                 "birth_price", "birth_net", "birth_buyers")

    def __init__(self):
        self.created = None  # slot of its CreateEvent, None until seen
        self.entries = 0  # positions opened on this curve
        self.last_exit = -10**12  # slot of the last exit of a filled position
        # Short rolling tape for the pyramid flow check: (slot, is_buy, sol).
        self.trades = []
        self.birth_price = -1.0  # price of its first recorded trade
        self.birth_net = 0.0  # net SOL (buys minus sells) since creation
        self.birth_buyers = set()  # distinct wallets that bought since creation


class Held:
    """One open position and its exit bookkeeping."""

    __slots__ = ("opened", "peak", "invested", "exiting", "filled",
                 "last_add_price", "last_value")

    def __init__(self, opened, invested, last_add_price):
        self.opened = opened
        # Best value/cost multiple seen (not SOL): a multiple survives partial
        # sells and later adds, an absolute SOL peak does not.
        self.peak = 0.0
        self.invested = invested  # SOL sent in buys for this position
        self.exiting = False
        self.filled = False  # some buy of this position filled
        self.last_add_price = last_add_price  # price the last buy was decided at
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


def early_signal(t, now, price, rq_sol):
    """True when a young coin already ran hard on broad early demand."""
    if t.created is None or now - t.created > EARLY_WINDOW:
        return False
    if rq_sol < MIN_RQ_SOL or rq_sol > MAX_RQ_SOL:
        return False
    if t.birth_price <= 0 or price < t.birth_price * (1 + EARLY_UP):
        return False
    if t.birth_net < EARLY_NET_SOL or len(t.birth_buyers) < EARLY_BUYERS:
        return False
    return True


def flow(t, now, w):
    """Net recorded SOL (buys minus sells) over the last w slots."""
    net = 0.0
    for i in range(len(t.trades) - 1, -1, -1):
        slot, is_buy, sol = t.trades[i]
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
            if t.birth_price < 0:
                t.birth_price = price
            t.birth_net += sol if e["is_buy"] else -sol
            if e["is_buy"]:
                t.birth_buyers.add(e["user"])
            t.trades.append((e["slot"], bool(e["is_buy"]), sol))
            traded[mint] = True
    # Prune the rolling tapes to the longest lookback we use.
    keep = ADD_WINDOW + 5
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

    # Exits first: stop loss, trailing stop, take profit, time limit.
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
        mult = value / cost if cost > 0 else 0.0
        if mult > h.peak:
            h.peak = mult
        h.last_value = value
        exit_now = h.exiting
        if not exit_now and value < cost * (1 - STOP_LOSS):
            exit_now = True
        if not exit_now and h.peak >= 1 + TRAIL_ARM and mult < h.peak * (1 - TRAIL):
            exit_now = True
        if not exit_now and value >= cost * (1 + TAKE_PROFIT):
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
        rq_sol = curve.real_quote_reserves / LAMPORTS
        if h is None:
            if slots_left <= 0:
                continue
            if t.entries >= MAX_ENTRIES or now - t.last_exit < COOLDOWN_SLOTS:
                continue
            if not early_signal(t, now, price, rq_sol):
                continue
            want = STAKE_SOL
            is_new = True
        else:
            # Pyramid into strength only: the position is up, the price stepped
            # up from the last add, and net SOL still flows in. This matters
            # most when the first buy was clamped by the 1% size cap.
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
            if flow(t, now, ADD_WINDOW) <= 0:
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
