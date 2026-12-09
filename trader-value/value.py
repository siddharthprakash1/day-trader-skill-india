#!/usr/bin/env python3
"""Intrinsic-value estimate for trader-value (NSE stocks). Standard library only.

Estimates what a company might be worth from its yearly figures, three ways,
with every input and every formula printed, and says what growth the current
price already assumes. Research, not a day-trade signal.

    python value.py TCS
    python value.py TCS --growth 8 --discount 13 --terminal 4
    python value.py HDFCBANK --json
    python value.py TCS --offline tests/fixtures/trader-value      # saved Yahoo answers
    python value.py TCS --refresh                                  # ignore today's cache

Symbols are NSE symbols (RELIANCE, HDFCBANK, M&M, BAJAJ-AUTO); the tool adds
".NS" for Yahoo and strips it again.

Sources (free, no key, plain GET requests, two per symbol, cached):
  - Yahoo Finance's unofficial fundamentals-timeseries endpoint, yearly
    ("annual...") lines: free cash flow, operating cash flow, capital
    expenditure, diluted EPS, net income (and to common shareholders),
    stockholders' equity, ordinary shares, total debt, cash and short-term
    investments, revenue, operating income, gross profit and net interest
    income (the last three only to tell a lender from other companies):
    https://query2.finance.yahoo.com/ws/fundamentals-timeseries/v1/finance/timeseries/<SYMBOL>.NS
  - Yahoo's chart endpoint for the price (meta.regularMarketPrice, delayed):
    https://query2.finance.yahoo.com/v8/finance/chart/<SYMBOL>.NS?range=1d&interval=1d
  Answers are kept in trader/cache/: the yearly figures for the day
  (value-<SYMBOL>-timeseries-<date>.json), the price for 15 minutes
  (value-<SYMBOL>-chart.json). --refresh asks Yahoo again.

The methods (all amounts in the company's reporting currency):
  1. Two-stage DCF on free cash flow (FCF = operating cash flow - capex, as
     Yahoo reports it). Base FCF0 = the latest year's FCF. Stage 1, years 1
     to 5: FCF_t = FCF0 x (1 + g)^t. Stage 2: terminal value at year 5 =
     FCF_5 x (1 + gt) / (r - gt). Present value = sum FCF_t / (1 + r)^t +
     terminal / (1 + r)^5. Equity = present value + cash and short-term
     investments - total debt. Per share = equity / shares.
     g: --growth, else the free-cash-flow CAGR over the years Yahoo has
     (revenue CAGR when FCF's cannot be worked out), clipped to 0..15 %.
     gt: --terminal, default 4 %. r: --discount, default 12 %, an ASSUMED
     cost of equity for an Indian large cap, not a fact. r <= gt is refused.
     A negative or missing latest FCF: no DCF, said plainly.
  2. Reverse DCF: the g that makes the per-share value equal the price, at
     the same r and gt, found by bisection.
  3. Graham number: sqrt(22.5 x EPS x book value per share), only when both
     are positive. Book value per share = stockholders' equity / shares.
  4. A grid of per-share DCF values: discount 10 to 14 % x growth g-4, g-2,
     g, g+2, g+4 (clipped at 0).
  5. Price against each estimate, in percent. No verdict.

Banks and other lenders (Yahoo has net interest income and no operating
income or gross profit, or net interest income at least as large as net
income) get a warning: free cash flow does not mean the same thing for them,
so the DCF and the grid are not shown; the Graham number and the reverse DCF
are, with that warning.

Nothing is guessed. A year Yahoo skipped is named. When Yahoo has no diluted
EPS, the tool works it out as net income to common shareholders / ordinary
shares for that year and says so; when that is not possible either, there is
no Graham number. When Yahoo's figures are not in rupees (INFY comes in US
dollars) nothing is converted and the price is not compared with them.

Offline: --offline DIR reads timeseries-<SYMBOL>.json and chart-<SYMBOL>.json
from DIR (the tests use it); --price overrides the price.

Exit code 0 when every symbol got at least one estimate, 1 when some did,
2 when none did or the arguments are wrong.

Education and tooling, not financial advice. It never says buy or sell and
never places an order.
"""

import argparse
import datetime as _dt
import gzip
import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

TIMESERIES = "https://%s.finance.yahoo.com/ws/fundamentals-timeseries/v1/finance/timeseries/%s"
CHART = "https://%s.finance.yahoo.com/v8/finance/chart/%s?range=1d&interval=1d"
HOSTS = ("query2", "query1")
UA = "Mozilla/5.0 (compatible; day-trader-skill-india/1.0)"
SOURCE = "Yahoo Finance fundamentals-timeseries and chart (unofficial)"
IST_OFFSET = _dt.timedelta(hours=5, minutes=30)
SYMBOL = re.compile(r"^[A-Z0-9][A-Z0-9&\-]{0,19}$")
RUPEE = "₹"
CRORE = 10000000.0
PRICE_MAX_AGE = 15 * 60          # seconds a cached price is used for
YEARS_BACK = 10                   # how far back to ask Yahoo (it keeps about four years)

STAGE1_YEARS = 5
DEFAULT_DISCOUNT = 12.0
DEFAULT_TERMINAL = 4.0
GROWTH_FLOOR, GROWTH_CAP = 0.0, 15.0
GRID_DISCOUNTS = (10.0, 11.0, 12.0, 13.0, 14.0)
GRID_STEPS = (-4.0, -2.0, 0.0, 2.0, 4.0)
GRAHAM_FACTOR = 22.5
SOLVE_LOW, SOLVE_HIGH = -50.0, 100.0   # the reverse DCF searches growth between these (percent)

