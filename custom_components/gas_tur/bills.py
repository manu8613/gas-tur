"""History of closed bills (pure data, no Home Assistant imports).

A closed bill is stored as the two readings that limit it::

    {"desde": "2026-10-21", "hasta": "2026-12-16",
     "lectura_desde": 22814.0, "lectura_hasta": 22950.0,
     "factor": 10.318, "importe": 98.12 | None, "cerrada": "<iso datetime>"}

The bill is closed from the dashboard by changing the bill date and the bill
reading (two separate edits, in any order) or in one step with the
``nueva_factura`` action. ``apply_change`` turns each edit into the history.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

# Edits this close to a closing are taken as part of it (reading typed after
# the date, factor of the bill typed afterwards...).
EDIT_WINDOW = timedelta(hours=12)


def _sorted(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(records, key=lambda r: r["hasta"])


def _recent(record: dict[str, Any], now: datetime) -> bool:
    closed = record.get("cerrada")
    if not closed:
        return False
    try:
        return now - datetime.fromisoformat(closed) <= EDIT_WINDOW
    except (TypeError, ValueError):
        return False


def apply_change(
    records: list[dict[str, Any]],
    *,
    old_date: date,
    old_reading: float,
    new_date: date,
    new_reading: float,
    factor: float,
    now: datetime,
    pending: tuple[date, float, datetime] | None = None,
    amount: float | None = None,
) -> list[dict[str, Any]]:
    """History after the bill start moves from (old_date, old_reading) to (new_date, new_reading).

    ``pending`` is the reading the period had before a reading-only edit made
    just before (date, reading, when): when the user types the reading first
    and the date afterwards, that edit belonged to the new closing.
    """
    records = _sorted([dict(r) for r in records])
    last = records[-1] if records and records[-1]["hasta"] == old_date.isoformat() else None
    start_reading = old_reading
    if (
        pending is not None
        and pending[0] == old_date
        and new_date > old_date
        and now - pending[2] <= EDIT_WINDOW
    ):
        start_reading = pending[1]
        if last is not None:
            last["lectura_hasta"] = start_reading

    if new_date == old_date:
        # Correction of the reading that closed the previous bill.
        if last is not None:
            last["lectura_hasta"] = float(new_reading)
            if amount is not None:
                last["importe"] = float(amount)
        return records

    if new_date > old_date:
        if last is not None and _recent(last, now) and last["lectura_hasta"] == last["lectura_desde"]:
            # Date typed again after a first try with no reading yet: move it.
            last.update(hasta=new_date.isoformat(), lectura_hasta=float(new_reading))
            return records
        records.append(
            {
                "desde": old_date.isoformat(),
                "hasta": new_date.isoformat(),
                "lectura_desde": float(start_reading),
                "lectura_hasta": float(new_reading),
                "factor": float(factor),
                "importe": float(amount) if amount is not None else None,
                "cerrada": now.isoformat(),
            }
        )
        return _sorted(records)

    # The date went back: fix or undo the last closing.
    if last is not None:
        if new_date.isoformat() > last["desde"]:
            last.update(hasta=new_date.isoformat(), lectura_hasta=float(new_reading))
        else:
            records.remove(last)
    return records


def apply_factor(
    records: list[dict[str, Any]], *, bill_date: date, factor: float, now: datetime
) -> list[dict[str, Any]]:
    """The factor typed right after closing is the factor of the closed bill."""
    records = [dict(r) for r in records]
    if records and records[-1]["hasta"] == bill_date.isoformat() and _recent(records[-1], now):
        records[-1]["factor"] = float(factor)
    return records


def upsert(records: list[dict[str, Any]], record: dict[str, Any]) -> list[dict[str, Any]]:
    """Add a bill by hand, replacing any bill with the same end date."""
    kept = [dict(r) for r in records if r["hasta"] != record["hasta"]]
    return _sorted([*kept, record])


def remove(records: list[dict[str, Any]], end: date) -> tuple[list[dict[str, Any]], bool]:
    kept = [dict(r) for r in records if r["hasta"] != end.isoformat()]
    return kept, len(kept) != len(records)
