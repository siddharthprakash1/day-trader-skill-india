import io
import json
import math
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

from _load import FIX, load

value = load("trader-value", "value")
# Real answers saved on 2026-12-08 about 14:51 India time, from the tool's own requests:
#   timeseries-<SYMBOL>.json  Yahoo's fundamentals-timeseries answer (annual lines) for TCS.NS, HDFCBANK.NS
#                             and INFY.NS (which Yahoo reports in US dollars)
#   chart-<SYMBOL>.json       Yahoo's chart answer (range=1d, interval=1d), for the price
# That day Yahoo had no annual diluted EPS and no annual revenue for any of the three.
DIR = os.path.join(FIX, "trader-value")
RS = chr(0x20b9)


def doc(sym):
    with open(os.path.join(DIR, "timeseries-%s.json" % sym), encoding="utf-8") as fh:
        return json.load(fh)


def chart(sym):
    with open(os.path.join(DIR, "chart-%s.json" % sym), encoding="utf-8") as fh:
        return json.load(fh)


def run(args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = value.main(args)
    return code, out.getvalue(), err.getvalue()


def offline(*args):
    return run(list(args) + ["--offline", DIR])


def series(points):
    """A tiny made-up Yahoo answer: {yahoo type: {asOfDate: value}}."""
    result = []
    for t, vals in points.items():
        result.append({"meta": {"type": [t]}, t: [
            {"asOfDate": d, "periodType": "12M", "currencyCode": "INR", "reportedValue": {"raw": v}}
            for d, v in sorted(vals.items())]})
    return {"timeseries": {"result": result}}


YEARS = ("2023-03-31", "2024-03-31", "2025-03-31", "2026-03-31")


def company(**over):
    """A made-up company: FCF 100 crore growing 10% a year, no debt, no cash, 1 crore shares."""
    cr = value.CRORE
    pts = {
        "annualFreeCashFlow": {d: 100 * cr * 1.1 ** i for i, d in enumerate(YEARS)},
        "annualNetIncome": {d: 80 * cr for d in YEARS},
        "annualNetIncomeCommonStockholders": {d: 80 * cr for d in YEARS},
        "annualStockholdersEquity": {d: 500 * cr for d in YEARS},
        "annualOrdinarySharesNumber": {d: cr for d in YEARS},
        "annualTotalDebt": {d: 0.0 for d in YEARS},
        "annualCashCashEquivalentsAndShortTermInvestments": {d: 0.0 for d in YEARS},
        "annualOperatingIncome": {d: 120 * cr for d in YEARS},
        "annualDilutedEPS": {d: 80.0 for d in YEARS},
    }
    for k, v in over.items():
        if v is None:
            pts.pop(k, None)
        else:
            pts[k] = v
    return series(pts)


class Arithmetic(unittest.TestCase):
    def test_no_growth_and_no_terminal_growth_is_a_plain_perpetuity(self):
        # 100 a year forever at 10%: 100 / 0.10 = 1,000, split between years 1 to 5 and the rest
        d = value.dcf(100.0, 0.0, 10.0, 0.0, 0.0, 0.0, 1.0)
        self.assertAlmostEqual(d["pv_stage1"], 379.0787, places=3)    # 100 x the 5-year annuity factor
        self.assertAlmostEqual(d["terminal_value"], 1000.0, places=6)
        self.assertAlmostEqual(d["pv_terminal"], 1000.0 / 1.1 ** 5, places=6)
        self.assertAlmostEqual(d["per_share"], 1000.0, places=6)

    def test_growth_equal_to_the_discount_rate_by_hand(self):
        # g = r = 10%: every year's present value is 100, so 500; FCF_5 = 161.051, terminal at gt 0
        # is 1,610.51, worth 1,000 today. 1,500 + cash 50 - debt 30 = 1,520 over 10 shares = 152
        d = value.dcf(100.0, 10.0, 10.0, 0.0, 50.0, 30.0, 10.0)
        for row in d["rows"]:
            self.assertAlmostEqual(row["pv"], 100.0, places=9)
        self.assertAlmostEqual(d["rows"][-1]["fcf"], 161.051, places=6)
        self.assertAlmostEqual(d["terminal_value"], 1610.51, places=6)
        self.assertAlmostEqual(d["present_value"], 1500.0, places=6)
        self.assertAlmostEqual(d["equity"], 1520.0, places=6)
        self.assertAlmostEqual(d["per_share"], 152.0, places=6)

    def test_terminal_growth_enters_the_formula(self):
        # FCF_5 = 100 (no stage-1 growth), terminal = 100 x 1.04 / (0.12 - 0.04) = 1,300
        d = value.dcf(100.0, 0.0, 12.0, 4.0, 0.0, 0.0, 1.0)
        self.assertAlmostEqual(d["terminal_value"], 1300.0, places=6)
        self.assertAlmostEqual(d["pv_terminal"], 1300.0 / 1.12 ** 5, places=6)
        self.assertAlmostEqual(d["terminal_share"], 100.0 * d["pv_terminal"] / d["present_value"], places=9)

    def test_value_rises_with_growth_and_falls_with_the_discount_rate(self):
        v = lambda g, r: value.per_share_value(100.0, g, r, 4.0, 0.0, 0.0, 1.0)
        self.assertLess(v(5, 12), v(8, 12))
        self.assertGreater(v(8, 11), v(8, 13))

    def test_reverse_dcf_recovers_the_growth_used_to_build_the_price(self):
        for g in (-3.0, 0.0, 7.25, 14.1, 22.0):
            price = value.per_share_value(4795.0, g, 12.0, 4.0, 413.0, 112.0, 36.18)
            got = value.reverse_dcf(price, 4795.0, 12.0, 4.0, 413.0, 112.0, 36.18)
            self.assertAlmostEqual(got["growth"], g, places=6)

    def test_reverse_dcf_says_so_when_no_growth_in_range_explains_the_price(self):
        cheap = value.reverse_dcf(0.01, 100.0, 12.0, 4.0, 0.0, 0.0, 1.0)
        self.assertIsNone(cheap["growth"])
        self.assertEqual(cheap["why"], "below")
        dear = value.reverse_dcf(1e12, 100.0, 12.0, 4.0, 0.0, 0.0, 1.0)
        self.assertIsNone(dear["growth"])
        self.assertEqual(dear["why"], "above")

    def test_graham_number_by_hand(self):
        self.assertAlmostEqual(value.graham(4.0, 10.0), 30.0)          # sqrt(22.5 x 4 x 10) = sqrt(900)
        self.assertAlmostEqual(value.graham(136.01, 296.40), math.sqrt(22.5 * 136.01 * 296.40))

    def test_graham_number_needs_a_profit_and_a_positive_book(self):
        self.assertIsNone(value.graham(-2.0, 10.0))
        self.assertIsNone(value.graham(0.0, 10.0))
        self.assertIsNone(value.graham(4.0, -1.0))
        self.assertIsNone(value.graham(None, 10.0))

    def test_cagr(self):
        self.assertAlmostEqual(value.cagr(100.0, 133.1, 3), 10.0, places=9)
        self.assertIsNone(value.cagr(-5.0, 100.0, 3))          # a loss at either end: no CAGR
        self.assertIsNone(value.cagr(100.0, 0.0, 3))
        self.assertIsNone(value.cagr(100.0, 120.0, 0))

    def test_margin_of_safety_is_against_the_estimate(self):
        self.assertAlmostEqual(value.margin_of_safety(200.0, 150.0), 25.0)    # price 25% below
        self.assertAlmostEqual(value.margin_of_safety(200.0, 250.0), -25.0)   # price 25% above
        self.assertIsNone(value.margin_of_safety(None, 100.0))

    def test_growth_in_words(self):
        self.assertEqual(value.implied(14.1), "grows 14.1%")
        self.assertEqual(value.implied(-5.6), "shrinks 5.6%")


class Refusals(unittest.TestCase):
    def test_discount_at_or_below_terminal_is_refused(self):
        with self.assertRaises(value.ValuationError):
            value.dcf(100.0, 5.0, 4.0, 4.0, 0.0, 0.0, 1.0)
        with self.assertRaises(value.ValuationError):
            value.analyse(company(), price=100.0, discount=3.0, terminal=4.0)
        code, _, err = offline("TCS", "--discount", "4", "--terminal", "5")
        self.assertEqual(code, 2)
        self.assertIn("must be above --terminal", err)

    def test_negative_fcf_means_no_dcf_and_no_guess(self):
        neg = {d: -50 * value.CRORE for d in YEARS}
        r = value.analyse(company(annualFreeCashFlow=neg), price=1000.0, symbol="LOSS")
        self.assertIsNone(r["dcf"])
        self.assertIn("negative or zero", r["dcf_why_not"])
        self.assertIsNone(r["grid"])
        self.assertIsNone(r["reverse"])
        self.assertIsNotNone(r["graham"])                 # Graham still stands on EPS and book
        with self.assertRaises(value.ValuationError):
            value.dcf(-1.0, 5.0, 12.0, 4.0, 0.0, 0.0, 1.0)

    def test_missing_latest_fcf_is_named_and_not_filled(self):
        fcf = {d: 100 * value.CRORE for d in YEARS[:-1]}
        r = value.analyse(company(annualFreeCashFlow=fcf), price=1000.0, symbol="HOLE")
        self.assertIsNone(r["dcf"])
        self.assertIn("no free cash flow for the year ending 2026-03-31", r["dcf_why_not"])
        self.assertIn("no free cash flow from Yahoo for the year ending 2026-03-31 (FY26)", r["gaps"])

    def test_missing_debt_stops_the_dcf_and_is_named(self):
        r = value.analyse(company(annualTotalDebt=None), price=1000.0, symbol="NODEBT")
        self.assertIsNone(r["dcf"])
        self.assertIn("total debt", r["dcf_why_not"])
        self.assertIn("no total debt from Yahoo for any year (FY23 to FY26)", r["gaps"])

    def test_no_history_and_no_growth_flag_means_no_dcf(self):
        one = {YEARS[-1]: 100 * value.CRORE}
        r = value.analyse(company(annualFreeCashFlow=one), price=1000.0, symbol="NEW")
        self.assertIsNone(r["dcf"])
        self.assertIn("--growth", r["dcf_why_not"])
        r = value.analyse(company(annualFreeCashFlow=one), price=1000.0, symbol="NEW", growth=6.0)
        self.assertIsNotNone(r["dcf"])
        self.assertEqual(r["growth_source"], "--growth, your figure")

    def test_no_yearly_figures_at_all_is_an_error(self):
        with self.assertRaises(value.ValuationError):
            value.analyse({"timeseries": {"result": []}}, symbol="NONE")
        with self.assertRaises(value.ValuationError):
            value.analyse({"nothing": 1}, symbol="NONE")

    def test_bad_arguments(self):
        self.assertEqual(offline("TCS", "--growth", "500")[0], 2)
        self.assertEqual(offline("TCS", "--price", "-3")[0], 2)
        code, _, err = offline("NOT A SYMBOL")
        self.assertEqual(code, 2)
        self.assertIn("not an NSE symbol", err)
        code, _, err = offline("WIPRO")                      # no fixture: said, not invented
        self.assertEqual(code, 2)
        self.assertIn("offline: no file", err)


class Growth(unittest.TestCase):
    def test_default_growth_is_the_fcf_cagr_and_says_where_it_came_from(self):
        r = value.analyse(company(), price=1000.0, symbol="X")
        self.assertAlmostEqual(r["growth"], 10.0, places=6)
        self.assertIn("free cash flow CAGR FY23 to FY26 (3 years)", r["growth_source"])
        self.assertFalse(r["growth_clipped"])

    def test_growth_is_clipped_to_0_to_15_and_says_so(self):
        fast = {d: 100 * value.CRORE * 1.4 ** i for i, d in enumerate(YEARS)}
        r = value.analyse(company(annualFreeCashFlow=fast), price=1000.0, symbol="X")
        self.assertEqual(r["growth"], 15.0)
        self.assertTrue(r["growth_clipped"])
        self.assertIn("clipped", r["growth_source"])
        slow = {d: 100 * value.CRORE * 0.9 ** i for i, d in enumerate(YEARS)}
        self.assertEqual(value.analyse(company(annualFreeCashFlow=slow), price=1000.0)["growth"], 0.0)


class Grid(unittest.TestCase):
    def test_five_by_five_around_the_base(self):
        g = value.grid(100.0, 8.0, 4.0, 0.0, 0.0, 1.0)
        self.assertEqual(g["discounts"], [10.0, 11.0, 12.0, 13.0, 14.0])
        self.assertEqual(g["growths"], [4.0, 6.0, 8.0, 10.0, 12.0])
        self.assertEqual(len(g["rows"]), 5)
        self.assertTrue(all(len(row) == 5 for row in g["rows"]))
        self.assertAlmostEqual(g["rows"][2][2], value.per_share_value(100.0, 8.0, 12.0, 4.0, 0.0, 0.0, 1.0))
        self.assertEqual(g["low"], g["rows"][-1][0])         # dearest money, slowest growth
        self.assertEqual(g["high"], g["rows"][0][-1])

    def test_growth_columns_are_clipped_at_zero_once_each(self):
        self.assertEqual(value.grid_growths(1.0), [0.0, 1.0, 3.0, 5.0])
        self.assertEqual(value.grid_growths(0.0), [0.0, 2.0, 4.0])

    def test_a_terminal_rate_above_some_discount_rates_leaves_those_cells_empty(self):
        g = value.grid(100.0, 8.0, 11.0, 0.0, 0.0, 1.0)
        self.assertEqual(g["rows"][0], [None] * 5)           # 10% <= 11%
        self.assertEqual(g["rows"][1], [None] * 5)           # 11% <= 11%
        self.assertTrue(all(v is not None for v in g["rows"][2]))


class Lenders(unittest.TestCase):
    def test_a_bank_gets_the_warning_and_no_dcf(self):
        r = value.analyse(doc("HDFCBANK"), price=873.6, symbol="HDFCBANK")
        self.assertTrue(r["lender"])
        self.assertIsNone(r["dcf"])
        self.assertIsNone(r["grid"])
        self.assertIsNotNone(r["graham"])
        self.assertIsNotNone(r["reverse"]["growth"])
        text = value.render(r)
        self.assertIn("WARNING: This looks like a bank or lender", text)
        self.assertIn("rough curiosity", text)
        self.assertNotIn("4. DCF value per share", text)

    def test_net_interest_income_on_its_own_does_not_make_a_lender(self):
        # TCS has a small net interest income line but also operating income
        self.assertFalse(value.analyse(doc("TCS"), price=2676.8, symbol="TCS")["lender"])
        nii = {d: 900 * value.CRORE for d in YEARS}       # bigger than net income: a lender
        r = value.analyse(company(annualNetInterestIncome=nii), price=1000.0)
        self.assertTrue(r["lender"])


class RealFixtures(unittest.TestCase):
    def test_tcs_figures_parse_as_yahoo_sent_them(self):
        y = value.parse_timeseries(doc("TCS"))["years"]
        self.assertEqual(y["fcf"]["2026-03-31"], 479480000000.0)
        self.assertEqual(y["fcf"]["2023-03-31"], 388650000000.0)
        self.assertEqual(y["shares"]["2026-03-31"], 3618087518.0)
        self.assertEqual(y["debt"]["2026-03-31"], 112830000000.0)
        self.assertEqual(y["cash_st"]["2026-03-31"], 413730000000.0)
        self.assertEqual(y["eps"], {})                       # Yahoo had none that day
        self.assertEqual(value.parse_price(chart("TCS"))["price"], 2676.8)

    def test_tcs_end_to_end(self):
        r = value.analyse(doc("TCS"), price=2676.8, symbol="TCS")
        self.assertEqual(r["latest_fiscal"], "FY26")
        self.assertAlmostEqual(r["growth"], value.cagr(388650000000.0, 479480000000.0, 3))
        d = r["dcf"]
        self.assertAlmostEqual(d["per_share"], value.per_share_value(
            479480000000.0, r["growth"], 12.0, 4.0, 413730000000.0, 112830000000.0, 3618087518.0))
        self.assertAlmostEqual(d["per_share"], 2053.40, places=1)
        price = value.per_share_value(479480000000.0, r["reverse"]["growth"], 12.0, 4.0,
                                      413730000000.0, 112830000000.0, 3618087518.0)
        self.assertAlmostEqual(price, 2676.8, places=4)      # the implied growth gives back the price
        # no diluted EPS from Yahoo: worked out from net income / shares, and said so
        self.assertAlmostEqual(r["eps"], 492100000000.0 / 3618087518.0)
        self.assertIn("worked out by the tool", r["eps_from"])
        self.assertIn("no diluted EPS from Yahoo for any year (FY23 to FY26)", r["gaps"])
        self.assertIn("no revenue from Yahoo for any year (FY23 to FY26)", r["gaps"])

    def test_hdfcbank_cash_is_added_from_its_parts(self):
        r = value.analyse(doc("HDFCBANK"), price=873.6, symbol="HDFCBANK")
        self.assertAlmostEqual(r["cash"], 3650673900000.0 + 7275520800000.0)
        self.assertIn("added up by the tool", r["cash_from"])
        self.assertTrue(any("share count moved +37.9%" in n for n in r["notes"]))

    def test_dollar_figures_are_not_compared_with_a_rupee_price(self):
        r = value.analyse(doc("INFY"), price=1240.5, symbol="INFY", price_currency="INR")
        self.assertEqual(r["currency"], "USD")
        self.assertFalse(r["comparable"])
        self.assertIsNone(r["reverse"])
        self.assertEqual(r["margin_of_safety"], {})
        self.assertIn("Nothing is converted", " ".join(r["notes"]))

    def test_the_printed_report_shows_inputs_formulas_and_the_caveats(self):
        code, out, err = offline("TCS")
        self.assertEqual(code, 0, err)
        for want in ("Base FCF0 = FY26's free cash flow, %s47,948 cr" % RS,
                     "3-year average (FY24 to FY26)",
                     "an assumed cost of equity for an Indian large cap, not a fact",
                     "Terminal value at year 5 = FCF_5 x (1 + gt) / (r - gt)",
                     "= DCF value per share             %s2,053.40" % RS,
                     "the price of %s2,676.80 assumes free cash flow grows" % RS,
                     "sqrt(22.5 x 136.01 x 296.40)",
                     "4. DCF value per share as the two assumptions move",
                     "a percent, not a verdict",
                     "It does not belong in a day-trade decision",
                     "Education and tooling, not financial advice."):
            self.assertIn(want, out)
        low = out.lower()
        for word in ("buy", "sell", "cheap", "undervalued", "overvalued"):
            self.assertNotIn(word, low.replace("buyback", ""), word)

    def test_json_output_and_a_price_of_your_own(self):
        code, out, _ = offline("TCS", "HDFCBANK", "--json", "--price", "2500")
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertEqual([c["symbol"] for c in data["companies"]], ["TCS", "HDFCBANK"])
        self.assertEqual(data["companies"][0]["price"], 2500.0)
        self.assertIn("the price is yours (--price), not Yahoo's", data["companies"][0]["notes"])
        self.assertEqual(data["not_advice"], "Education and tooling, not financial advice.")

    def test_the_cache_is_used_before_yahoo(self):
        with tempfile.TemporaryDirectory() as tmp:
            f = value.Fetcher(cache_dir=tmp)
            day = value.to_ist(f.now).date().isoformat()
            with open(os.path.join(tmp, "value-TCS-timeseries-%s.json" % day), "wb") as fh:
                fh.write(b'{"cached": true}')
            with open(os.path.join(tmp, "value-TCS-chart.json"), "wb") as fh:
                fh.write(b'{"chart": 1}')
            self.assertEqual(f.timeseries("TCS"), b'{"cached": true}')
            self.assertEqual(f.chart("TCS"), b'{"chart": 1}')
            self.assertEqual(f.used, {"timeseries": "cache", "chart": "cache"})


if __name__ == "__main__":
    unittest.main()
