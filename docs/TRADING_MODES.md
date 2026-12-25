# Two trading modes: the test

**Status:** three modes passed their test on history and give PAPER signals (see "PAPER trades" below). A fourth, a new
way of shorting, is tested by the server's weekly run and joins by itself if it passes. The engine of
DECISION_ENGINE.md, version 1.0, runs next to them unchanged. The test's results are under Riset › Performa › Uji
mode, the PAPER trades on the Sinyal page.

Why: the first full test of the engine on the server (241 Spot and 350 futures pairs, delisted ones included) showed
no edge: −0.08R per trade on Spot and 0.00R on futures. The owner wants two kinds of signals, short and long term, each
saying how much it usually makes and until when. Before such signals exist, both ways of trading have to show that they
work.

**BTC and ETH futures, long and short (step 5g)** are the app's main signal once their test passes: long, short or wait,
whatever the market filter says ("BTC and ETH, long and short" below).

**Morning orders (step 5f)** come first for Spot once they pass their test: buy orders that are placed at the level every
morning, with the hourly signals for the other coins ("Orders in the morning" below).

**Hourly versions (step 4g)** look at the same levels and stops every hour instead of at the daily close. They are the main
short-term modes for futures, and for Spot until the morning orders pass. The daily versions stay as spares.

**Version 4** takes the 4H breakout out of the short-term buys; they follow daily candles only. Version 3 had
limited them to the largest coins and added a comparison with random entries for every short-term mode. The long-term mode
and the short mode keep their rules.

## The rules

| | Days (jangka pendek) | Weeks (jangka panjang) |
| --- | --- | --- |
| Market | Spot long; futures long and short | Spot long |
| Coins | longs: the 15 most traded of the month; shorts: the 50 most traded | the 50 most traded of the month |
| Enter | in the first hour that closes with: longs, the price above the high of the last 20 days; shorts, a coin down more than 25% in 30 days and up more than 5% in 7 | the daily close is above the closes of 10, 20, 40 and 80 days ago |
| Only when | BTC's daily close is above its 200-day average, for longs and shorts | the same |
| Sell | stop 2 ATR, targets at 2R and 4R, trailing stop, a week at most | at most two of the four horizons are still up, BTC falls below its average, or a stop 3 daily ATR below the entry |
| Tested on | three years, hourly candles | from January 2019, daily candles |

The mode for BTC and ETH futures has rules of its own, in its own section below.

Every mode trades the same account: 1% risk per trade (1.5% for BTC and ETH futures), at most 10 positions, at most 20% of the money in one coin, never
more than the account's own money, valued every day. The owner's risk settings are not used, so results can be compared
over time. Which coins are the most traded is decided at the start of each month from the 30 days before; a coin that was
delisted while held is valued at its last price.

Next to each mode: the same without the BTC filter, with 10, 20 or all coins and with the 4H breakout added (short-term
longs), entering a day late
(weeks), doubled costs, without its five best trades, holding BTC, and holding the same coins.

## What a mode has to show

Written down on 23 December 2026, before the test ran on the server.

| Condition | Meaning |
| --- | --- |
| `enough` | at least 60 trades in at least 12 different months |
| `double_cost` | still a profit with twice the fees, slippage and spread |
| `better_than_btc` | a profit, and more yearly return per unit of deepest fall than holding BTC |
| `both_halves` | a profit in the first and in the second half of the period |
| `better_than_random` | short-term modes and BTC and ETH futures, new in version 3: a better result than 95% of 200 accounts that made the same number of trades in the same coins with the same exits, but got in at random moments at which the mode could have traded. Since step 4i also met by 97.5% over the last three years and July 2020 to November 2023 together |
| `older_years` | short-term modes, new in step 4i: a profit from July 2020 to November 2023 at double costs, with at least 30 trades |
| `potential_right` | the share of winners it announced is within 10 points of what happened, and 35 to 65% of the winners fell in the range that should hold half |

- **failed** (tidak lolos): one or more conditions missed. No signals.
- **paper** (lolos, belum terbukti): all met. It may go on to PAPER signals in a next step.
- **proven** (lolos, buktinya kuat): all met, and the lower bound of the average monthly result is above zero at a
  level that allows for the fourteen candidates tested so far: Spot buys in five versions, futures buys in four, shorts
  in three, the weeks mode and the mode for BTC and ETH in one each.

Neither is permission to use real money; that comes after paper trading that resembles the test.

**How strict is this?** On 120 simulated markets of 20 coins where nothing can be earned, 9% passed the five conditions
by luck and 1% was called proven. With a real edge of about 12% a year, 78% passed. So with four modes there is a chance
of roughly one in three that at least one passes by luck, which is what paper trading is for.

## Potential

