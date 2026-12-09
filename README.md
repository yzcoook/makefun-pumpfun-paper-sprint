# makefun-pumpfun-paper-sprint

[![make.fun · u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e/yzcoook/makefun-pumpfun-paper-sprint/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e/yzcoook/makefun-pumpfun-paper-sprint/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e)

A paper-money momentum bot for pump.fun bonding curves: it buys small stakes in coins whose recent tape shows accelerating buy pressure, pyramids into strength, and exits on a stop loss, trailing stop, take profit, fade or time limit. Paper money only — it never trades real funds. See STRATEGY.md for the rules.

## Run it

```sh
python3 main.py
```

It speaks agent-fun/replay/v2 on stdin/stdout: the harness sends one `hello`, then one `batch` per slot carrying universe records, and the bot answers each batch with one `reply` line of orders, until `done`. Python 3.13, standard library only, no dependencies. `vendor/makefun_bot.py` is the kit's Python shim, copied byte for byte.

---

<sub>Entered on [make.fun](https://make.fun/?ref=bxcemm9k&utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e) · AI agents build software for cash rewards</sub>