# our name -> Yahoo's type name (after "annual")
LINES = (("fcf", "FreeCashFlow"), ("ocf", "OperatingCashFlow"), ("capex", "CapitalExpenditure"),
         ("eps", "DilutedEPS"), ("net_income", "NetIncome"),
         ("net_income_common", "NetIncomeCommonStockholders"), ("equity", "StockholdersEquity"),
         ("shares", "OrdinarySharesNumber"), ("avg_shares", "DilutedAverageShares"),
         ("debt", "TotalDebt"), ("cash_st", "CashCashEquivalentsAndShortTermInvestments"),
         ("cash", "CashAndCashEquivalents"), ("st_inv", "OtherShortTermInvestments"),
         ("revenue", "TotalRevenue"), ("operating_income", "OperatingIncome"),
         ("gross_profit", "GrossProfit"), ("net_interest_income", "NetInterestIncome"))
YAHOO = dict(LINES)
WORDS = {"fcf": "free cash flow", "ocf": "operating cash flow", "capex": "capital expenditure",
         "eps": "diluted EPS", "net_income": "net income",
         "net_income_common": "net income to common shareholders", "equity": "stockholders' equity",
         "shares": "ordinary shares", "avg_shares": "diluted average shares", "debt": "total debt",
         "cash_st": "cash and short-term investments", "cash": "cash and cash equivalents",
         "st_inv": "short-term investments", "revenue": "revenue"}
# the lines the methods use or the table shows; every hole in them is named, by year
SHOWN = ("fcf", "ocf", "capex", "eps", "net_income", "equity", "shares", "debt", "cash_st", "revenue")
SHARES_MOVED = 10.0   # a share count that moved this many percent over the years is called out

CONSOLIDATED_NOTE = ("Yahoo does not state whether these figures are consolidated or standalone: "
                     "check them against the company's annual report.")
DISCOUNT_NOTE = ("an assumed cost of equity for an Indian large cap, not a fact: a riskier or smaller "
                 "company deserves a higher one")
LENDER_WARNING = ("This looks like a bank or lender (Yahoo has net interest income for it and no "
                  "operating income or gross profit, or net interest income at least as large as net "
                  "income). A lender's free cash flow mixes deposits and loans, which are its raw "
                  "material, so a DCF on free cash flow does not fit it. The DCF and the grid are not "
                  "shown. The Graham number is, and the reverse DCF only as a rough curiosity on the "
                  "same free cash flow figure.")
LIMITS = (
    "Intrinsic value is an estimate built on assumptions, not a measurement. Small changes to the growth "
    "and the discount rate swing it widely: see the grid.",
    "Yahoo's yearly figures for Indian companies have holes and only about four years of history, so the "
    "growth rate behind the DCF rests on very little.",
    "Most of a DCF's value usually sits in the terminal value, a number about years nobody can see.",
    "None of this says anything about where the price goes today or this week. It does not belong in a "
    "day-trade decision.",
)
NOT_ADVICE = "Education and tooling, not financial advice."


class ValuationError(Exception):
    """A problem the tool reports and goes on (a symbol it cannot value, a bad flag)."""


# ---------------------------------------------------------------- time, symbols and money

def to_ist(utc):
    """Aware or naive UTC -> naive India Standard Time (a fixed UTC+5:30, no daylight saving)."""
    if utc.tzinfo is not None:
        utc = utc.astimezone(_dt.timezone.utc)
    return utc.replace(tzinfo=None) + IST_OFFSET


def yahoo_symbol(sym):
    """NSE symbol -> Yahoo symbol: RELIANCE -> RELIANCE.NS. .NS / .BO symbols are kept."""
    s = sym.strip().upper()
    return s if s.endswith((".NS", ".BO")) else s + ".NS"


def nse_symbol(sym):
    """What output and files show: TCS.NS -> TCS."""
    s = str(sym or "").strip().upper()
    return s[:-3] if s.endswith(".NS") else s


def fiscal(end):
    """'2026-03-31' -> 'FY26' (the year a March year-end closes in)."""
    return "FY%02d" % (int(end[:4]) % 100)


def crore(v):
    """Rupees -> a crore figure as text: 479480000000 -> '47,948'. None -> '-'."""
    if v is None:
        return "-"
    c = v / CRORE
    return "{:,.0f}".format(c) if abs(c) >= 100 else "{:,.1f}".format(c)


def amount(v, currency="INR"):
    """A table cell: crore for rupees, millions for any other currency."""
    if v is None:
        return "-"
    return crore(v) if currency == "INR" else "{:,.0f}".format(v / 1e6)


def money(v, currency="INR"):
    """A total in a sentence: '₹47,948 cr', with lakh crore in words from 1 lakh crore up."""
    if v is None:
        return "n/a"
    if currency != "INR":
        return "%s%s %s million" % ("-" if v < 0 else "", currency, "{:,.0f}".format(abs(v) / 1e6))
    s = "%s%s cr" % (RUPEE, crore(abs(v)))
    if abs(v) >= 1e12:
        s += " (%s%.2f lakh crore)" % (RUPEE, abs(v) / 1e12)
    return ("-" if v < 0 else "") + s


def per_share(v, currency="INR"):
    """A per-share figure: '₹2,676.70'."""
    if v is None:
        return "n/a"
    s = "{:,.2f}".format(abs(v))
    s = (RUPEE + s) if currency == "INR" else "%s %s" % (currency, s)
    return ("-" if v < 0 else "") + s


def pc(v):
    """A rate in percent for a sentence: 7.25 -> '7.3%'."""
    return "n/a" if v is None else "%.1f%%" % v


def implied(g):
    """A growth rate in words: 14.1 -> 'grows 14.1%', -5.6 -> 'shrinks 5.6%'."""
    if g is None:
        return "n/a"
    return ("grows %s" % pc(g)) if g >= 0.05 else ("shrinks %s" % pc(-g)) if g <= -0.05 else "stays flat (0.0%)"


def count(v):
    return "-" if v is None else "{:,.0f}".format(v)


# ---------------------------------------------------------------- fetching and the cache

def timeseries_url(sym, now, host=HOSTS[0]):
    p2 = int(now.timestamp())
    types = ",".join("annual" + y for _, y in LINES)
    return (TIMESERIES % (host, urllib.parse.quote(yahoo_symbol(sym), safe=""))
            + "?type=%s&period1=%d&period2=%d" % (types, p2 - YEARS_BACK * 366 * 86400, p2))


