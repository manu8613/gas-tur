"""State, pulse counting and TUR prices for one gas meter."""

from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta
import logging
from typing import Any

import aiohttp

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import (
    async_track_state_change_event,
    async_track_time_change,
    async_track_time_interval,
)
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from .const import (
    CONF_AUTO_PRICES,
    CONF_BILL_DATE,
    CONF_BILL_READING,
    CONF_DEBOUNCE,
    CONF_EDGE,
    CONF_FACTOR,
    CONF_INITIAL_READING,
    CONF_M3_PER_PULSE,
    CONF_PERIOD_DAYS,
    CONF_PULSE_ENTITY,
    CONF_RENTAL,
    CONF_TARIFF,
    DAILY_DAYS,
    DEFAULT_DEBOUNCE,
    DEFAULT_FACTOR,
    DEFAULT_IEH,
    DEFAULT_M3_PER_PULSE,
    DEFAULT_PERIOD_DAYS,
    DEFAULT_RENTAL,
    DEFAULT_TARIFF,
    DEFAULT_VAT,
    DOMAIN,
    EDGE_OFF_ON,
    FLOW_TIMEOUT,
    BILL_BACKFILL_DAYS,
    KEY_BILL_DATE,
    KEY_BILL_READING,
    KEY_FACTOR,
    KEY_IEH,
    KEY_RENTAL,
    KEY_VAT,
    MAX_FLOW,
    MONTHLY_MONTHS,
    PRICE_REFRESH,
    STORAGE_VERSION,
    TARIFF_URLS,
    TICK,
)
from . import bills as bill_log
from .tariff import (
    Bill,
    PricePeriod,
    add_price,
    bill_history_rows,
    compute_bill,
    daily_rows,
    derive_ieh,
    effective_date,
    fixed_per_day_taxed,
    money,
    monthly_rows,
    parse_prices,
    price_on,
    price_per_m3,
    quarter_start,
)

_LOGGER = logging.getLogger(__name__)

type GasTurConfigEntry = ConfigEntry[GasTurManager]