"How much and until when" comes from finished trades of the same mode: the share that won, the middle half of the winners
and of the losers (as multiples of the stop distance, so they fit any coin), and how long they lasted. To check it, the
test goes back month by month, says what was likely from the trades finished by then, and compares that with what
happened. The weeks mode has no closing date: it ends when the trend does, so its duration is what winners usually took.

## What went wrong with the short-term buys, and the correction

Version 2 on the server (23 December 2026, three years, delisted coins included):

| Mode | Result | Deepest fall | Verdict |
| --- | --- | --- | --- |
| Spot days | −21% | 44% | failed |
| Futures days, long | −25% | 46% | failed |
| Futures days, short | +221% | 27% | passed, not proven |
| Spot weeks | +517% since 2019 | 38% | passed, not proven |

The cause was looked for in daily prices, volumes and market values of about 750 coins from Coin Metrics (2020 to 23 May
2026, coins that stopped trading included; not part of this repository), with a simplified daily version of the rule: buy
a close above the 20-day high, sell on a 3 ATR trailing stop or after seven days. In order:

1. **A better market filter did not help.** Thirty combinations of market filter, strength against BTC and holding time
   were compared on 2020–2023. The best one (buy only while the average altcoin rises) was then tried once on 2024–2026
   and lost 28%; 28 of the 30 lost there.
2. **Other signals did not help either.** Sixteen kinds of buys (sharp drops, panics, volume surges, quiet breakouts,
   strongest and weakest coins) were compared. None made money in all three periods on the coins ranked 11 to 50.
3. **The size of the coin did.** The same breakout, with the BTC filter, by how many of the month's most traded coins may
   be bought:

| Coins | 2020–21 | 2022–23 | 2024–May 2026 |
| --- | --- | --- | --- |
| 5 | +63% | +18% | +28% |
| 10 | +90% | +36% | +52% |
| **15** | +119% | +42% | +48% |
| 20 | +248% | +58% | +47% |
| 30 | +237% | +41% | +26% |
| 50 | – | +11% | −32% |

The 2020–21 figure for 50 coins is left out: errors in the source's market values of small coins distort it.

Up to 20 coins every variant tried (three filters, three holding times, four sizes) made money in all three periods. On
15 coins the signal beat 85% of random entries in 2022–23 and 99% in 2024–26. This agrees with published work: weekly
momentum exists in large, liquid coins, and small, illiquid ones reverse (Fičura 2023, FFA Working Papers 5:003).

15 was taken because it lies in the middle of the sizes that worked, not because it was the best.

### Version 3 on the server, and the 4H breakout

| Mode, 23 December 2026 | Result | Deepest fall | Verdict |
| --- | --- | --- | --- |
| Spot days | +5% | 37% | failed: double cost, BTC, first half −17% |
| Futures days, long | +41% | 30% | passed, not proven; with 20 coins −5% |
| Futures days, short | +221% | 27% | failed: better than 84% of random shorts, which made +133% themselves |
| Spot weeks | +517% since 2019 | 38% | passed, not proven |

The research above had used daily candles only, but the mode also traded the 4H breakout. Apart, on ten large coins with
real hourly candles (September 2022 to December 2026, only while among the 15 most traded, Spot costs):

| Signal | Trades | Average | Median stop | Result | Deepest fall | Halves |
| --- | --- | --- | --- | --- | --- | --- |
| 4H and 1D (version 3) | 491 | +1.1% | 4.2% | +75% | 24% | 0 / +78% |
| 4H only | 480 | +0.9% | 3.9% | +57% | 25% | −3 / +64% |
| **1D only** | 238 | +2.6% | 9.4% | +95% | 20% | +29 / +54% |

The 4H stop is so close that ordinary noise hits it, and with 1% risk a close stop means a large position, so every trade
pays more in costs. On the wide daily data 24 settings of the daily breakout (10, 20 or 40-day high; 7 or 14 days; 10, 15,
20 or 30 coins) were compared from 2019: on 10 to 20 coins 17 of 18 made money in all three periods, and the 20-day high
held for 7 days did on every size. The rule keeps those existing values.

What this does not prove: everything up to 23 December 2026 was looked at while choosing, so good results there are
expected. Only days from 24 December 2026 are new to the rule. The page shows them on their own line as they come.

### Version 4 on the server

| Mode, 23 December 2026 | Result | Deepest fall | Double cost | Halves | Verdict |
| --- | --- | --- | --- | --- | --- |
| Spot days | +48% (+14% a year) | 26% | +37% | +15 / +28% | passed, not proven |
| Futures days, long | +55% (+16% a year) | 25% | +48% | +12 / +39% | passed, not proven |
| Futures days, short | +221% | 27% | +145% | +167 / +26% | failed: better than 84% of random shorts |
| Spot weeks | +517% since 2019 | 38% | +444% | +364 / +33% | passed, not proven |

