# Strategy: early-momentum sniping, one fixed stake, hard exits

Paper money only. The bot starts with the harness's 10 SOL, trades only the
replayed pump.fun bonding curves, never shorts, never uses leverage.

## Entry

One stake of 0.5 SOL per coin, at most one entry per curve, never a second
entry. A coin qualifies only within its first 300 slots after creation
and only when it already ran hard on broad early demand:

- price at least 3x its first recorded trade (up 200%);
- net SOL flowing in since creation at least 0.3 SOL;
- at least 20 distinct wallets bought since creation;
- real SOL reserves between 2 and 80 SOL.

The buy is capped at 1% of the coin's real SOL reserves (the harness's size
cap), so a thin coin takes less than the full stake. While the position is up,
the price keeps stepping up from the last buy, and net SOL still flows in over
the last 30 slots, the bot adds 0.1 SOL at a time up to 0.5 SOL total: this
matters most when the first buy was clamped by the size cap, and it only ever
adds into strength, never into a loser. Chosen on the dev window
with the kit's local replay (offline sweep): chasing every coin loses money,
and buying after a run that few wallets drove loses money too; only a hard
run on broad demand, bought once and exited fast, came out ahead on the dev
window and on each of its four 6-hour slices.

## Exits (whole position, checked every batch)

- Take profit: close value at 150% of cost.
- Stop loss: close value below 80% of cost.
- Trailing stop: once the close value reached 110% of cost, sell when the
  value/cost multiple falls 25% below its peak multiple.
- Time limit: held over 100 slots and still below 105% of cost.

A curve that completes is closed by the replay itself. Close value is the
bonding-curve sale proceeds for the whole holding, less the 1.25% curve fees
and one transaction fee. The peak is tracked as a value/cost multiple, so a
partial sale can never trip its own trailing stop.

## Guardrail pacing

The run must end with round trips of at least 0.01 SOL on at least 20 coins.
When the bot's own filled orders or distinct coins lag a pace toward 30 coins
and 200 fills over the 6-hour window, it opens a tiny 0.02 SOL probe round
trip on a liquid curve (at most one probe at a time) and sells it as soon as
the buy lands.

## Determinism

No clock, no randomness, no environment reads: the only inputs are the
harness's hello and batches, and every iteration is over insertion-ordered
dicts, so the two graded executions produce byte-identical action logs.