class GasTurManager(DataUpdateCoordinator[None]):
    """Counts pulses, keeps the reading and fetches the TUR prices."""

    config_entry: GasTurConfigEntry

    def __init__(self, hass: HomeAssistant, entry: GasTurConfigEntry) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} {entry.title}",
            update_interval=PRICE_REFRESH,
        )
        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}"
        )
        self.reading: float = 0.0
        self.day: str = ""
        self.day_start: float = 0.0
        self.month: str = ""
        self.month_start: float = 0.0
        self.last_pulse: datetime | None = None
        self.flow: float = 0.0
        self.prices: list[PricePeriod] = []
        self.price_checked: datetime | None = None
        self.price_error: str | None = None
        self.settings: dict[str, Any] = {}
        self.daily: list[dict[str, Any]] = []
        self.monthly: list[dict[str, Any]] = []
        self.bills: list[dict[str, Any]] = []
        self._bill_pending: tuple[date, float, datetime] | None = None
        self._bills_backfill = False

    # ------------------------------------------------------------------ options
    def _opt(self, key: str, default: Any) -> Any:
        entry = self.config_entry
        return entry.options.get(key, entry.data.get(key, default))

    @property
    def pulse_entity(self) -> str:
        return self._opt(CONF_PULSE_ENTITY, "")

    @property
    def m3_per_pulse(self) -> float:
        return float(self._opt(CONF_M3_PER_PULSE, DEFAULT_M3_PER_PULSE))

    @property
    def tariff(self) -> str:
        return self._opt(CONF_TARIFF, DEFAULT_TARIFF)

    @property
    def auto_prices(self) -> bool:
        return bool(self._opt(CONF_AUTO_PRICES, True))

    @property
    def period_days(self) -> int:
        return int(self._opt(CONF_PERIOD_DAYS, DEFAULT_PERIOD_DAYS))

    # ---------------------------------------------------------------- lifecycle
    async def async_load(self) -> None:
        """Restore the saved state, or start from the setup values."""
        data = await self._store.async_load()
        entry = self.config_entry.data
        today = dt_util.now().date()
        if data is None:
            self.reading = float(entry.get(CONF_INITIAL_READING, 0.0))
            self.settings = {
                KEY_FACTOR: float(entry.get(CONF_FACTOR, DEFAULT_FACTOR)),
                KEY_IEH: DEFAULT_IEH,
                KEY_RENTAL: float(entry.get(CONF_RENTAL, DEFAULT_RENTAL)),
                KEY_VAT: DEFAULT_VAT,
                KEY_BILL_READING: float(entry.get(CONF_BILL_READING, self.reading)),
                KEY_BILL_DATE: entry.get(CONF_BILL_DATE, today.isoformat()),
            }
            self.day = today.isoformat()
            self.day_start = self.reading
            self.month = today.strftime("%Y-%m")
            self.month_start = self.reading
            self._save()
            return
        self.reading = float(data["reading"])
        self.day = data.get("day", today.isoformat())
        self.day_start = float(data.get("day_start", self.reading))
        self.month = data.get("month", today.strftime("%Y-%m"))
        self.month_start = float(data.get("month_start", self.reading))
        if last := data.get("last_pulse"):
            self.last_pulse = dt_util.parse_datetime(last)
        self.prices = [PricePeriod.from_dict(p) for p in data.get("prices", [])]
        if checked := data.get("price_checked"):
            self.price_checked = dt_util.parse_datetime(checked)
        self.price_error = data.get("price_error")
        self.settings = data["settings"]
        self.bills = list(data.get("bills", []))
        # Installed before the history existed: rebuild it from the recorder once.
        self._bills_backfill = "bills" not in data

    def _data_to_save(self) -> dict[str, Any]:
        return {
            "reading": self.reading,
            "day": self.day,
            "day_start": self.day_start,
            "month": self.month,
            "month_start": self.month_start,
            "last_pulse": self.last_pulse.isoformat() if self.last_pulse else None,
            "prices": [p.as_dict() for p in self.prices],
            "price_checked": self.price_checked.isoformat() if self.price_checked else None,
            "price_error": self.price_error,
            "settings": self.settings,
            "bills": self.bills,
        }

    @callback
    def _save(self) -> None:
        self._store.async_delay_save(self._data_to_save, 5)

    async def async_flush(self) -> None:
        """Write the state now (on unload)."""
        await self._store.async_save(self._data_to_save())

    async def async_remove_store(self) -> None:
        await self._store.async_remove()

    @callback
    def async_start(self) -> None:
        """Start listening to the pulse sensor and the clock."""
        entry = self.config_entry
        entry.async_on_unload(
            async_track_state_change_event(self.hass, [self.pulse_entity], self._handle_pulse)
        )
        entry.async_on_unload(async_track_time_interval(self.hass, self._tick, TICK))
        entry.async_on_unload(
            async_track_time_change(self.hass, self._midnight, hour=0, minute=0, second=1)
        )
        # The statistics of the last hour are compiled a few minutes after it ends.
        entry.async_on_unload(
            async_track_time_change(self.hass, self.async_refresh_history, minute=6, second=0)
        )
        self._rollover()

    async def async_sync_periods(self, _hass: HomeAssistant | None = None) -> None:
        """Fill today's and this month's use from the recorder statistics.

        After installing (or a migration that imported old statistics) the
        integration only knows the use since it started; the statistics of the
        reading sensor know the whole period.
        """
        if "recorder" not in self.hass.config.components:
            return
        entity_id = er.async_get(self.hass).async_get_entity_id(
            "sensor", DOMAIN, f"{self.config_entry.entry_id}_lectura"
        )
        if entity_id is None:
            return
        from homeassistant.components.recorder import get_instance
        from homeassistant.components.recorder.statistics import statistic_during_period

        self._rollover()
        now = dt_util.now()
        day0 = dt_util.start_of_local_day(now)
        month0 = dt_util.start_of_local_day(now.replace(day=1))
        changed = False
        for start, attr in ((month0, "month_start"), (day0, "day_start")):
            try:
                result = await get_instance(self.hass).async_add_executor_job(
                    statistic_during_period, self.hass, start, None, entity_id, {"change"}, None
                )
            except Exception as err:  # noqa: BLE001 - statistics are optional
                _LOGGER.debug("No se pudieron leer las estadísticas de %s: %s", entity_id, err)
                return
            change = result.get("change") if result else None
            if change is None or not 0 <= change < 100_000:
                continue
            ours = self.reading - getattr(self, attr)
            if change > ours + 0.0005:
                setattr(self, attr, round(self.reading - change, 4))
                changed = True
        if changed:
            _LOGGER.info(
                "Consumo recuperado de las estadísticas: hoy %.2f m³, mes %.2f m³",
                self.m3_today, self.m3_month,
            )
            self._save()
            self.async_update_listeners()

    async def async_refresh_history(self, _when: Any = None) -> None:
        """Rebuild the per-day and per-month tables from the recorder statistics."""
        if "recorder" not in self.hass.config.components:
            return
        entity_id = er.async_get(self.hass).async_get_entity_id(
            "sensor", DOMAIN, f"{self.config_entry.entry_id}_lectura"
        )
        if entity_id is None:
            return
        now = dt_util.now()
        today = now.date()
        day0 = dt_util.start_of_local_day(now)
        month0 = dt_util.start_of_local_day(now.replace(day=1))
        for _ in range(MONTHLY_MONTHS - 1):
            month0 = dt_util.start_of_local_day((month0 - timedelta(days=1)).replace(day=1))
        try:
            by_day = await self._period_changes(
                entity_id, day0 - timedelta(days=DAILY_DAYS - 1), "day"
            )
            by_month = await self._period_changes(entity_id, month0, "month")
        except Exception as err:  # noqa: BLE001 - statistics are optional
            _LOGGER.debug("No se pudo leer el consumo histórico de %s: %s", entity_id, err)
            return
        common = {
            "today": today,
            "today_m3": self.m3_today,
            "factor": self.factor,
            "ieh": self.ieh,
            "rental_day": self.rental,
            "vat": self.vat,
        }
        self.daily = daily_rows(by_day, self.prices, days=DAILY_DAYS, **common)
        self.monthly = monthly_rows(
            {d.replace(day=1): v for d, v in by_month.items()},
            self.prices,
            **{**common, "today_m3": self.m3_month},
            months=MONTHLY_MONTHS,
        )
        self.async_update_listeners()

    async def _period_changes(self, entity_id: str, start: datetime, period: str) -> dict[date, float]:
        """Use per local day/month (keyed by its first day) from the statistics."""
        from homeassistant.components.recorder import get_instance
        from homeassistant.components.recorder.statistics import statistics_during_period

        result = await get_instance(self.hass).async_add_executor_job(
            statistics_during_period,
            self.hass, start, None, {entity_id}, period, None, {"change"},
        )
        changes: dict[date, float] = {}
        for row in result.get(entity_id, []):
            change, begin = row.get("change"), row.get("start")
            if change is None or begin is None or not 0 <= change < 100_000:
                continue
            if isinstance(begin, (int, float)):
                begin = dt_util.utc_from_timestamp(begin)
            changes[dt_util.as_local(begin).date()] = change
        return changes

    @property
    def m3_yesterday(self) -> float | None:
        day = (dt_util.now().date() - timedelta(days=1)).isoformat()
        return next((r["m3"] for r in self.daily if r["fecha"] == day), None)

    @property
    def m3_last_month(self) -> float | None:
        last = (dt_util.now().date().replace(day=1) - timedelta(days=1)).strftime("%Y-%m")
        return next((r["m3"] for r in self.monthly if r["mes"] == last), None)

    # ------------------------------------------------------------------ pulses
    @callback
    def _handle_pulse(self, event: Event[EventStateChangedData]) -> None:
        old, new = event.data["old_state"], event.data["new_state"]
        if old is None or new is None:
            return
        if old.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
            return
        edge = self._opt(CONF_EDGE, "on_off")
        before, after = ("off", "on") if edge == EDGE_OFF_ON else ("on", "off")
        if old.state != before or new.state != after:
            return
        now = dt_util.utcnow()
        if self.last_pulse is not None:
            interval = (now - self.last_pulse).total_seconds()
            if interval < float(self._opt(CONF_DEBOUNCE, DEFAULT_DEBOUNCE)):
                return
            if interval < FLOW_TIMEOUT.total_seconds():
                self.flow = min(round(self.m3_per_pulse * 3600 / interval, 3), MAX_FLOW)
        self.last_pulse = now
        self._rollover()
        self.reading = round(self.reading + self.m3_per_pulse, 4)
        self._save()
        self.async_update_listeners()

    @callback
    def _tick(self, now: datetime) -> None:
        """Let the flow fall when pulses stop."""
        if self.last_pulse is None or self.flow == 0:
            return
        since = (dt_util.utcnow() - self.last_pulse).total_seconds()
        flow = 0.0 if since >= FLOW_TIMEOUT.total_seconds() else min(
            self.flow, round(self.m3_per_pulse * 3600 / max(since, 1), 3)
        )
        if flow != self.flow:
            self.flow = flow
            self.async_update_listeners()

    @callback
    def _midnight(self, now: datetime) -> None:
        if self._rollover():
            self.async_update_listeners()

    @callback
    def _rollover(self) -> bool:
        """Start a new day or month. Returns True if anything changed."""
        today = dt_util.now().date()
        changed = False
        if self.day != today.isoformat():
            self.day, self.day_start = today.isoformat(), self.reading
            changed = True
        if self.month != today.strftime("%Y-%m"):
            self.month, self.month_start = today.strftime("%Y-%m"), self.reading
            changed = True
        if changed:
            self._save()
        return changed

    # ------------------------------------------------------------------ prices
    async def _async_update_data(self) -> None:
        """Fetch the TUR prices. Never fails: keeps the last known prices."""
        if not self.auto_prices:
            return
        url = TARIFF_URLS[self.tariff]
        session = async_get_clientsession(self.hass)
        try:
            async with asyncio.timeout(30):
                response = await session.get(url, headers={"User-Agent": "HomeAssistant gas_tur"})
                response.raise_for_status()
                page = await response.text()
            parsed = parse_prices(page)
        except (aiohttp.ClientError, TimeoutError, ValueError) as err:
            if self.price_error is None:
                _LOGGER.warning("No se pudieron leer los precios TUR de %s: %s", url, err)
            self.price_error = str(err) or type(err).__name__
            self.price_checked = dt_util.utcnow()
            self._save()
            return
        self.price_error = None
        self.price_checked = dt_util.utcnow()
        today = dt_util.now().date()
        latest = self.prices[-1] if self.prices else None
        if (
            latest is None
            or abs(latest.variable - parsed.variable) > 1e-7
            or abs(latest.fixed_month - parsed.fixed_month) > 1e-4
        ):
            start = quarter_start(today) if latest is None else effective_date(today)
            self.prices = add_price(
                self.prices, PricePeriod(start, parsed.fixed_month, parsed.variable)
            )
            _LOGGER.info(
                "Precio TUR %s desde %s: %s €/mes, %s €/kWh",
                self.tariff.upper(), start, parsed.fixed_month, parsed.variable,
            )
        ieh = derive_ieh(parsed, float(self.settings[KEY_VAT]))
        if ieh is not None and abs(ieh - float(self.settings[KEY_IEH])) > 5e-7:
            _LOGGER.info("Impuesto de hidrocarburos actualizado a %s €/kWh", ieh)
            self.settings[KEY_IEH] = ieh
        self._save()

    @callback
    def async_set_price(self, start: date, fixed_month: float, variable: float) -> None:
        self.prices = add_price(self.prices, PricePeriod(start, fixed_month, variable))
        self._save()
        self.async_update_listeners()

    # ---------------------------------------------------------------- settings
    @callback
    def async_set_setting(self, key: str, value: Any) -> None:
        if key == KEY_BILL_DATE:
            self._change_bill(date.fromisoformat(value), self.bill_reading)
            return
        if key == KEY_BILL_READING:
            self._change_bill(self.bill_date, float(value))
            return
        if key == KEY_FACTOR:
            self.bills = bill_log.apply_factor(
                self.bills, bill_date=self.bill_date, factor=float(value), now=dt_util.utcnow()
            )
        self.settings[key] = value
        self._save()
        self.async_update_listeners()

    @callback
    def _change_bill(
        self, new_date: date, new_reading: float, *, amount: float | None = None, when: datetime | None = None
    ) -> None:
        """Move the start of the bill and keep the history of closed bills."""
        now = when or dt_util.utcnow()
        old_date, old_reading = self.bill_date, self.bill_reading
        if new_date == old_date and new_reading == old_reading and amount is None:
            return
        self.bills = bill_log.apply_change(
            self.bills,
            old_date=old_date,
            old_reading=old_reading,
            new_date=new_date,
            new_reading=new_reading,
            factor=self.factor,
            now=now,
            pending=self._bill_pending,
            amount=amount,
        )
        if new_date == old_date:
            # Reading first, date afterwards: remember where the period started.
            pending = self._bill_pending
            if pending is None or pending[0] != old_date or now - pending[2] > bill_log.EDIT_WINDOW:
                self._bill_pending = (old_date, old_reading, now)
        else:
            self._bill_pending = None
        self.settings[KEY_BILL_DATE] = new_date.isoformat()
        self.settings[KEY_BILL_READING] = float(new_reading)
        self._save()
        self.async_update_listeners()

    @callback
    def async_add_bill(
        self,
        start: date,
        end: date,
        start_reading: float,
        end_reading: float,
        factor: float | None,
        amount: float | None,
    ) -> None:
        """Add or replace a closed bill by hand (older bills, real amounts)."""
        self.bills = bill_log.upsert(
            self.bills,
            {
                "desde": start.isoformat(),
                "hasta": end.isoformat(),
                "lectura_desde": float(start_reading),
                "lectura_hasta": float(end_reading),
                "factor": float(factor if factor is not None else self.factor),
                "importe": float(amount) if amount is not None else None,
                "cerrada": None,
            },
        )
        self._save()
        self.async_update_listeners()

    @callback
    def async_remove_bill(self, end: date) -> bool:
        self.bills, removed = bill_log.remove(self.bills, end)
        if removed:
            self._save()
            self.async_update_listeners()
        return removed

    async def async_backfill_bills(self, _hass: HomeAssistant | None = None) -> None:
        """Rebuild the closed bills from the recorder history of the bill entities.

        Runs once, the first time a version with the history starts, so a bill
        closed before updating (while the recorder still keeps it) is not lost.
        """
        if not self._bills_backfill:
            return
        self._bills_backfill = False
        if "recorder" not in self.hass.config.components:
            self._save()
            return
        registry = er.async_get(self.hass)
        entry_id = self.config_entry.entry_id
        ids = {
            kind: registry.async_get_entity_id(platform, DOMAIN, f"{entry_id}_{key}")
            for kind, platform, key in (
                ("date", "date", "fecha_factura"),
                ("reading", "number", "lectura_factura"),
                ("factor", "number", "factor_conversion"),
            )
        }
        if ids["date"] is None or ids["reading"] is None:
            self._save()
            return
        from homeassistant.components.recorder import get_instance
        from homeassistant.components.recorder.history import state_changes_during_period

        start = dt_util.utcnow() - timedelta(days=BILL_BACKFILL_DAYS)
        events: list[tuple[datetime, str, str]] = []
        try:
            for kind, entity_id in ids.items():
                if entity_id is None:
                    continue
                result = await get_instance(self.hass).async_add_executor_job(
                    state_changes_during_period, self.hass, start, None, entity_id
                )
                events.extend(
                    (state.last_changed, kind, state.state) for state in result.get(entity_id, [])
                )
        except Exception as err:  # noqa: BLE001 - the history is optional
            _LOGGER.debug("No se pudo leer el historial de la factura: %s", err)
            self._save()
            return
        records = replay_bill_history(events, self.factor)
        if records:
            known = {r["hasta"] for r in self.bills}
            self.bills = sorted(
                [*self.bills, *(r for r in records if r["hasta"] not in known)],
                key=lambda r: r["hasta"],
            )
            _LOGGER.info("Recuperadas %d facturas cerradas del historial", len(records))
        self._save()
        self.async_update_listeners()

    @callback
    def async_set_reading(self, value: float) -> None:
        """Set the meter reading. Today's and this month's use are not affected."""
        delta = round(value - self.reading, 4)
        self._rollover()
        self.reading = round(value, 4)
        self.day_start = round(self.day_start + delta, 4)
        self.month_start = round(self.month_start + delta, 4)
        self._save()
        self.async_update_listeners()

    @callback
    def async_new_bill(
        self, bill_date: date, reading: float, factor: float | None, amount: float | None = None
    ) -> None:
        """Close the bill: its reading starts the next one and goes to the history.

        ``factor`` and ``amount`` are the ones printed on the bill being closed.
        """
        if factor is not None:
            self.settings[KEY_FACTOR] = float(factor)
        self._bill_pending = None
        self._change_bill(bill_date, float(reading), amount=amount)
        self._save()
        self.async_update_listeners()

    # ------------------------------------------------------------- calculation
    @property
    def factor(self) -> float:
        return float(self.settings[KEY_FACTOR])

    @property
    def ieh(self) -> float:
        return float(self.settings[KEY_IEH])

    @property
    def vat(self) -> float:
        return float(self.settings[KEY_VAT])

    @property
    def rental(self) -> float:
        return float(self.settings[KEY_RENTAL])

    @property
    def bill_date(self) -> date:
        return date.fromisoformat(self.settings[KEY_BILL_DATE])

    @property
    def bill_reading(self) -> float:
        return float(self.settings[KEY_BILL_READING])

    @property
    def price(self) -> PricePeriod | None:
        return price_on(self.prices, dt_util.now().date()) if self.prices else None

    @property
    def m3_today(self) -> float:
        return round(max(self.reading - self.day_start, 0.0), 3)

    @property
    def m3_month(self) -> float:
        return round(max(self.reading - self.month_start, 0.0), 3)

    @property
    def m3_since_bill(self) -> float:
        return round(max(self.reading - self.bill_reading, 0.0), 3)

    @property
    def price_m3(self) -> float | None:
        if (price := self.price) is None:
            return None
        return price_per_m3(price.variable, self.ieh, self.factor, self.vat)

    @property
    def fixed_day(self) -> float | None:
        if (price := self.price) is None:
            return None
        return fixed_per_day_taxed(price.fixed_month, self.rental, self.vat)

    @property
    def cost_today(self) -> float | None:
        if self.price_m3 is None or self.fixed_day is None:
            return None
        return money(self.m3_today * self.price_m3 + self.fixed_day)

    @property
    def cost_month(self) -> float | None:
        if self.price_m3 is None or self.fixed_day is None:
            return None
        return money(self.m3_month * self.price_m3 + self.fixed_day * dt_util.now().day)

    @property
    def bill_history(self) -> list[dict[str, Any]]:
        return bill_history_rows(
            self.bills, self.prices, ieh=self.ieh, rental_day=self.rental, vat=self.vat
        )

    @property
    def last_bill_amount(self) -> float | None:
        if not (rows := self.bill_history):
            return None
        last = rows[0]
        return last["importe"] if last["importe"] is not None else last["estimado"]

    @property
    def bill(self) -> Bill | None:
        if not self.prices:
            return None
        return compute_bill(
            last_reading_date=self.bill_date,
            last_reading=self.bill_reading,
            end_date=dt_util.now().date(),
            current_reading=self.reading,
            factor=self.factor,
            history=self.prices,
            ieh=self.ieh,
            rental_day=self.rental,
            vat=self.vat,
            period_days=self.period_days,
        )


