"""Tests for the pure tariff logic (no Home Assistant needed)."""

from __future__ import annotations

from datetime import date
import importlib.util
from pathlib import Path
import sys
import unittest

_SPEC = importlib.util.spec_from_file_location(
    "gas_tur_tariff",
    Path(__file__).parents[1] / "custom_components" / "gas_tur" / "tariff.py",
)
tariff = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = tariff
_SPEC.loader.exec_module(tariff)

PAGE = """
<div><h3>TUR 2</h3><p><strong>Precios sin descuentos ni impuestos:</strong></p>
<ul><li>T&eacute;rmino fijo: 8,17&nbsp;&euro;/mes</li><li>Término variable: <b>0,050428</b> €/kWh</li></ul>
<p><strong>Precios incluyendo impuestos (impuesto hidrocarburos e IVA 21%):</strong></p>
<ul><li>Término fijo: 9,89 €/mes</li><li>Término variable: 0,063849 €/kWh</li></ul></div>
"""

HISTORY = [
    tariff.PricePeriod(date(2026, 7, 1), 8.11, 0.041199),
    tariff.PricePeriod(date(2026, 10, 1), 8.17, 0.050428),
]


class ParseTest(unittest.TestCase):
    def test_parse_page(self):
        prices = tariff.parse_prices(PAGE)
        self.assertEqual(prices.fixed_month, 8.17)
        self.assertEqual(prices.variable, 0.050428)
        self.assertEqual(prices.fixed_month_taxed, 9.89)
        self.assertEqual(prices.variable_taxed, 0.063849)

    def test_derive_ieh(self):
        self.assertEqual(tariff.derive_ieh(tariff.parse_prices(PAGE), 21), 0.00234)

    def test_parse_rejects_garbage(self):
        with self.assertRaises(ValueError):
            tariff.parse_prices("<html>mantenimiento</html>")
        with self.assertRaises(ValueError):
            tariff.parse_prices("Término fijo: 0 €/mes Término variable: 0 €/kWh")

    def test_daily_fixed_matches_bill(self):
        self.assertEqual(tariff.daily_fixed(8.11), 0.26663)
        self.assertEqual(tariff.daily_fixed(8.17), 0.268603)


class DatesTest(unittest.TestCase):
    def test_effective_date(self):
        self.assertEqual(tariff.effective_date(date(2026, 10, 2)), date(2026, 10, 1))
        self.assertEqual(tariff.effective_date(date(2026, 12, 31)), date(2026, 12, 31))
        self.assertEqual(tariff.effective_date(date(2027, 1, 15)), date(2027, 1, 1))

    def test_price_on(self):
        self.assertEqual(tariff.price_on(HISTORY, date(2026, 9, 30)).variable, 0.041199)
        self.assertEqual(tariff.price_on(HISTORY, date(2026, 10, 1)).variable, 0.050428)
        self.assertEqual(tariff.price_on(HISTORY, date(2026, 1, 1)).variable, 0.041199)


class BillTest(unittest.TestCase):
    """The bill of 21/10/2026: 24/08 → 21/10, 37 m³, 10,318 kWh/m³, 41,77 €."""

    def bill(self, **kwargs):
        args = dict(
            last_reading_date=date(2026, 8, 24),
            last_reading=22777,
            end_date=date(2026, 10, 21),
            current_reading=22814.45,
            factor=10.318,
            history=HISTORY,
            ieh=0.00234,
            rental_day=0.019068,
            vat=21,
        )
        args.update(kwargs)
        return tariff.compute_bill(**args)

    def test_october_bill_to_the_cent(self):
        bill = self.bill()
        self.assertEqual((bill.days, bill.m3, bill.kwh), (58, 37, 382))
        amounts = [(line.concept, line.quantity, line.amount) for line in bill.lines]
        self.assertEqual(
            amounts,
            [
                ("Término fijo", 37, 9.87),
                ("Término fijo", 21, 5.64),
                ("Consumo gas", 244, 10.05),
                ("Consumo gas", 138, 6.96),
                ("Impuesto hidrocarburos", 382, 0.89),
                ("Alquiler de contador", 58, 1.11),
            ],
        )
        self.assertEqual(bill.lines[0].start, date(2026, 8, 25))
        self.assertEqual(bill.lines[0].end, date(2026, 9, 30))
        self.assertEqual(bill.lines[1].start, date(2026, 10, 1))
        self.assertEqual((bill.base, bill.vat, bill.total), (34.52, 7.25, 41.77))

    def test_same_day_is_empty(self):
        bill = self.bill(last_reading_date=date(2026, 10, 21), last_reading=22814)
        self.assertEqual((bill.days, bill.total, bill.lines), (0, 0.0, []))

    def test_single_price(self):
        bill = self.bill(last_reading_date=date(2026, 10, 21), last_reading=22814,
                         end_date=date(2026, 11, 2), current_reading=22830.2)
        self.assertEqual((bill.days, bill.m3, bill.kwh), (12, 16, 165))
        self.assertEqual(len(bill.lines), 4)
        self.assertEqual(bill.lines[0].amount, 3.22)

    def test_reading_below_bill_gives_zero(self):
        self.assertEqual(self.bill(current_reading=22700).m3, 0)


