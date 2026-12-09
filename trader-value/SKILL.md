---
name: trader-value
description: >-
  Intrinsic Value estimate for an NSE company, with every input and formula
  printed. Reads the company's yearly figures from Yahoo Finance's free
  fundamentals feed (free cash flow, cash, debt, equity, shares, net income)
  and the current price, then works out a two-stage DCF on free cash flow, a
  reverse DCF (the growth the current price already assumes), the Graham
  number and a grid of DCF values as the discount rate and growth move, and
  shows the price against each estimate as a percent, never as a verdict.
  Banks and other lenders get a clear warning that a DCF on free cash flow
  does not fit them. Names every figure Yahoo is missing and never fills a
  gap with a guess. Research, not a day-trade signal. Use when the user says
  "intrinsic value", "what is TCS worth", "DCF", "run a DCF on", "is it
  overvalued", "is it undervalued", "fair value", "Graham number", "what
  growth is priced in", "what does the price assume", "margin of safety", or
  "value this company".
argument-hint: "SYMBOL [--growth PCT] [--discount PCT] [--terminal PCT]"
---

# trader-value

Every other skill in this pack is about the next few hours. This one asks a
slower question: what might the business be worth, and what does today's
price already assume about it? The honest answer is a range built on
guesses, so the tool prints every guess next to the number it produces, and
the most useful line is usually the reverse DCF: "the price assumes free
cash flow grows X % a year for 5 years". Whether that is likely is for you
to judge; the tool does not.

It says nothing about where the price goes today or this week. It does not
belong in a day-trade decision.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).
Use `python3` on macOS/Linux.

```bash
python "${CLAUDE_SKILL_DIR}/value.py" TCS
python "${CLAUDE_SKILL_DIR}/value.py" TCS INFY "M&M"
python "${CLAUDE_SKILL_DIR}/value.py" TCS --growth 8 --discount 13 --terminal 4
python "${CLAUDE_SKILL_DIR}/value.py" HDFCBANK --json
```

Flags: `--growth PCT` (stage-1 growth, default the historical CAGR),
`--discount PCT` (default 12), `--terminal PCT` (default 4), `--price RUPEES`
(your price instead of Yahoo's), `--refresh` (ask Yahoo again instead of
using the cache), `--cache-dir DIR` (default `trader/cache`), `--offline DIR`
(saved `timeseries-<SYMBOL>.json` and `chart-<SYMBOL>.json`, as the tests
use), `--json`. Exit code 0 when every symbol got at least one estimate, 1
when some did, 2 when none did or the arguments are wrong.

## What it reads and writes

| source | what |
| --- | --- |
| Yahoo fundamentals-timeseries | `SYMBOL.NS`, the yearly ("annual") lines: free cash flow, operating cash flow, capital expenditure, diluted EPS, net income, net income to common shareholders, stockholders' equity, ordinary shares, total debt, cash and short-term investments, revenue; operating income, gross profit and net interest income only to tell a lender apart. One request, free, unofficial |
| Yahoo chart | `SYMBOL.NS?range=1d&interval=1d`, for `meta.regularMarketPrice` (delayed) and the time of the last trade. One request |
| `trader/cache/` | the yearly figures for the day (`value-TCS-timeseries-2026-12-10.json`) and the price for 15 minutes (`value-TCS-chart.json`). Yesterday's files are replaced |

It writes nothing else. Amounts print in rupees crore (1 crore = 10,000,000
rupees), with lakh crore in words from 1 lakh crore up; per-share figures in
rupees to 2 decimals.

## How each method works

**1. Two-stage DCF on free cash flow.** Free cash flow (FCF) is operating cash
flow minus capital expenditure, as Yahoo reports it.

- Base FCF0 = the latest year's FCF. The 3-year average is printed next to
  it for comparison, not used. A negative or missing latest FCF: no DCF, and
  the tool says why instead of guessing.
