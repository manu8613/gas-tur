"""History of closed bills (pure logic, no Home Assistant needed)."""

from __future__ import annotations

from datetime import date, datetime, timedelta
import importlib.util
from pathlib import Path
import sys
import unittest

_BASE = Path(__file__).parents[1] / "custom_components" / "gas_tur"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(f"gas_tur_{name}", _BASE / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


bills = _load("bills")
tariff = _load("tariff")

NOW = datetime(2026, 12, 16, 11, 0)
D0, D1, D2 = date(2026, 10, 21), date(2026, 12, 16), date(2026, 12, 17)
HISTORY = [
    tariff.PricePeriod(date(2026, 7, 1), 8.11, 0.041199),
    tariff.PricePeriod(date(2026, 10, 1), 8.17, 0.050428),
]


def change(records, old, new, now=NOW, pending=None, amount=None):
    return bills.apply_change(
        records, old_date=old[0], old_reading=old[1], new_date=new[0], new_reading=new[1],
        factor=10.318, now=now, pending=pending, amount=amount,
    )


class ApplyChangeTest(unittest.TestCase):
    def test_one_step_closing(self):
        out = change([], (D0, 22814), (D1, 22950.4), amount=98.1)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["desde"], "2026-10-21")
        self.assertEqual(out[0]["hasta"], "2026-12-16")
        self.assertEqual(out[0]["lectura_desde"], 22814)
        self.assertEqual(out[0]["lectura_hasta"], 22950.4)
        self.assertEqual(out[0]["importe"], 98.1)

    def test_date_first_then_reading(self):
        out = change([], (D0, 22814), (D1, 22814))
        out = change(out, (D1, 22814), (D1, 22950), now=NOW + timedelta(minutes=1))
        self.assertEqual(len(out), 1)
        self.assertEqual((out[0]["lectura_desde"], out[0]["lectura_hasta"]), (22814, 22950))

    def test_reading_first_then_date(self):
        previous = change([], (date(2026, 8, 24), 22777), (D0, 22814), now=NOW - timedelta(days=56))
        out = change(previous, (D0, 22814), (D0, 22950))
        # The reading-only edit touched the previous bill for a moment...
        self.assertEqual(out[-1]["lectura_hasta"], 22950)
        pending = (D0, 22814, NOW)
        out = change(out, (D0, 22950), (D1, 22950), now=NOW + timedelta(minutes=2), pending=pending)
        # ...and the date tells it was a new closing: the previous bill is restored.
        self.assertEqual(len(out), 2)
        self.assertEqual(out[0]["lectura_hasta"], 22814)
        self.assertEqual((out[1]["lectura_desde"], out[1]["lectura_hasta"]), (22814, 22950))

    def test_reading_correction_fixes_last_bill(self):
        out = change([], (D0, 22814), (D1, 22950))
        out = change(out, (D1, 22950), (D1, 22951.5))
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["lectura_hasta"], 22951.5)

    def test_wrong_date_typed_again(self):
        out = change([], (D0, 22814), (D1, 22814))
        out = change(out, (D1, 22814), (D2, 22814), now=NOW + timedelta(minutes=1))
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["hasta"], "2026-12-17")

    def test_date_back_undoes_closing(self):
        out = change([], (D0, 22814), (D1, 22950))
        out = change(out, (D1, 22950), (D0, 22950))
        self.assertEqual(out, [])

    def test_date_back_without_history_does_nothing(self):
        self.assertEqual(change([], (D1, 22950), (D0, 22814)), [])

    def test_factor_after_closing(self):
        out = change([], (D0, 22814), (D1, 22950))
        out = bills.apply_factor(out, bill_date=D1, factor=10.5, now=NOW + timedelta(hours=1))
        self.assertEqual(out[0]["factor"], 10.5)
        later = bills.apply_factor(out, bill_date=D1, factor=11.0, now=NOW + timedelta(days=3))
        self.assertEqual(later[0]["factor"], 10.5)

    def test_upsert_and_remove(self):
        out = change([], (D0, 22814), (D1, 22950))
        old = {"desde": "2026-08-24", "hasta": "2026-10-21", "lectura_desde": 22777,
               "lectura_hasta": 22814, "factor": 10.318, "importe": 41.77, "cerrada": None}
        out = bills.upsert(out, old)
        self.assertEqual([r["hasta"] for r in out], ["2026-10-21", "2026-12-16"])
        out = bills.upsert(out, {**old, "importe": 41.8})
        self.assertEqual(len(out), 2)
        out, removed = bills.remove(out, D0)
        self.assertTrue(removed)
        self.assertEqual(len(out), 1)
        self.assertFalse(bills.remove(out, D0)[1])


class HistoryRowsTest(unittest.TestCase):
    def test_rows_match_the_real_bill(self):
        records = [
            {"desde": "2026-08-24", "hasta": "2026-10-21", "lectura_desde": 22777,
             "lectura_hasta": 22814.45, "factor": 10.318, "importe": 41.8, "cerrada": None},
            {"desde": "2026-10-21", "hasta": "2026-12-16", "lectura_desde": 22814,
             "lectura_hasta": 22950, "factor": 10.318, "importe": None, "cerrada": None},
        ]
        rows = tariff.bill_history_rows(records, HISTORY, ieh=0.00234, rental_day=0.019068, vat=21)
        self.assertEqual([r["hasta"] for r in rows], ["2026-12-16", "2026-10-21"])
        oct_ = rows[1]
        self.assertEqual((oct_["dias"], oct_["m3"], oct_["kwh"]), (58, 37, 382))
        self.assertEqual(oct_["estimado"], 41.77)
        self.assertEqual(oct_["diferencia"], 0.03)
        self.assertIsNone(rows[0]["importe"])
        self.assertIsNone(rows[0]["diferencia"])
        self.assertEqual(rows[0]["coste_dia"], round(rows[0]["estimado"] / 56, 2))

    def test_rows_without_prices(self):
        records = [{"desde": "2026-10-21", "hasta": "2026-12-16", "lectura_desde": 1,
                    "lectura_hasta": 2, "factor": 10, "importe": None}]
        row = tariff.bill_history_rows(records, [], ieh=0, rental_day=0, vat=21)[0]
        self.assertIsNone(row["estimado"])
        self.assertIsNone(row["coste_dia"])