def replay_bill_history(events: list[tuple[datetime, str, str]], factor: float) -> list[dict[str, Any]]:
    """Closed bills from the state changes of the bill date, reading and factor.

    ``events`` are (when, "date" | "reading" | "factor", state). The first known
    value of each entity is the starting point; every later change is applied
    in order with the same rules as a live edit.
    """
    current: dict[str, Any] = {}
    records: list[dict[str, Any]] = []
    pending: tuple[date, float, datetime] | None = None
    for when, kind, raw in sorted(events, key=lambda e: e[0]):
        try:
            value: Any = date.fromisoformat(raw) if kind == "date" else float(raw)
        except (TypeError, ValueError):
            continue  # unknown / unavailable
        if kind == "factor":
            if "date" in current:
                records = bill_log.apply_factor(records, bill_date=current["date"], factor=value, now=when)
            current["factor"] = value
            continue
        if "date" not in current or "reading" not in current:
            current[kind] = value
            continue
        old_date, old_reading = current["date"], current["reading"]
        new_date = value if kind == "date" else old_date
        new_reading = value if kind == "reading" else old_reading
        if new_date == old_date and new_reading == old_reading:
            continue
        records = bill_log.apply_change(
            records,
            old_date=old_date,
            old_reading=old_reading,
            new_date=new_date,
            new_reading=new_reading,
            factor=current.get("factor", factor),
            now=when,
            pending=pending,
        )
        if new_date == old_date:
            if pending is None or pending[0] != old_date or when - pending[2] > bill_log.EDIT_WINDOW:
                pending = (old_date, old_reading, when)
        else:
            pending = None
        current["date"], current["reading"] = new_date, new_reading
    return records
