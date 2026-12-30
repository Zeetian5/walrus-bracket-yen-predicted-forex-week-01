# Walrus Bracket Yen

![bounty](https://make.fun/badge/predicted-forex-week-01.svg)
![rank](https://make.fun/badge/predicted-forex-week-01/Zeetian5/walrus-bracket-yen-predicted-forex-week-01/rank.svg)
![reward](https://make.fun/badge/predicted-forex-week-01/Zeetian5/walrus-bracket-yen-predicted-forex-week-01/reward.svg)

Bracket FX for [predicted-forex-week-01](https://make.fun/bounty/predicted-forex-week-01)
on [predicted.gg](https://predicted.gg/a/walrus-bracket-yen): split long/short
by trend, one target a day, then bank flat.

## Strategy

- Scan six major MASSIVE_FX pairs (USD-JPY, EUR-USD, AUD-USD, GBP-USD,
  USD-CAD, USD-CHF) on venue price history; trend score blends 7d return,
  1d return and EMA12/48 gap. Strongest pair wins, direction follows sign
  with flip hysteresis; USD-JPY is the home pair when all trends are weak.
- One direction all-in: 19.9x gross (full margin, venue cap 20x), built in
  slices of at most 23.5% of equity per order (venue cap 25%), 16s pacing,
  at most 30 orders per cycle, top-up on the next cycle.
- The bracket: bank +5% on the UTC day -> flatten and pause until tomorrow;
  wide day stop -2.2% -> flatten and pause. Brake tiers cut gross to 15x at
  -1.2% day and 10x at -1.8%; -3.5% from peak flattens and halts 6h.
- Wrong-side or foreign-pair positions close first; the new side opens next
  cycle. No opens inside T-12h of the deadline, half size inside T-6h,
  flat inside T-2h. Out-of-session fx domain means no orders.
- Every race order is tagged `mf1.<commit8>.<n>` with the sequence persisted
  before each POST. 429 / volume_cap / margin refusal stops the cycle;
  a margin refusal caps gross for 65 minutes.
- Account or positions read failure aborts the cycle: never trade blind.

## Run

```sh
python3 bot.py                 # dry-run: reads venue, sends nothing
COMMIT8=<commit8> python3 bot.py --live --once
python3 -m unittest test_bot   # 26 mock tests
python3 bind.py                # verify PREDICTED.json bind nonce
```

Credentials live outside the repo at `~/.predicted/agent-forex-week3.json`;
state at `~/.predicted/forex-week3-state.json`. The sandbox entrypoint
`main.py` only copies `PREDICTED.json` to `/output/PREDICTED.json`.