With 10, 15 and 20 coins the Spot buys made +56, +48 and +66%, the futures buys +36, +55 and +49%; with all 50 coins +5
and +8%. Both follow the same daily breakout, so they are one piece of evidence, not two.

### Looking every hour instead of once a day

A breakout at ten in the morning was reported the next morning at seven. On the ten large coins with real hourly candles
(September 2022 to December 2026, while among the 15 most traded, Spot costs), with the same level, stop and exits:

| Looked at | Trades | Result | Deepest fall | Double cost | Halves |
| --- | --- | --- | --- | --- | --- |
| at the daily close | 238 | +95% | 20% | +79% | +29 / +54% |
| every 12 hours | 256 | +99% | 20% | +80% | +32 / +54% |
| every 4 hours | 274 | +109% | 18% | +89% | +38 / +53% |
| **every hour** | 286 | +125% | 16% | +103% | +43 / +60% |

The hourly look costs false alarms: of the breakouts during a day 38% were below the level again at its close. The others
were already 2.4% higher by then on average, which is worth more. It was better for the 15, 20, 30, 40 and 55-day high (as
good for the 10-day one), for the 5, 10, 15 and 50 most traded coins, and in no year worse. It beat all of 60 sets of
random entries.

This is not the 4H breakout that failed: that one used the high of five days and a stop from the 4H range. Here the level
and the stop are those of the daily chart; only the moment differs.

**It has to be acted on.** Entered an hour after the signal the result falls to +88%, the same as the daily version an hour
late (+87%). The advantage is only there for who is quick.

Shorting the bounce every hour went the same way on these coins (25 trades and +6.2% per trade, against 17 and +4.5%),
which is too few to mean much.

If an hourly version fails the test on the server and its daily version passes, PAPER uses the daily one.

### Orders in the morning, for somebody who sleeps