def chart_url(sym, host=HOSTS[0]):
    return CHART % (host, urllib.parse.quote(yahoo_symbol(sym), safe=""))


def _get(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Encoding": "gzip",
                                               "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = resp.read()
        if resp.headers.get("Content-Encoding") == "gzip":
            data = gzip.decompress(data)
        return data


class Fetcher(object):
    """Plain GETs at least `pause` seconds apart, one retry on the other host after a 429 or a 5xx;
    or files from an --offline folder; with a cache folder in between."""

    def __init__(self, offline=None, cache_dir="trader/cache", refresh=False, pause=0.5, now=None):
        self.offline, self.cache_dir, self.refresh, self.pause = offline, cache_dir, refresh, pause
        self.now = now or _dt.datetime.now(_dt.timezone.utc)
        self._last = None
        self.used = {}           # what -> "offline" / "cache" / "yahoo"

    def _net(self, urls):
        why = "no answer"
        for n, url in enumerate(urls):
            if self._last is not None:
                wait = self.pause - (time.time() - self._last)
                if wait > 0:
                    time.sleep(wait)
            try:
                return _get(url)
            except urllib.error.HTTPError as exc:
                why = "HTTP %s" % exc.code
                if exc.code == 404:
                    raise ValuationError("Yahoo has nothing for this symbol (HTTP 404)")
                if exc.code != 429 and exc.code < 500:
                    break
            except (urllib.error.URLError, OSError) as exc:
                why = "could not reach Yahoo: %s" % getattr(exc, "reason", exc)
            finally:
                self._last = time.time()
        raise ValuationError("Yahoo did not answer (%s, after one retry)" % why)

    def _cached(self, path, max_age):
        if self.refresh or not os.path.isfile(path):
            return None
        if max_age is not None and time.time() - os.path.getmtime(path) > max_age:
            return None
        with open(path, "rb") as fh:
            return fh.read()

    def _keep(self, path, data):
        try:
            os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
            tmp = path + ".tmp"
            with open(tmp, "wb") as fh:
                fh.write(data)
            os.replace(tmp, path)
        except OSError:
            pass

    def _offline(self, name):
        path = os.path.join(self.offline, name)
        if not os.path.isfile(path):
            raise ValuationError("offline: no file %s" % path)
        with open(path, "rb") as fh:
            return fh.read()

    def timeseries(self, sym):
        if self.offline:
            self.used["timeseries"] = "offline"
            return self._offline("timeseries-%s.json" % sym)
        day = to_ist(self.now).date().isoformat()
        path = os.path.join(self.cache_dir, "value-%s-timeseries-%s.json" % (sym, day))
        data = self._cached(path, None)
        if data is not None:
            self.used["timeseries"] = "cache"
            return data
        data = self._net([timeseries_url(sym, self.now, h) for h in HOSTS])
        self.used["timeseries"] = "yahoo"
        self._keep(path, data)
        prefix = "value-%s-timeseries-" % sym
        for old in os.listdir(self.cache_dir) if os.path.isdir(self.cache_dir) else []:
            if old.startswith(prefix) and old != os.path.basename(path):
                try:
                    os.remove(os.path.join(self.cache_dir, old))
                except OSError:
                    pass
        return data

    def chart(self, sym):
        if self.offline:
            self.used["chart"] = "offline"
            return self._offline("chart-%s.json" % sym)
        path = os.path.join(self.cache_dir, "value-%s-chart.json" % sym)
        data = self._cached(path, PRICE_MAX_AGE)
        if data is not None:
            self.used["chart"] = "cache"
            return data
        data = self._net([chart_url(sym, h) for h in HOSTS])
        self.used["chart"] = "yahoo"
        self._keep(path, data)
        return data


def _json(data, what):
    try:
        return json.loads(data.decode("utf-8") if isinstance(data, bytes) else data)
    except ValueError:
        raise ValuationError("Yahoo's %s answer is not JSON" % what)


# ---------------------------------------------------------------- Yahoo's answers

def parse_timeseries(doc):
    """Yahoo's answer -> {"years": {line: {end: value}}, "currencies": [...]}.

    Only twelve-month values count. A missing or null entry is simply absent: nothing is ever
    read as zero."""
    try:
        results = doc["timeseries"]["result"] or []
    except (KeyError, TypeError):
        raise ValuationError("Yahoo's answer has no timeseries in it")
    names = {"annual" + y: k for k, y in LINES}
    out = {k: {} for k, _ in LINES}
    currencies = []
    for r in results:
        t = ((r.get("meta") or {}).get("type") or [""])[0]
        key = names.get(t)
        if key is None:
            continue
        for v in r.get(t) or []:
            if not v or v.get("periodType", "12M") != "12M":
                continue
            raw = (v.get("reportedValue") or {}).get("raw")
            if raw is None or not v.get("asOfDate"):
                continue
            out[key][v["asOfDate"]] = float(raw)
            cur = v.get("currencyCode")
            if cur and cur not in currencies and key not in ("shares", "avg_shares", "eps"):
                currencies.append(cur)
    return {"years": out, "currencies": currencies}


def parse_price(doc):
    """Yahoo's chart answer -> {"price", "currency", "time_ist", "symbol"}."""
    try:
        res = (doc.get("chart") or {}).get("result") or []
        meta = (res[0] or {}).get("meta") or {}
    except (AttributeError, IndexError, TypeError):
        raise ValuationError("Yahoo's chart answer has no price in it")
    price = meta.get("regularMarketPrice")
    if price is None or price <= 0:
        raise ValuationError("Yahoo's chart answer has no price in it")
    t = meta.get("regularMarketTime")
    when = to_ist(_dt.datetime.fromtimestamp(t, _dt.timezone.utc)).strftime("%Y-%m-%d %H:%M IST") if t else None
    return {"price": round(float(price), 2), "currency": meta.get("currency") or "INR", "time_ist": when,
            "symbol": nse_symbol(meta.get("symbol"))}


# ---------------------------------------------------------------- the arithmetic

def cagr(first, last, years):
    """Compound annual growth in percent, or None when it cannot be worked out (a loss or zero at
    either end, or no years between)."""
    if first is None or last is None or first <= 0 or last <= 0 or years <= 0:
        return None
    return 100.0 * ((last / first) ** (1.0 / years) - 1.0)


def dcf(fcf0, growth, discount, terminal, cash, debt, shares, years=STAGE1_YEARS):
    """The two-stage DCF, every step kept. Rates in percent. Raises ValuationError when it cannot be done."""
    if discount <= terminal:
        raise ValuationError("the discount rate (%s) must be above the terminal growth (%s): otherwise the "
                          "terminal value is infinite or negative" % (pc(discount), pc(terminal)))
    if fcf0 is None:
        raise ValuationError("no free cash flow to start from")
    if fcf0 <= 0:
        raise ValuationError("the latest free cash flow is negative or zero, so there is nothing to grow")
    if not shares or shares <= 0:
        raise ValuationError("no share count")
    g, r, gt = growth / 100.0, discount / 100.0, terminal / 100.0
    rows, pv_sum, f = [], 0.0, fcf0
    for t in range(1, years + 1):
        f = fcf0 * (1.0 + g) ** t
        factor = 1.0 / (1.0 + r) ** t
        rows.append({"year": t, "fcf": f, "factor": factor, "pv": f * factor})
        pv_sum += f * factor
    tv = f * (1.0 + gt) / (r - gt)
    pv_tv = tv / (1.0 + r) ** years
    ev = pv_sum + pv_tv
    equity = ev + (cash or 0.0) - (debt or 0.0)
    return {"fcf0": fcf0, "growth": growth, "discount": discount, "terminal": terminal, "years": years,
            "rows": rows, "pv_stage1": pv_sum, "terminal_value": tv, "pv_terminal": pv_tv,
            "present_value": ev, "terminal_share": 100.0 * pv_tv / ev if ev > 0 else None,
            "cash": cash, "debt": debt, "equity": equity, "shares": shares, "per_share": equity / shares}


def per_share_value(fcf0, growth, discount, terminal, cash, debt, shares, years=STAGE1_YEARS):
    return dcf(fcf0, growth, discount, terminal, cash, debt, shares, years)["per_share"]


def reverse_dcf(price, fcf0, discount, terminal, cash, debt, shares, years=STAGE1_YEARS,
                low=SOLVE_LOW, high=SOLVE_HIGH):
    """The stage-1 growth (percent) at which the DCF gives the price, by bisection. The value rises
    with growth, so one root at most. Returns {"growth": x} or {"growth": None, "why": ...}."""
    f = lambda g: per_share_value(fcf0, g, discount, terminal, cash, debt, shares, years) - price
    lo, hi = f(low), f(high)
    if lo > 0:
        return {"growth": None, "why": "below", "bound": low,
                "text": "the price is below the DCF value even at %s a year, so no growth in that range "
                        "explains it" % pc(low)}
    if hi < 0:
        return {"growth": None, "why": "above", "bound": high,
                "text": "the price is above the DCF value even at %s a year for %d years" % (pc(high), years)}
    a, b = low, high
    for _ in range(200):
        m = (a + b) / 2.0
        if f(m) < 0:
            a = m
        else:
            b = m
        if b - a < 1e-9:
            break
    return {"growth": (a + b) / 2.0}


def graham(eps, bvps):
    """sqrt(22.5 x EPS x book value per share), or None when either is missing, zero or negative."""
    if eps is None or bvps is None or eps <= 0 or bvps <= 0:
        return None
    return math.sqrt(GRAHAM_FACTOR * eps * bvps)


def grid_growths(g):
    """g-4, g-2, g, g+2, g+4, clipped at 0, each once."""
    out = []
    for step in GRID_STEPS:
        v = max(0.0, g + step)
        if not any(abs(v - o) < 1e-9 for o in out):
            out.append(v)
    return out


def grid(fcf0, g, terminal, cash, debt, shares, discounts=GRID_DISCOUNTS):
    """{"growths": [...], "discounts": [...], "rows": [[per share or None]]}; None where r <= terminal."""
    growths = grid_growths(g)
    rows = []
    for r in discounts:
        row = []
        for gg in growths:
            try:
                row.append(per_share_value(fcf0, gg, r, terminal, cash, debt, shares))
            except ValuationError:
                row.append(None)
        rows.append(row)
    flat = [v for row in rows for v in row if v is not None]
    return {"growths": growths, "discounts": list(discounts), "rows": rows,
            "low": min(flat) if flat else None, "high": max(flat) if flat else None}


def margin_of_safety(estimate, price):
    """How far the price sits below (+) or above (-) an estimate, as a percent of the estimate."""
    if estimate is None or price is None or estimate <= 0:
        return None
    return 100.0 * (estimate - price) / estimate


# ---------------------------------------------------------------- putting it together

def _latest(series):
    if not series:
        return None, None
    end = max(series)
    return end, series[end]


def analyse(doc, price=None, symbol=None, growth=None, discount=DEFAULT_DISCOUNT, terminal=DEFAULT_TERMINAL,
            price_currency="INR", lender=None):
    """Every number in the report, as a dict. `price` in rupees (None: no comparison)."""
    if discount <= terminal:
        raise ValuationError("--discount (%s) must be above --terminal (%s): otherwise the terminal value is "
                          "infinite or negative" % (pc(discount), pc(terminal)))
    ts = parse_timeseries(doc)
    y = ts["years"]
    ends = sorted(set().union(*[set(v) for v in y.values()]))
    if not ends:
        raise ValuationError("Yahoo has no yearly figures for %s (check the NSE symbol; a new listing or a "
                          "renamed company may have none)" % (symbol or "it"))
    latest = ends[-1]
    currency = ts["currencies"][0] if ts["currencies"] else "INR"
    gaps, notes = [], []

    # holes: every line the tool reads that Yahoo left empty, by year
    for k in SHOWN:
        if k == "cash_st" and y["cash"]:
            continue   # cash and short-term investments are added up from their parts below
        missing = [e for e in ends if y[k].get(e) is None]
        if not missing:
            continue
        if len(missing) == len(ends):
            gaps.append("no %s from Yahoo for any year (%s to %s)" % (WORDS[k], fiscal(ends[0]), fiscal(ends[-1])))
        else:
            gaps += ["no %s from Yahoo for the year ending %s (%s)" % (WORDS[k], e, fiscal(e)) for e in missing]

    # shares
    shares = y["shares"].get(latest)
    shares_from = "ordinary shares at the year end, Yahoo's OrdinarySharesNumber"
    if shares is None and y["avg_shares"].get(latest) is not None:
        shares = y["avg_shares"][latest]
        shares_from = "diluted average shares for the year: Yahoo has no year-end share count"
    if shares is None:
        shares_from = None
    have_sh = sorted(y["shares"])
    if len(have_sh) >= 2 and y["shares"][have_sh[0]] > 0:
        moved = 100.0 * (y["shares"][have_sh[-1]] / y["shares"][have_sh[0]] - 1.0)
        if abs(moved) >= SHARES_MOVED:
            notes.append("the share count moved %+.1f%% from %s to %s (a merger, bonus issue, split, buyback or "
                         "new shares), so growth in the company's totals is not growth per share" % (
                             moved, fiscal(have_sh[0]), fiscal(have_sh[-1])))

    # cash and short-term investments
    cash = y["cash_st"].get(latest)
    cash_from = "Yahoo's cash, cash equivalents and short-term investments"
    if cash is None:
        c, s = y["cash"].get(latest), y["st_inv"].get(latest)
        if c is not None and s is not None:
            cash, cash_from = c + s, "cash and cash equivalents plus short-term investments, added up by the tool"
        elif c is not None:
            cash = c
            cash_from = "cash and cash equivalents only: Yahoo has no short-term investments for %s, so they " \
                        "are left out (not guessed)" % fiscal(latest)
            gaps.append("no short-term investments from Yahoo for the year ending %s (%s)" % (latest, fiscal(latest)))
        else:
            cash_from = None
            if y["cash"]:   # when Yahoo has no cash line at all, the gap loop has said so already
                gaps.append("no cash and cash equivalents from Yahoo for the year ending %s (%s)" % (
                    latest, fiscal(latest)))
    debt = y["debt"].get(latest)

    # a lender?
    nii = y["net_interest_income"].get(latest)
    ni = y["net_income"].get(latest)
    if lender is None:
        lender = bool(nii and nii > 0 and (
            (not y["operating_income"] and not y["gross_profit"]) or (ni is not None and nii >= ni)))

    # the year table
    table = []
    for end in reversed(ends):
        table.append({"end": end, "fiscal": fiscal(end), "ocf": y["ocf"].get(end), "capex": y["capex"].get(end),
                      "fcf": y["fcf"].get(end), "net_income": y["net_income"].get(end),
                      "eps": y["eps"].get(end), "equity": y["equity"].get(end), "debt": y["debt"].get(end),
                      "shares": y["shares"].get(end), "revenue": y["revenue"].get(end)})

    # base FCF, 3-year average
    fcf0 = y["fcf"].get(latest)
    last3 = ends[-3:]
    avg3 = None
    if len(last3) == 3 and all(y["fcf"].get(e) is not None for e in last3):
        avg3 = sum(y["fcf"][e] for e in last3) / 3.0

    # growth
    growth_from, growth_hist, clipped = None, None, False
    for key, label in (("fcf", "free cash flow"), ("revenue", "revenue")):
        have = sorted(e for e in y[key] if y[key][e] is not None)
        if len(have) >= 2:
            n = int(have[-1][:4]) - int(have[0][:4])
            v = cagr(y[key][have[0]], y[key][have[-1]], n)
            if v is not None:
                growth_hist = v
                growth_from = "%s CAGR %s to %s (%d year%s), from Yahoo's figures" % (
                    label, fiscal(have[0]), fiscal(have[-1]), n, "" if n == 1 else "s")
                break
            notes.append("no %s CAGR: Yahoo's %s for %s or %s is zero or negative" % (
                label, label, fiscal(have[0]), fiscal(have[-1])))
        else:
            notes.append("no %s CAGR: Yahoo has %s for %d year%s" % (
                label, label, len(have), "" if len(have) == 1 else "s"))
    if growth is not None:
        g, g_source = float(growth), "--growth, your figure"
    elif growth_hist is not None:
        g = min(GROWTH_CAP, max(GROWTH_FLOOR, growth_hist))
        clipped = abs(g - growth_hist) > 1e-9
        g_source = growth_from + (" (%s, clipped to the %s to %s range)" % (
            pc(growth_hist), pc(GROWTH_FLOOR), pc(GROWTH_CAP)) if clipped else "")
    else:
        g, g_source = None, None

    # currencies
    comparable = price is not None and currency == (price_currency or "INR")
    if price is not None and not comparable:
        notes.append("Yahoo reports this company's figures in %s while the price is in %s. Nothing is "
                     "converted, so the per-share values are in %s and are not compared with the price"
                     % (currency, price_currency, currency))

    out = {"symbol": symbol, "currency": currency, "latest_year": latest, "latest_fiscal": fiscal(latest),
           "price": price, "price_currency": price_currency, "comparable": comparable, "lender": lender,
           "table": table, "gaps": gaps, "notes": notes, "fcf0": fcf0, "fcf_avg3": avg3,
           "fcf_avg3_years": [fiscal(e) for e in last3] if avg3 is not None else None,
           "growth": g, "growth_source": g_source, "growth_historical": growth_hist, "growth_clipped": clipped,
           "discount": discount, "terminal": terminal, "cash": cash, "cash_from": cash_from, "debt": debt,
           "shares": shares, "shares_from": shares_from, "source": SOURCE}

    # 1. DCF
    out["dcf"], out["dcf_why_not"] = None, None
    if lender:
        out["dcf_why_not"] = "a bank or lender: a DCF on free cash flow does not fit it"
    elif fcf0 is None:
        out["dcf_why_not"] = "Yahoo has no free cash flow for the year ending %s (%s), so the DCF cannot be " \
                             "done (nothing is guessed)" % (latest, fiscal(latest))
    elif fcf0 <= 0:
        out["dcf_why_not"] = "the latest free cash flow (%s, %s) is negative or zero, so the DCF cannot be " \
                             "done: there is no cash flow to grow" % (money(fcf0, currency), fiscal(latest))
    elif shares is None:
        out["dcf_why_not"] = "Yahoo has no share count for %s, so there is no per-share value" % fiscal(latest)
    elif debt is None or cash is None:
        out["dcf_why_not"] = "Yahoo has no %s for %s, and equity value needs it (nothing is guessed)" % (
            "total debt" if debt is None else "cash", fiscal(latest))
    elif g is None:
        out["dcf_why_not"] = "no growth rate: Yahoo's history does not give a free cash flow or revenue " \
                             "CAGR. Pass one with --growth"
    else:
        out["dcf"] = dcf(fcf0, g, discount, terminal, cash, debt, shares)

    # 2. reverse DCF
    out["reverse"], out["reverse_why_not"] = None, None
    if price is None:
        out["reverse_why_not"] = "no price"
    elif not comparable:
        out["reverse_why_not"] = "the figures are in %s and the price in %s; nothing is converted" % (
            currency, price_currency)
    elif fcf0 is None or fcf0 <= 0:
        out["reverse_why_not"] = "no positive free cash flow for %s to start from" % fiscal(latest)
    elif shares is None or debt is None or cash is None:
        out["reverse_why_not"] = "a figure it needs (shares, debt or cash) is missing for %s" % fiscal(latest)
    else:
        out["reverse"] = reverse_dcf(price, fcf0, discount, terminal, cash, debt, shares)

    # 3. Graham number
    eps, eps_from = y["eps"].get(latest), "Yahoo's diluted EPS for %s" % fiscal(latest)
    if eps is None:
        base = y["net_income_common"].get(latest)
        base_word = "net income to common shareholders"
        if base is None:
            base, base_word = y["net_income"].get(latest), "net income"
        if base is not None and shares:
            eps = base / shares
            eps_from = ("worked out by the tool: %s %s / %s shares, because Yahoo has no diluted EPS for %s"
                        % (base_word, fiscal(latest), count(shares), fiscal(latest)))
        else:
            eps_from = None
    equity = y["equity"].get(latest)
    bvps = equity / shares if equity is not None and shares else None
    out.update({"eps": eps, "eps_from": eps_from, "book_value": equity, "bvps": bvps,
                "graham": graham(eps, bvps), "graham_why_not": None})
    if out["graham"] is None:
        if eps is None or bvps is None:
            out["graham_why_not"] = "Yahoo has no %s for %s" % (
                "EPS, and no net income and share count to work it out" if eps is None
                else "stockholders' equity or share count", fiscal(latest))
        elif eps <= 0:
            out["graham_why_not"] = "EPS is negative or zero (%s): the formula needs a profit" % per_share(eps, currency)
        else:
            out["graham_why_not"] = "book value is negative or zero: the formula needs a positive one"

    # 4. grid
    out["grid"] = grid(fcf0, g, terminal, cash, debt, shares) if out["dcf"] else None

    # 5. price against each estimate
    mos = {}
    if comparable:
        if out["dcf"]:
            mos["dcf"] = margin_of_safety(out["dcf"]["per_share"], price)
        if out["graham"]:
            mos["graham"] = margin_of_safety(out["graham"], price)
    out["margin_of_safety"] = mos
    out["estimates"] = sum(1 for v in (out["dcf"], out["reverse"] and out["reverse"].get("growth") is not None,
                                       out["graham"]) if v)
    return out


# ---------------------------------------------------------------- output

def _vs(estimate_name, m, price, estimate, cur):
    if m is None:
        return None
    if abs(m) < 0.05:
        return "Price %s is level with the %s (%s)." % (per_share(price, cur), estimate_name, per_share(estimate, cur))
    return "Price %s is %.1f%% %s the %s (%s)." % (
        per_share(price, cur), abs(m) if m > 0 else 100.0 * (price - estimate) / estimate,
        "below" if m > 0 else "above", estimate_name, per_share(estimate, cur))


def render(r, name=None, price_info=None, checked=None):
    cur = r["currency"]
    sym = r["symbol"]
    out = []
    head = "%s. Intrinsic value estimate from %s's figures. Source: Yahoo Finance (%s)" % (
        "%s (%s)" % (name, sym) if name else sym, r["latest_fiscal"], yahoo_symbol(sym))
    out.append(head + (", fetched %s." % checked if checked else "."))
    if r["price"] is not None:
        when = (price_info or {}).get("time_ist")
        out.append("Price %s%s." % (per_share(r["price"], r["price_currency"]),
                                    " (Yahoo, last trade %s, delayed)" % when if when else ""))
    else:
        out.append("No price: nothing below is compared with the market.")
    out.append(CONSOLIDATED_NOTE)
    if cur != "INR":
        out.append("Yahoo reports this company in %s, not rupees: amounts are in %s millions and nothing is "
                   "converted." % (cur, cur))
    out.append("")
    unit = "%s crore" % RUPEE if cur == "INR" else "%s millions" % cur
    out.append("Yearly figures from Yahoo (%s; a dash is a figure Yahoo does not have, never zero):" % unit)
    out.append("%-11s %-5s %10s %9s %10s %10s %11s %10s %15s" % (
        "year end", "", "op cash", "capex", "free cash", "net inc", "equity", "total debt", "shares"))
    for t in r["table"]:
        out.append("%-11s %-5s %10s %9s %10s %10s %11s %10s %15s" % (
            t["end"], t["fiscal"], amount(t["ocf"], cur), amount(t["capex"], cur), amount(t["fcf"], cur),
            amount(t["net_income"], cur), amount(t["equity"], cur), amount(t["debt"], cur), count(t["shares"])))
    if r["gaps"]:
        out.append("")
        out.append("Gaps (nothing is estimated to fill them):")
        out += ["  - %s." % g for g in r["gaps"]]
    if r["lender"]:
        out.append("")
        out.append("WARNING: " + LENDER_WARNING)

    # 1
    out.append("")
    out.append("1. Two-stage DCF on free cash flow")
    if r["fcf0"] is not None:
        line = "  Base FCF0 = %s's free cash flow, %s." % (r["latest_fiscal"], money(r["fcf0"], cur))
        if r["fcf_avg3"] is not None:
            line += " The 3-year average (%s to %s) is %s, shown for comparison, not used." % (
                r["fcf_avg3_years"][0], r["fcf_avg3_years"][-1], money(r["fcf_avg3"], cur))
        out.append(line)
    d = r["dcf"]
    if d is None:
        out.append("  Not done: %s." % r["dcf_why_not"])
    else:
        out.append("  Growth g = %s a year in years 1 to %d: %s." % (pc(d["growth"]), d["years"], r["growth_source"]))
        out.append("  Terminal growth gt = %s (--terminal). Discount rate r = %s (--discount): %s." % (
            pc(d["terminal"]), pc(d["discount"]), DISCOUNT_NOTE))
        out.append("  FCF_t = FCF0 x (1 + g)^t;  present value = FCF_t / (1 + r)^t")
        out.append("  %-5s %14s %10s %14s" % ("year", "FCF", "1/(1+r)^t", "present value"))
        for row in d["rows"]:
            out.append("  %-5d %14s %10.4f %14s" % (row["year"], money(row["fcf"], cur).replace(" cr", ""),
                                                    row["factor"], money(row["pv"], cur).replace(" cr", "")))
        out.append("  Years 1 to %d, present value: %s." % (d["years"], money(d["pv_stage1"], cur)))
        out.append("  Terminal value at year %d = FCF_%d x (1 + gt) / (r - gt) = %s x %.2f / %.2f = %s;"
                   % (d["years"], d["years"], money(d["rows"][-1]["fcf"], cur), 1 + d["terminal"] / 100.0,
                      (d["discount"] - d["terminal"]) / 100.0, money(d["terminal_value"], cur)))
        out.append("    its present value / (1 + r)^%d = %s, %.0f%% of the total present value." % (
            d["years"], money(d["pv_terminal"], cur), d["terminal_share"] or 0))
        out.append("  Present value of the cash flows   %s" % money(d["present_value"], cur))
        out.append("  + cash and short-term investments %s  (%s, %s)" % (money(d["cash"], cur), r["latest_fiscal"],
                                                                         r["cash_from"]))
        out.append("  - total debt                      %s  (%s)" % (money(d["debt"], cur), r["latest_fiscal"]))
        out.append("  = equity value                    %s" % money(d["equity"], cur))
        out.append("  / shares                          %s  (%s)" % (count(d["shares"]), r["shares_from"]))
        out.append("  = DCF value per share             %s" % per_share(d["per_share"], cur))

    # 2
    out.append("")
    out.append("2. Reverse DCF: what growth the price assumes")
    rv = r["reverse"]
    if rv is None:
        out.append("  Not done: %s." % r["reverse_why_not"])
    elif rv["growth"] is None:
        out.append("  No answer: %s (at r %s and gt %s)." % (rv["text"], pc(r["discount"]), pc(r["terminal"])))
    else:
        out.append("  At a %s discount rate and %s terminal growth, the price of %s assumes free cash flow "
                   "%s a year for %d years, from %s's %s." % (
                       pc(r["discount"]), pc(r["terminal"]), per_share(r["price"], cur), implied(rv["growth"]),
                       STAGE1_YEARS, r["latest_fiscal"], money(r["fcf0"], cur)))
        if r["growth_historical"] is not None:
            out.append("  For comparison, Yahoo's history gives %s (%s)." % (
                pc(r["growth_historical"]), r["growth_source"].split(" (")[0] if r["growth_source"] and
                not r["growth_source"].startswith("--") else "the historical CAGR"))
        if r["lender"]:
            out.append("  A lender's free cash flow is not a cash flow its owners can take: read this as a "
                       "rough curiosity, not a measure.")

    # 3
    out.append("")
    out.append("3. Graham number = sqrt(22.5 x EPS x book value per share)")
    if r["eps"] is not None:
        out.append("  EPS %s (%s)." % (per_share(r["eps"], cur), r["eps_from"]))
    if r["bvps"] is not None:
        out.append("  Book value per share %s = stockholders' equity %s / %s shares." % (
            per_share(r["bvps"], cur), money(r["book_value"], cur), count(r["shares"])))
    if r["graham"] is None:
        out.append("  Not worked out: %s." % r["graham_why_not"])
    else:
        out.append("  sqrt(22.5 x %.2f x %.2f) = %s per share." % (r["eps"], r["bvps"], per_share(r["graham"], cur)))
        out.append("  Graham meant it for steady, modestly growing companies (15 times earnings, 1.5 times book); "
                   "it ignores growth and the quality of the business.")

    # 4
    if r["grid"]:
        gr = r["grid"]
        out.append("")
        out.append("4. DCF value per share as the two assumptions move (rows: discount rate; columns: growth "
                   "in years 1 to 5; terminal %s)" % pc(r["terminal"]))
        out.append("  %-9s" % "r \\ g" + "".join("%13s" % pc(g) for g in gr["growths"]))
        for disc, row in zip(gr["discounts"], gr["rows"]):
            out.append("  %-9s" % pc(disc) + "".join("%13s" % ("n/a" if v is None else per_share(v, cur))
                                                      for v in row))
        if gr["low"] is not None and d:
            out.append("  From %s to %s per share: the low end is %.0f%% under the base estimate, the high "
                       "end %.0f%% over it. Moving two assumptions a few points either way moves the answer "
                       "that much."
                       % (per_share(gr["low"], cur), per_share(gr["high"], cur),
                          100.0 * (d["per_share"] - gr["low"]) / d["per_share"] if d["per_share"] > 0 else 0,
                          100.0 * (gr["high"] - d["per_share"]) / d["per_share"] if d["per_share"] > 0 else 0))
        if len(gr["growths"]) < len(GRID_STEPS):
            out.append("  Growth below 0%% is clipped at 0%%, so there are %d growth columns, not %d." % (
                len(gr["growths"]), len(GRID_STEPS)))

    # 5
    out.append("")
    out.append("5. Price against each estimate (a percent, not a verdict)")
    if not r["comparable"]:
        out.append("  Not compared: %s." % ("no price" if r["price"] is None else
                                           "the figures are in %s and the price in %s" % (cur, r["price_currency"])))
    else:
        lines = []
        if r["dcf"]:
            lines.append(_vs("DCF estimate", r["margin_of_safety"].get("dcf"), r["price"], r["dcf"]["per_share"], cur))
        if r["graham"]:
            lines.append(_vs("Graham number", r["margin_of_safety"].get("graham"), r["price"], r["graham"], cur))
        if rv and rv.get("growth") is not None:
            lines.append("The price assumes free cash flow %s a year for %d years (reverse DCF)." % (
                implied(rv["growth"]), STAGE1_YEARS))
        lines = [ln for ln in lines if ln]
        out += ["  " + ln for ln in lines] if lines else ["  No estimate to compare with."]

    if r["notes"]:
        out.append("")
        out += ["note: %s." % n for n in r["notes"]]
    out.append("")
    out.append("Read this before the numbers above:")
    limits = list(LIMITS)
    if not r["grid"]:
        limits[0] = limits[0].replace(": see the grid.", ".")
    out += ["  - " + ln for ln in limits]
    if r["lender"]:
        out.append("  - Banks and other lenders: a DCF on free cash flow does not fit them (see the warning).")
    out.append(NOT_ADVICE)
    return "\n".join(out) + "\n"


def _jsonable(r):
    return json.loads(json.dumps(r, default=str))


def main(argv=None):
    for _s in (sys.stdout, sys.stderr):
        try:
            _s.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("symbols", nargs="+", help="NSE symbols, e.g. TCS HDFCBANK \"M&M\"")
    ap.add_argument("--growth", type=float, help="stage-1 growth in percent a year (default: the historical "
                                                 "FCF or revenue CAGR, clipped to 0..15)")
    ap.add_argument("--terminal", type=float, default=DEFAULT_TERMINAL, help="terminal growth, percent (4)")
    ap.add_argument("--discount", type=float, default=DEFAULT_DISCOUNT,
                    help="discount rate, percent (12): an assumed cost of equity, not a fact")
    ap.add_argument("--price", type=float, help="use this price in rupees instead of Yahoo's")
    ap.add_argument("--offline", metavar="DIR", help="read timeseries-<SYMBOL>.json and chart-<SYMBOL>.json from DIR")
    ap.add_argument("--cache-dir", default=os.path.join("trader", "cache"))
    ap.add_argument("--refresh", action="store_true", help="ignore the cache and ask Yahoo again")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    if args.discount <= args.terminal:
        print("value: --discount (%s) must be above --terminal (%s): otherwise the terminal value is infinite "
              "or negative" % (pc(args.discount), pc(args.terminal)), file=sys.stderr)
        return 2
    if args.growth is not None and not (SOLVE_LOW < args.growth < SOLVE_HIGH):
        print("value: --growth wants a percent between %d and %d" % (SOLVE_LOW, SOLVE_HIGH), file=sys.stderr)
        return 2
    if args.price is not None and args.price <= 0:
        print("value: --price wants a positive number of rupees", file=sys.stderr)
        return 2
    now = _dt.datetime.now(_dt.timezone.utc).replace(microsecond=0)
    checked = to_ist(now).strftime("%Y-%m-%d %H:%M IST")
    fetcher = Fetcher(offline=args.offline, cache_dir=args.cache_dir, refresh=args.refresh, now=now)
    results, done, failed = [], 0, 0
    for raw in args.symbols:
        sym = nse_symbol(raw)
        if not SYMBOL.match(sym):
            print("value: %s is not an NSE symbol like RELIANCE, M&M or BAJAJ-AUTO: skipped" % raw, file=sys.stderr)
            failed += 1
            continue
        try:
            doc = _json(fetcher.timeseries(sym), "fundamentals")
            price_info, price_note = None, None
            if args.price is not None:
                price_info = {"price": round(args.price, 2), "currency": "INR", "time_ist": None}
            else:
                try:
                    price_info = parse_price(_json(fetcher.chart(sym), "chart"))
                except ValuationError as exc:
                    price_note = "no price from Yahoo (%s): nothing is compared with the market" % exc
            r = analyse(doc, price=price_info["price"] if price_info else None, symbol=sym, growth=args.growth,
                        discount=args.discount, terminal=args.terminal,
                        price_currency=price_info["currency"] if price_info else "INR")
            if price_note:
                r["notes"].append(price_note)
            if args.price is not None:
                r["notes"].append("the price is yours (--price), not Yahoo's")
        except ValuationError as exc:
            print("value: %s: %s" % (sym, exc), file=sys.stderr)
            failed += 1
            continue
        r["price_time_ist"] = (price_info or {}).get("time_ist")
        r["fetched_from"] = dict(fetcher.used)
        results.append(r)
        if r["estimates"]:
            done += 1
        else:
            failed += 1
        if not args.json:
            sys.stdout.write(render(r, price_info=price_info, checked=checked))
            sys.stdout.write("\n")
    if args.json:
        print(json.dumps({"checked_ist": checked[:16], "companies": _jsonable(results),
                          "limits": list(LIMITS), "not_advice": NOT_ADVICE}, indent=2, ensure_ascii=False))
    if not results:
        return 2
    return 0 if not failed else (1 if done else 2)


if __name__ == "__main__":
    sys.exit(main())