- Growth g for years 1 to 5: `--growth`, else the FCF CAGR over the years
  Yahoo has (the revenue CAGR when FCF's cannot be worked out), clipped to
  0 to 15 %. The tool prints where g came from and whether it was clipped.
  With neither, there is no DCF until you pass `--growth`.
- `FCF_t = FCF0 x (1 + g)^t`, present value `FCF_t / (1 + r)^t`.
- Terminal value at year 5 = `FCF_5 x (1 + gt) / (r - gt)`, discounted by
  `(1 + r)^5`. gt is `--terminal`, default 4 %. The tool prints what share of
  the total sits in the terminal value (about 70 % for TCS).
- r is `--discount`, default 12 %: an ASSUMED cost of equity for an Indian
  large cap, not a fact. A riskier or smaller company deserves a higher one.
  r at or below gt is refused (the terminal value would be infinite).
- Equity value = present value + cash and short-term investments - total
  debt. Per share = equity value / ordinary shares at the year end.

**2. Reverse DCF.** The same model run backwards: the stage-1 growth at which
the per-share DCF value equals the current price, at the same r and gt,
found by bisection between -50 % and +100 %. Read it as "the price assumes
free cash flow grows X % a year for 5 years", then set that against the
company's history, which the tool prints beside it.

**3. Graham number.** `sqrt(22.5 x EPS x book value per share)`, where
book value per share = stockholders' equity / shares. Only when both are
positive; otherwise it says why not. When Yahoo has no diluted EPS (it had
none for any year when this was written), the tool works EPS out as net
income to common shareholders / shares for that year and says so in the
output. Graham meant it for steady, modestly growing companies; it ignores
growth.

**4. The grid.** The per-share DCF value at discount rates 10, 11, 12, 13 and
14 % against growth g-4, g-2, g, g+2 and g+4 (clipped at 0, each column
once), with how far the corners sit from the base estimate. That spread is
the point: a few points on two guesses move the answer by a third or more.

**5. Price against each estimate.** "Price X is Y % above / below the DCF
estimate", the same for the Graham number, and the reverse-DCF growth. No
verdict words: not buy, not sell, not cheap.

## Limits (read these to the user)

- Intrinsic value is an estimate built on assumptions. Small changes to the
  growth and the discount rate swing it widely: show the grid.
- Yahoo's Indian fundamentals have holes. When checked on 2026-12-08 for
  TCS, HDFCBANK and INFY, Yahoo had four years (FY23 to FY26) and no diluted
  EPS or revenue for any of them. Every missing line is printed by name and
  year under "Gaps".
- Four years of history is very little to base a growth rate on, and most
  of a DCF's value sits in the terminal value.
- **Banks and other lenders.** When Yahoo has net interest income and no
  operating income or gross profit (or net interest income at least as large
  as net income), the tool prints a warning: a lender's free cash flow mixes
  deposits and loans, so a DCF on it does not fit. The DCF and the grid are
  left out; the Graham number is shown, and the reverse DCF only as a rough
  curiosity.
- INFY's figures come from Yahoo in US dollars. Nothing is converted: the
  per-share values print in USD and are not compared with the rupee price.
- When the share count moved 10 % or more over the years (HDFCBANK's merger
  with HDFC Ltd), the tool says growth in the totals is not growth per share.
- Yahoo does not state whether the figures are consolidated or standalone.

## Steps

1. Run it for the company: `python "${CLAUDE_SKILL_DIR}/value.py" TCS`.
2. Read the "Gaps" block and any WARNING first and repeat them in your
   answer.
3. Lead with the reverse DCF: "at a 12 % discount rate the price assumes
   free cash flow grows X % a year for 5 years; Yahoo's last three years
   gave Y %". Then the DCF estimate, the Graham number and the range from the
   grid, with the assumptions behind each.
4. If the user has a view on growth or risk, rerun with `--growth` or
   `--discount` and show both.
5. End with the limits above and the not-advice line. Never turn the
   numbers into buy, sell, cheap or expensive.

## Example (a real run, 2026-12-10 01:19 IST, after the close)

`value.py TCS` printed (the yearly table and the year-by-year DCF rows cut):

```
TCS. Intrinsic value estimate from FY26's figures. Source: Yahoo Finance (TCS.NS), fetched 2026-12-10 01:19 IST.
Price ₹2,693.00 (Yahoo, last trade 2026-12-09 15:38 IST, delayed).

Gaps (nothing is estimated to fill them):
  - no diluted EPS from Yahoo for any year (FY23 to FY26).
  - no revenue from Yahoo for any year (FY23 to FY26).

1. Two-stage DCF on free cash flow
  Base FCF0 = FY26's free cash flow, ₹47,948 cr. The 3-year average (FY24 to FY26) is ₹44,861 cr, shown for comparison, not used.
  Growth g = 7.3% a year in years 1 to 5: free cash flow CAGR FY23 to FY26 (3 years), from Yahoo's figures.
  Terminal value at year 5 = FCF_5 x (1 + gt) / (r - gt) = ₹68,044 cr x 1.04 / 0.08 = ₹884,573 cr (₹8.85 lakh crore);
    its present value / (1 + r)^5 = ₹501,930 cr (₹5.02 lakh crore), 70% of the total present value.
  Present value of the cash flows   ₹712,848 cr (₹7.13 lakh crore)
  + cash and short-term investments ₹41,373 cr  (FY26, Yahoo's cash, cash equivalents and short-term investments)
  - total debt                      ₹11,283 cr  (FY26)
  = equity value                    ₹742,938 cr (₹7.43 lakh crore)
  / shares                          3,618,087,518  (ordinary shares at the year end, Yahoo's OrdinarySharesNumber)
  = DCF value per share             ₹2,053.40

2. Reverse DCF: what growth the price assumes
  At a 12.0% discount rate and 4.0% terminal growth, the price of ₹2,693.00 assumes free cash flow grows 14.3% a year for 5 years, from FY26's ₹47,948 cr.
  For comparison, Yahoo's history gives 7.3% (free cash flow CAGR FY23 to FY26).

3. Graham number = sqrt(22.5 x EPS x book value per share)
  sqrt(22.5 x 136.01 x 296.40) = ₹952.40 per share.

4. DCF value per share as the two assumptions move ...
  From ₹1,420.33 to ₹3,199.51 per share: the low end is 31% under the base estimate, the high end 56% over it.

5. Price against each estimate (a percent, not a verdict)
  Price ₹2,693.00 is 31.1% above the DCF estimate (₹2,053.40).
  Price ₹2,693.00 is 182.8% above the Graham number (₹952.40).
  The price assumes free cash flow grows 14.3% a year for 5 years (reverse DCF).
```

The honest summary: "At a 12 % discount rate and 4 % terminal growth, TCS's
price of ₹2,693 assumes free cash flow grows about 14 % a year for five
years; Yahoo's last three years gave about 7 %. On 7.3 % growth the DCF
comes to about ₹2,053 a share, but moving the discount rate and growth a
few points gives anything from ₹1,420 to ₹3,200. These are estimates on
assumptions, not a fair price."

The same run for HDFCBANK printed the lender warning, no DCF, a Graham
number of ₹739.32 against a price of ₹866.50 (17.2 % above it), and the
reverse DCF as a rough curiosity: the price "assumes free cash flow shrinks
5.9% a year for 5 years".

## What it never does

- Never says buy, sell, cheap, expensive, undervalued or overvalued.
- Never fills a missing figure with an estimate, and never converts a
  currency.
- Never runs a DCF on a negative free cash flow or with the discount rate at
  or below the terminal growth.
- Never places an order or talks to a broker.

## Safety

Education and tooling, not financial advice. Intrinsic value is an opinion
expressed as a number; it can be wrong by a wide margin for years, and it
says nothing about today's price move. Talk to a SEBI-registered adviser if
you need advice. Most people who day trade lose money.