class PriceTest(unittest.TestCase):
    def test_price_per_m3(self):
        self.assertEqual(tariff.price_per_m3(0.050428, 0.00234, 10.462, 21), 0.668)

    def test_fixed_per_day(self):
        self.assertAlmostEqual(tariff.fixed_per_day_taxed(8.17, 0.019068, 21), 0.348082, places=6)

    def test_add_price_replaces_same_start(self):
        hist = tariff.add_price(HISTORY, tariff.PricePeriod(date(2026, 10, 1), 8.17, 0.05))
        self.assertEqual([p.variable for p in hist], [0.041199, 0.05])


class DailyRowsTest(unittest.TestCase):
    HISTORY = [
        tariff.PricePeriod(date(2026, 7, 1), 8.11, 0.041199),
        tariff.PricePeriod(date(2026, 10, 1), 8.17, 0.050428),
    ]

    def _rows(self, history=None, days=30):
        return tariff.daily_rows(
            {date(2026, 9, 30): 1.0, date(2026, 10, 1): 2.0, date(2026, 10, 3): 0.5},
            self.HISTORY if history is None else history,
            today=date(2026, 10, 4),
            today_m3=0.25,
            factor=10.318,
            ieh=0.00234,
            rental_day=0.019068,
            vat=21,
            days=days,
        )

    def test_newest_first_and_skips_missing_days(self):
        rows = self._rows()
        self.assertEqual([r["fecha"] for r in rows], ["2026-10-04", "2026-10-03", "2026-10-01", "2026-09-30"])
        self.assertEqual(rows[0]["m3"], 0.25)  # today is live
        self.assertEqual(rows[0]["dia_semana"], 6)  # Sunday
        self.assertEqual(rows[2]["kwh"], 20.6)

    def test_each_day_uses_the_price_of_that_day(self):
        rows = {r["fecha"]: r["coste"] for r in self._rows()}
        old, new = self.HISTORY
        expect_old = tariff.money(
            1.0 * tariff.price_per_m3(old.variable, 0.00234, 10.318, 21)
            + tariff.fixed_per_day_taxed(old.fixed_month, 0.019068, 21)
        )
        expect_new = tariff.money(
            2.0 * tariff.price_per_m3(new.variable, 0.00234, 10.318, 21)
            + tariff.fixed_per_day_taxed(new.fixed_month, 0.019068, 21)
        )
        self.assertEqual(rows["2026-09-30"], expect_old)
        self.assertEqual(rows["2026-10-01"], expect_new)

    def test_limit_and_no_prices(self):
        self.assertEqual(len(self._rows(days=2)), 2)
        self.assertTrue(all(r["coste"] is None for r in self._rows(history=[])))
        # price_on() needs a non-empty history, so an empty list must not raise
        self.assertEqual(len(self._rows(history=[])), 4)


class MonthlyRowsTest(unittest.TestCase):
    HISTORY = DailyRowsTest.HISTORY

    def _rows(self, history=None, months=12):
        return tariff.monthly_rows(
            {date(2026, 8, 1): 3.0, date(2026, 9, 1): 4.0, date(2026, 10, 1): 9.0, date(2026, 12, 1): 99.0},
            self.HISTORY if history is None else history,
            today=date(2026, 10, 21),
            today_m3=5.0,
            factor=10.318,
            ieh=0.00234,
            rental_day=0.019068,
            vat=21,
            months=months,
        )

    def test_newest_first_current_month_is_live(self):
        rows = self._rows()
        self.assertEqual([r["mes"] for r in rows], ["2026-10", "2026-09", "2026-08"])
        self.assertEqual(rows[0]["m3"], 5.0)
        self.assertEqual(rows[0]["dias"], 21)
        self.assertEqual(rows[1]["dias"], 30)
        self.assertEqual(rows[1]["kwh"], 41.3)

    def test_month_priced_with_its_own_price_and_days(self):
        rows = {r["mes"]: r["coste"] for r in self._rows()}
        old, new = self.HISTORY
        expect = tariff.money(
            4.0 * tariff.price_per_m3(old.variable, 0.00234, 10.318, 21)
            + tariff.fixed_per_day_taxed(old.fixed_month, 0.019068, 21) * 30
        )
        self.assertEqual(rows["2026-09"], expect)
        self.assertNotEqual(rows["2026-10"], rows["2026-09"])

    def test_limit_year_wrap_and_no_prices(self):
        self.assertEqual(len(self._rows(months=2)), 2)
        rows = tariff.monthly_rows(
            {date(2025, 12, 1): 1.0, date(2026, 1, 1): 2.0}, [], today=date(2026, 1, 15), today_m3=2.0,
            factor=10.0, ieh=0.0, rental_day=0.0, vat=21, months=3,
        )
        self.assertEqual([r["mes"] for r in rows], ["2026-01", "2025-12"])
        self.assertTrue(all(r["coste"] is None for r in rows))


if __name__ == "__main__":
    unittest.main()