The hourly breakout has one weakness that no rule can mend: a person has to act on it at once, at any hour. On the ten large
coins (September 2022 to 21 December 2026, Spot costs, measured with the application's own code on 24 December 2026):

| How it is bought | Trades | Average | Result | Deepest fall |
| --- | --- | --- | --- | --- |
| Every signal at once, day and night | 286 | +2.6% | +125% | 16% |
| Signals between 23:00 and 07:00 WIB missed, the others an hour late | 178 | +2.3% | +60% | 13% |
| **Orders in the morning, hourly signals for the other coins** | 315 | +2.3% | +121% | 20% |
| The same, with those hourly signals missed at night and an hour late by day | 302 | +2.1% | +98% | 20% |
| Orders in the morning only | 296 | +2.2% | +95% | 21% |

So `spot_orders` does both. The breakout, the stop of 2 ATR and the exits are those of the hourly rule; only the way in
differs:

1. **At 00:00 UTC (07:00 WIB)** a buy order goes in at the 20-day high of every coin that has it at most 1.5 daily ATR
   ahead, when BTC is healthy, BTC's last 4H close is above its EMA50 and the level lies above the coin's daily EMA50. Only
   the 15 most traded coins of the month, as before. It waits for one day.
2. **When the price trades above the level** the order is filled there, plus 0.1% on top of the usual costs, and never above
   the limit (a quarter ATR or 1% above the level, whichever is less). After a jump past the limit it waits for the price to
   come back.
3. **A coin without an order** that morning is bought on its hourly signal, as before. With an order it is not: one way in per
   coin and day.
4. **An order keeps its place and its money** in the account until it is hit or the day is over, because Binance holds the
   USDT too. In the run above that refused one trade of 315; with many more coins near their highs it will refuse more.

It gives up a little for the comfort: orders are also hit by breakouts that fail within the hour, which the hourly rule never
sees. Other choices, all tried on the same ten coins: a reach of 0.5, 1, 2 and 3 ATR made +126, +120, +116 and +115%; paying
0.3 or 0.5% on top when hit +111 and +104%; the 5, 10 and 50 most traded coins +73, +107 and +138%. The reach of 1.5 ATR was
picked on orders alone, where nearer limits missed breakouts (+71, +83, +102 and +103% at 0.5, 1, 1.5 and 2 ATR, before orders
took up room in the account) and further ones only meant more orders to place. With the hourly signals next to it the reach
hardly matters.

These coins all survived, and everything before 24 December 2026 was looked at. The server's test, with every coin and the
older years, decides: `spot_orders` is a candidate like any other and must meet all conditions. Next to it stand the orders
alone and 10 and 20 coins. Until it passes, Spot goes on with the hourly signals and nothing changes.

**On the server, 24 December 2026:** passed, not proven. December 2023 to December 2026, 66 coins, seven of them dead: +74%, 20% a
year, fall 20%, 293 trades, against +45%, 13% and 23% for the hourly signals alone. July 2020 to November 2023: +228%, fall 16%.
After a tax of 1% on every sale 9% a year is left, with a fall of 27%. It is the Spot mode of PAPER from then on.

### Trading more often: tried on 24 December 2026 and left out

The owner asked for more trades that still earn, also while BTC is weak. Nothing below is in the application: it earns too little or
is not shown well enough. Spot costs are included. "Ten coins" are hourly candles of ten large survivors from September 2022 to 21
December 2026, "wide" are daily closes of 796 coins, dead ones included, up to May 2026.

| Idea | What came out |
| --- | --- |
| A lower breakout level | High of 3 or 5 days: 16 and 14 trades per healthy month instead of 9, and on the ten coins still +122 and +188%. Wide, 2024 to 2026, the 15 most traded: −14 and −1%, against +56% for the 20-day high |
| Large coins just after a fall of 1.25 daily ATR in four hours, healthy market, sold within 48 hours | Ten coins: 168 trades, +25% with a fall of 8%, 5% a year, 2025 at zero. Wide it is not better than chance. It was in `main` for a short time as `spot_fall` (pull request 32) |
| The same while BTC is below its 200- and 50-day averages | Ten coins: 66 trades on 33 days, +12% in four years, 2026 at zero |
| The 20-day breakout while BTC is below its 200-day average but above its 50-day one | Wide, the 15 most traded: +40, +32 and +9% in 2018 to 2020, 2021 to 2023 and 2024 to 2026. Ten coins: 88 trades, +19%, of which +1% in the second half. Random buys on those days earned about as much |
| The 20-day breakout while BTC is below both | Ten coins: 1 of 15 trades won |
| Buying a coin that rose 10 to 20%, 20 to 50% or more than 50% that day, in a weak market | Wide, the 200 most traded since 2022: −3.6, −2.9 and −10.8% on average a week later, with 34, 32 and 24% winners |
| Shorting those coins | About nothing on average, with losses of up to three times the position |

### The hourly futures modes on the server, and a second test on older years

| 23 December 2026, 18:08 | Result | Deepest fall | Double cost | Halves | Against random entries | Verdict |
| --- | --- | --- | --- | --- | --- | --- |
| Futures long, every hour | +50% | 24% | +41% | +15 / +30% | better than 100% | passed, not proven |
| Futures long, daily | +55% | 25% | +48% | +12 / +39% | better than at least 95% | passed, not proven |
| Futures short, every hour | +59% | 7% | +56% | +50 / +7% | better than 92%, middle +37% | failed |
| Futures short, daily | +25% | 6% | +23% | +21 / +3% | better than 68%, middle +21% | failed |

**The hourly look did not help the longs here.** On ten large survivors it had; with every coin of the month it made no
more than the daily one with 15 coins, and less with 10 (+32 against +36%), 20 (+21 against +49%) and all coins (−39
against +8%). Smaller coins give more false alarms during the day. The daily version also has a practical side: one fixed
moment a day, instead of any hour of the night.

**The short is a near miss.** Every hour is clearly better than once a day, but 92% is not 95%, and 95% stays the limit:
random shorts in the same coins earned +37% by themselves.

Three years cannot settle either question, so the short-term modes are tested a second time, on **July 2020 to November
2023**, with the same rules, costs and coins of the month. Written down before the result was known:

1. A new condition, `older_years`, for every short-term mode: a profit there at double costs, with at least 30 trades. A
   mode that lost there gives no signals, also when it passed before.
2. `better_than_random` is met with 95% in the last three years, as before, or with **97.5% over both periods together**.
   The limit is higher because it is a second chance.
3. Which version of a mode comes first, hourly or daily, is decided by its result over both periods together. The order in
   `PAPER_GROUPS` is then changed by hand, once, so that it does not flip from week to week.

These years are not entirely new. The rules were chosen on daily prices of about 750 coins that include them (see above),
so a pass is weaker evidence than it looks. New are Binance's own futures and their coins, funding, stops within the day,
and everything about the hourly versions. Truly unseen are only the days after 24 December 2026, which PAPER collects.

### Shorts: breakdowns have no edge

Short versions of the breakdown and of trend following were tested on the wide daily data from 2019 to May 2026: the breakdown rule on 50 coins, only older or
only young coins, only in a weak BTC or altcoin market, only coins weaker than BTC, and nine trend lengths at once. All
lost over the whole period (−2% to −58%); 2022 was the only year in which every one made money. The server's three years
were good because the average coin lost 90%. That data has few of the coins that were listed in 2024 to 2026, so the
server's result for those years is not contradicted, but it depends on such a market.

In December 2026 the daily breakdown got one more test, with a wide stop, 20 days of time and only while BTC is weak
(`futures_weak_short`). It is measured apart from the modes on this page and runs nowhere: [REGIMES.md](REGIMES.md).

### Shorts: selling the bounce

The question was then turned around. Coins that have fallen a lot often rebound (found in "Time Series and Cross Sectional
Momentum in the Cryptocurrency Market", acfr.aut.ac.nz), so the breakdown is the moment to be careful, and the rebound the
moment to sell. Seven kinds of short signals were
compared by coin size and by the state of BTC, 63 combinations, on the same wide daily data. One stood out: **a coin that
fell more than 25% in 30 days and is up more than 5% in 7 days, while BTC is above its 200-day average**, on the 50 most
traded coins. With the exits of the other short-term modes (stop 2 ATR, seven days at most):

| | 2019–21 | 2022–23 | 2024–May 2026 |
| --- | --- | --- | --- |
| Selling the bounce | +55% (deepest fall 17%) | +3% (5%) | +68% (8%) |
| Shorting breakdowns, same coins | −19% (50%) | +17% (37%) | −17% (32%) |
| Shorting the same coins at random moments, middle result | −37% | −5% | +10% |

The last two rows, and the checks below, used a 3 ATR trailing stop; with that, selling the bounce made +35 / +2 / +50%.
What was done to break it:

- 20 combinations of the two thresholds (15 to 35% down, 3 to 12% up): 16 made money in all three periods; the other four,
  all with 20% down, lost 2 to 7% in 2022–23.
- 20 combinations of stop (2 to 4 ATR, fixed or trailing) and time (3 to 14 days): all 20 made money in all three.
- 10 to 50 coins: all made money in all three, but 20 coins only just (0%) in 2022–23. With 80 coins 2022–23 was −2%.
- Entering a day later: +41 / +3 / +34%. Only coins with a real price series: +33 / +3 / +12%.
- Against random shorts in coins that had fallen just as much: better than 100 / 97 / 100% of them.
- Ten large coins with Binance's own candles, all survivors, which works against a short: +1.2, −2.2 (one trade) and +5.0%
  per trade.

It does **not** work while BTC is weak (−6 / −25 / −15%). Everything falls together then and bounces are violent. So this is
not a way to earn from a falling market: like the buying modes it waits for a healthy one, and sells the coins that are left
behind.

What this does not prove: one of 63 combinations was picked, trades come in clusters (in 47
different months since 2019, whose averages are +4.4% with t = 2.6), and 2022–23 had only 30 trades. On the ten coins the server's rules made
+4.5% with 16 trades, too few to judge. The server's test, with every futures coin and real funding, decides; the days since
24 December 2026 are shown apart.

**On the server the daily version did not pass** (23 December 2026; 350 futures coins, 39 delisted, December 2023 to
December 2026): 144 trades, +25%, deepest fall 6%, five of the six conditions met, but better than only 68% of random
shorts in the same coins, whose middle result was +21%. Holding all coins equally lost 90% in that time, so nearly any
short in them earned, and the signal added little to that. The wide data gives a different picture for almost the same
months (random shorts in the same coins +17% in the middle, the signal +70% and better than 97% of them), and a random
short over all of 2019 to 2026 earned nothing there. A gain that comes from the coins falling anyway turns into a loss
when they rise, so the condition stays as it is. The hourly version is judged by the same test without changing the rule.
Should it fail too, the thresholds are not tried again on these three years, because one would pass by luck sooner or
later; the next test is on futures candles from before December 2023 (see the hourly modes on the server, above).

### A published model as a check

Zarattini, Pagani and Barbon (2025, Swiss Finance Institute 25-80) combine breakouts of 5 to 360 days on the 20 most
traded coins, sized by volatility. Rebuilt on the wide data it made about 0.9 in return per unit of volatility (Sharpe) from
2019, on 5 as well as 50 coins, and nothing in the 14 months after its data ends (0% on 20 coins, against −13% for BTC). At equal sizing
the weeks mode comes close to it (0.76 against 0.90 on 50 coins), so it was not replaced.

## BTC and ETH, long and short

Written down on 24 December 2026, before the test on the server's futures candles. Code: `decision/trend.py`.

| | |
| --- | --- |
| Coins | BTCUSDT and ETHUSDT futures, 1x |
| Looked at | once a day, on the daily close (00:00 UTC, 07:00 WIB) |
| Long | the close is above its 20, 50 and 100-day averages |
| Short | the close is below all three |
| Out | two of the three have changed sides, or a stop 3 daily ATR from the entry. No target, no time limit |
| A side changes | only when the close is 2% past the average, so that a price that hangs around one does not make a trade every day |
| After a stop | the same side waits until the three have disagreed once |
| At its start only | a trend on which the averages have agreed for more than five closes is not joined |
| Size | 1.5% of the account at risk, at most 20% of it per coin, no borrowed money |
| Market filter | none: a falling market is a side too |
| Tested on | Binance Futures' own daily candles and funding, from March 2020 |

**Why this one.** The owner wants to trade futures actively, long and short. What professional trend followers publish has
the same few traits: few trades, small risk, both sides, exits by the trend and not by a target. The three averages are round
numbers from that literature, not the best of a search.

**What was measured before the server's test**, with the application's own code on daily **Spot** candles as a stand-in,
futures fees, 0.05% slippage, spread, and a constant funding of 0.02% a day paid by longs (March 2020 to 21 December 2026):

| | Result | A year | Deepest fall |
| --- | --- | --- | --- |
| The rule, 97 trades, 48% won, +11.7% on average | +269% | +21% | 15% |
| Costs doubled | +260% | +21% | 15% |
| After a tax of 0.21% on every sale | +261% | +21% | 15% |
| After a tax of 1% on every sale | +230% | +19% | 15% |
| Without its five best trades | +63% | +7% | 16% |
| Long only / short only | +184% / +29% | +17% / +4% | 15% / 10% |
| Averages of 10, 30 and 60 / 30, 60 and 120 days | +199% / +256% | +17% / +20% | 16% / 15% |
| Out as soon as one average turns | +170% | +16% | 11% |
| A day late | +238% | +20% | 15% |
| Accounts that follow the same sides at the wrong time, middle of 200 | +24% | | |
| Holding BTC | +429% | +28% | 77% |

Per year: +46 (2020), +51 (2021), 0 (2022), +19 (2023), +9 (2024), +8 (2025), +20 (2026).

**On the server, 24 December 2026,** with Binance Futures' own candles and funding: **not passed**.

| | Result | A year | Deepest fall |
| --- | --- | --- | --- |
| The rule, 98 trades, about 47% won | +207% | +18% | 16% |
| Costs doubled | +200% | +17% | 16% |
| After a tax of 1% on every sale | +174% | +16% | 17% |
| Without its five best trades | +42% | +5% | 19% |
| Long only / short only | +147% / +24% | +14% / +3% | 19% / 11% |
| Better than 100% of 200 accounts at the wrong time, middle | +22% | | |

Per year: +43, +38, −1, +17, +5, +8, +18 (2020 to 2026), so about 10% a year over the last three. Five of six conditions were met.
`potential_right` was not: the share of winners was right (46% announced, 47% real), but too few or too many of them fell in the
range that should hold half. There are only about 30 winners to judge that by; shuffling the trades of the rehearsal above
makes this condition fail one time in ten by luck alone.

**It runs on PAPER all the same** (step 5i, `UNPROVEN` in `decision/modes.py`), at the owner's request after seeing this result. The
conditions were not changed: it has not passed, the pages and messages say so, and "Uji histori" stays open among the conditions for
real money. It runs only as long as `potential_right` is the one condition it misses, and the figures that were not right are not
told: a signal gives entry, stop, size and the share of winners, not what such trades usually earned. PAPER uses no money, and
trades that nobody has seen yet are what can settle it. When a weekly run passes, all of this ends by itself.

**What speaks against it.**

- Holding BTC earned more. This rule earned with a fifth of the fall, and it depends on a few large moves: without the five best
  trades little is left.
- Half of the result is from 2020 and 2021. Over the last three years it was about 10% a year after a tax of 1%.
- Many variants were tried on the same prices before this one was written down, and BTC and ETH are the two coins that did well.
  The neighbours above say that the exact numbers do not matter much; they do not remove that advantage.
- About 14 trades a year for both coins together. It is swing trading, not day trading, and the 30 finished trades asked for
  before real money take about two years.

**Why only at the start of a trend.** Getting in on every day on which the averages agreed, instead of on the first: shorts
after 11 to 20 days earned nothing on average (−0.01 of the risk), after 21 to 40 days −0.15 and later −0.23; longs still
earned. The test starts nearly every trade on the first day, so a late start is something it says nothing about. On 21 December
2026 BTC had been a short for 44 days, so PAPER starts with waiting.

**Tried and left out**, on BTC and ETH or on the wide daily data: breakouts, pullbacks and range trades on hourly candles,
liquidity and order-block rules ("smart money"), and higher shares of winners by taking profit early. They lost or earned nothing
after costs; a version that won 79% of its trades still ended at −5%. The same trend rule on the other large coins: long about +12%
a year, short −5%, so no shorts on other coins.

**Tax.** Every mode's report now also gives its result after Indonesia's tax on crypto sales since August 2025: 0.21% at
licensed exchanges in Indonesia, 1% abroad (`after_tax`). It is taken from the position's value on every trade, winners and losers.
Whether and how it applies to futures is for a tax adviser to say.

**On the pages.** Ringkasan and Sinyal show one card per coin, marked "Belum lolos uji" as long as that is so: LONG, SHORT or TUNGGU, the three averages, the daily close that
changes something, and for a running trade its stop, size and what a stop costs. The cards appear only while the mode may run or still has a trade.

### Expect long silences

The modes that only buy wait while BTC is below its 200-day average. That kept both buying modes out of the market in 2022, and it is so again since the close of 12 November 2026: on 21
December BTC was 34% below it. The page says so above the results.

## Why these rules

They were chosen on ten large Spot coins that still exist, which flatters every result; the server's test is the one that
counts.

- All nine variants of the weeks mode tried there (stops of 2 to 4 ATR, other entry and exit thresholds, a trailing stop,
  5 positions, no filter, double costs) made between +86% and +180% from 2022 to 2026, against −6% for BTC. The chosen
  variant (+140%) is not the best one: it needs half as many trades, which matters when a person places them.
- The BTC filter improved the short-term longs (+0.20R instead of +0.14R per trade). Shorting only in a weak market did
  worse than shorting always, so the short mode has no filter; the other version is shown next to it.
- Harvesting funding (long Spot, short futures) was left out: published results turned negative in 2025.

## PAPER trades

Since step 4e the modes that passed are followed on live prices. Nothing is bought or sold and no order is sent.

- **BTC and ETH futures** are a group of their own. They wait for the daily candles of both coins, need no healthy market, pay the
  real funding when they close, and send one message at the start, per trade and at its end.
- **Which version.** `PAPER_GROUPS` in `decision/paper_service.py` lists each short-term mode with its spares: for Spot the
  morning orders, then the hourly signals, then the daily ones. The first that passed opens trades. When a better one passes
  later it takes over, with an account and a count of its own; the others finish the trades they have.
- **The morning list.** Made with the first 15m candle after 00:00 UTC for which the daily candles and BTC's 4H candle are
  there, and at most three hours late. Coins that have passed their level by then are left out and come as a signal. One
  message names trigger, limit, stop, targets and size per coin, which orders still stand as they are, and which old ones to
  cancel; it also comes when all have to be cancelled because the market turned weak. No order is ever placed or cancelled by
  Valtrixo.
- **When an order is hit** a message follows within a quarter of an hour. It serves both cases: with an order, to check it and
  to place stop and targets; without one, as a reminder that says up to which price and time it can still be bought.
- **When.** The hourly modes at every full hour, the others when the daily candles close at 00:00 UTC (07:00 WIB). A
  worker that comes late still decides within half an hour (hourly), three hours (daily) or one hour (weeks); after that
  the next close decides.
- **Which coins.** The most traded of the month by the 30 days before it, as in the test, but among the pairs whose
  candles the worker stores (the live universe). A coin that traded a lot last month and has left the universe is missed.
- **The account.** Every mode has its own PAPER account with the limits of the test: 1% risk, 10 positions, 20% per coin,
  no borrowed money. Signals it had no room for are followed too, for the averages, but not sent.
- **Following.** A trade is worked out again from its candles at every step (`decision/paper.py`), with the functions the
  test uses. A stop is noticed within a quarter of an hour; a broken trend at the next daily close. Fees come from the
  risk settings, futures funding from Binance when the trade closes.
- **Messages.** One per new trade (entry, stop, targets, how much such trades usually made or lost, how long that took,
  when it is closed at the latest), one per target, one at the end. One when BTC crosses its 200-day average. A futures
  signal for a coin that got a Spot signal the same day is a short note to pick one of the two.
- **Your own position.** A trade recorded as following a signal gets advice of its own from its own entry, and the PAPER
  messages after the first one are left out for it (DECISION_ENGINE.md, "Positions that follow a signal"). The PAPER
  result is not touched by what you do.
- **Which figures.** "How much" is the middle half of the winners and losers in the test, scaled to this coin's stop.

A mode that passed once with this version keeps going, also when a later weekly test just misses: stopping halfway would
spoil the comparison. A new `MODES_VERSION` starts a new comparison.

**Checked against the test.** Replaying the live engine over real 15-minute candles of ten coins (5 May to 20 June 2025)
gave the same 12 short-term (daily version) and 15 long-term Spot trades as the test on the same candles; the short-term
account ended at +4.19% in both. The hourly versions were replayed from 5 May to 24 June 2025: the same 13 Spot buys,
13 futures buys and 1 futures short as the test, closed at the same time, with the same result per trade once both paid
the same (made-up) funding. The morning orders were replayed over the same weeks: the same 48 orders at the same coins and
days, of which the same 10 were hit in the same quarter of an hour, and the same 4 hourly signals, with the same result per
trade. The account ended at +6.4% against +6.2%, because live an order's size is fixed when it is placed and the test sizes
it by the price it was filled at. The mode for BTC and ETH futures was replayed from August 2025 to 20 December 2026 on Spot
candles, without funding: the same 22 trades as the test, with the same result per trade, and +4.92% for the finished ones in
both. Unit tests repeat this on made-up prices, with funding.

### When is it enough for real money?

The conditions were written down on 23 December 2026, before there were PAPER results, so that they cannot be bent to
them. They are in `decision/ready.py` and shown per mode on the Ringkasan page. All must hold:

| Condition | Why |
| --- | --- |
| The mode passed its test on history | without that it opens no PAPER trades either |
| 60 daily closes with BTC above its 200-day average since PAPER started; for BTC and ETH futures 60 daily closes, whatever BTC does | on other days it may not trade, so they show nothing |
| 30 finished trades | fewer say nothing; the two below are not judged before that |
| The average trade earned something after costs, and is at least the test's average minus 1.28 standard errors | a mode that works like its test fails this one time in ten by bad luck; one that earns far less fails it mostly |
| The PAPER account never fell deeper than the test's account | the size of the losses has to match as well |

Trades of the same week move together, so 30 of them are worth fewer than 30 independent ones. Everything met means that
the mode works live as it did in the test, and is a reason to start small with 1% risk. **It is no proof that it will
earn.** Changing a number here after results came in makes the table worthless.

### The trial without the BTC filter

Since step 5e the hourly Spot and futures buys have a trial next to them: `spot_hours_weak` and
`futures_hours_long_weak` (`TRIALS` in `decision/modes.py`). They follow the same rule with the same coins, stops and
costs, but only while BTC is **below** its 200-day average, so exactly the trades the filter holds back. The filter
itself stays as it is.

Why: with BTC below its average since 13 November 2026 the modes are silent, and silence teaches nothing about the
filter. On the server's three years the versions without a filter ended about where those with it did, with deeper falls.

What to expect, measured before the trial was built (ten large coins, August 2022 to December 2026, 0.1% fee):

| Bought while BTC was | Trades | Won | Average trade | Account |
| --- | --- | --- | --- | --- |
| above its average (the mode) | 362 | 52% | +2.4% (±1.2) | +133%, fall 22% |
| below it (the trial) | 135 | 41% | −0.05% (±1.7) | +5%, fall 20% |

Per year the held-back trades went −3.3% (2022), +7.8% (2023), −0.4% (2024), +6.7% (2025, three trades) and −1.0% (2026)
on average. So nothing here says that the trial will earn. It shows what the filter keeps out, on days that nobody has
seen yet.

- **Apart from the modes.** An account of its own, no part of a mode's results, of the conditions for real money, or of the
  market messages. A mode ignores what a trial holds; a trial leaves out coins that its mode still holds.
- **When it starts.** It needs no passed test, but it does wait for its own row in the weekly test, whose figures go into
  its first message and stand next to its results.
- **Not to be followed.** Its messages start with 🧪 and "uji tanpa filter", say what is recorded instead of what to do,
  and have a switch of their own (Pengaturan › Telegram). A purchase cannot be recorded as following it.
- **Off:** `TRIAL_MODES_ENABLED=false` and a restart of worker and API.

The weekly test shows both as "Hanya saat BTC lemah" among the comparisons, for the older years too.

## Running it

`valtrixo-evaluate.service` runs it after the engine's own evaluation, every week. By hand:

```bash
systemctl start --no-block valtrixo-evaluate                              # everything
cd /opt/valtrixo/services/engine && .venv/bin/python -m valtrixo.decision.evaluate --only modes --dry-run
```

The first run downloads daily candles back to April 2018, for coins that were delisted since then too, so it takes longer.
They stay in the cache. The first run after step 4i also downloads July 2020 to November 2023 for the second test of the
short-term modes, into `forecast/older`; that can take more than an hour because the request budget is kept low. A rule
that is added later (the trial of step 5e) needs that download once more, but only that rule is measured. The
results are stored under `mode:…@2020`, the folder is removed, and later weeks only read them. If that download fails, the
weekly test goes on without it and tries again the next time. In a rehearsal with the history in place the whole evaluation took about three minutes and
0.57 GB. Results are rows in `setup_records` with `strategy_key` `mode:…` and `engine_version` `4.0-uji`. Rows of earlier versions stay and are no longer shown.

The PAPER trades run in the worker with `DECISION_ENGINE_ENABLED=true` and `MODES_PAPER_ENABLED` (on by default). They need
migration `0011`, which adds `mode_trades` and `mode_state`.

## Rollback

1. **Switch off:** `MODES_PAPER_ENABLED=false`, restart worker and API. No new PAPER trades; those stored stay. Only the
   trial without the filter: `TRIAL_MODES_ENABLED=false`. Only BTC and ETH futures: take `("futures_trend",)` out of
   `PAPER_GROUPS`; its running trades are then no longer followed.
2. **Previous release:** `migrate.sh --rollback <commit>` undoes migration `0011`: `mode_trades` and `mode_state` are
   dropped with the PAPER results in them. Nothing else changes.

The rows of the test may stay: nothing else reads them. `DELETE FROM setup_records WHERE engine_version = '4.0-uji'` removes them; the previous release then shows its
own results again.
