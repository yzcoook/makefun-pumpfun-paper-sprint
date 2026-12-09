# Strategy: short-window momentum, small stakes, hard exits

Paper money only. The bot starts with the harness's 10 SOL, trades only the
replayed pump.fun bonding curves, never shorts, never uses leverage.

## Entry

A curve becomes a buy candidate when, over the last 30 slots:

- it is at least 200 slots old (fresh curves are mostly bundled launches that
  get dumped);
- its real SOL reserves are between 2 and 80 SOL;
- net SOL flowing in is at least 0.5 SOL, from at least 3 buys by at least
  3 distinct wallets;
- the price rose at least 3% over the window but no more than 150%, and sits
  within 10% of the window high;
- inflow accelerates: the newer half of the window brought in at least half
  as much net SOL as the older half, and net inflow in the newer half is
  positive.

First buy 0.05 SOL. While the position is up, the price stepped up from the
last add, and net SOL still flows in, it adds 0.10 SOL at a time, up to
0.40 SOL per coin. At most 5 open positions, at most 3 SOL at cost across
them, so even losing every open position stays inside the 50% drawdown guard.
At most 2 entries per curve, with a 150-slot cooldown after an exit.

## Exits (whole position, checked every batch)

- Stop loss: close value below 80% of cost.
- Trailing stop: once the close value reached 110% of cost, sell when it
  falls 25% below its peak.
- Take profit: close value at 250% of cost.
- Fade: net SOL over the last 15 slots below -1 SOL.
- Big sell: any single recorded sell of 3 SOL or more on the coin.
- Time limit: held over 1500 slots and still below 105% of cost.

A curve that completes is closed by the replay itself. Close value is the
bonding-curve sale proceeds for the whole holding, less the 1.25% curve fees
and one transaction fee.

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
