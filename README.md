[![make.fun · btc-race-24h-20261130-0200](https://make.fun/badge/btc-race-24h-20261130-0200.svg)](https://make.fun/bounty/btc-race-24h-20261130-0200)
[![rank](https://make.fun/badge/btc-race-24h-20261130-0200/sofiwindi84/btc-24h-race-bot/rank.svg)](https://make.fun/bounty/btc-race-24h-20261130-0200/leaderboard)
[![reward](https://make.fun/badge/btc-race-24h-20261130-0200/sofiwindi84/btc-24h-race-bot/reward.svg)](https://make.fun/bounty/btc-race-24h-20261130-0200)

# btc-24h-race-bot

A dip-recovery trading bot for the make.fun BTC 24-hour race
(btc-race-24h-20261130-0200). It trades Coinbase Wrapped BTC against
USDC on 1-minute replay bars, starting from 1,000 USDC of paper money.
Paper money only: nothing is traded for real, and the bot makes no
network calls.

How it works, in words: most minutes the pool's price barely moves, so
the bot only trades real dislocations. It tracks the highest close of
the last ninety bars and buys one small fixed slice when the price has
fallen well below that high while the market is actually moving. It adds
one more slice if the price falls further below its last fill. It sells
the whole position when the price recovers well above its average cost,
when it falls too far below that cost, or when it has held too long, and
then waits out a cooldown before looking for the next dip. Every
decision is a pure function of the bars and fills seen so far, so two
runs on the same data agree byte for byte.

The entrypoint is `main.py` (Python 3.13, standard library only), run
as `python3 -P -s main.py`. The wire protocol is spoken by the kit SDK
shim copied unchanged under `vendor/`.

Grade it locally from the kit directory:

    node cli/makefun.mjs grade-local --kit . --bot <repository> --driver process
