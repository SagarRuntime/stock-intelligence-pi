"""NSE/BSE trading calendar. Market hours are NOT hard-coded in jobs; everything asks this class.

Holidays come from ``config/holidays.yaml`` (user maintained from the official exchange circular).
Weekends are always closed. Special sessions (e.g. Muhurat trading) can be listed under
``special_sessions`` with their own open/close time.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

import yaml

from common.timeutil import IST, to_ist, utcnow


@dataclass(frozen=True)
class MarketCalendar:
    holidays: frozenset[date] = field(default_factory=frozenset)
    open_time: time = time(9, 15)
    close_time: time = time(15, 30)
    special_sessions: dict[date, tuple[time, time]] = field(default_factory=dict)

    # ---- construction -------------------------------------------------------------------
    @classmethod
    def from_yaml(cls, path: Path) -> MarketCalendar:
        if not path.exists():
            return cls()
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        hol = frozenset(_d(x["date"] if isinstance(x, dict) else x) for x in data.get("holidays", []))
        spec = {
            _d(s["date"]): (_t(s["open"]), _t(s["close"])) for s in data.get("special_sessions", [])
        }
        return cls(
            holidays=hol,
            open_time=_t(data.get("open", "09:15")),
            close_time=_t(data.get("close", "15:30")),
            special_sessions=spec,
        )

    # ---- queries ------------------------------------------------------------------------
    def is_trading_day(self, d: date) -> bool:
        if d in self.special_sessions:
            return True
        return d.weekday() < 5 and d not in self.holidays

    def session_for(self, d: date) -> tuple[time, time] | None:
        if not self.is_trading_day(d):
            return None
        return self.special_sessions.get(d, (self.open_time, self.close_time))

    def is_market_open(self, now: datetime | None = None) -> bool:
        local = to_ist(now or utcnow())
        sess = self.session_for(local.date())
        return bool(sess and sess[0] <= local.time() < sess[1])

    def next_trading_day(self, d: date) -> date:
        d += timedelta(days=1)
        while not self.is_trading_day(d):
            d += timedelta(days=1)
        return d

    def previous_trading_day(self, d: date) -> date:
        d -= timedelta(days=1)
        while not self.is_trading_day(d):
            d -= timedelta(days=1)
        return d

    def last_completed_session(self, now: datetime | None = None) -> date:
        """Most recent trading date whose session has already closed (IST)."""
        local = to_ist(now or utcnow())
        d = local.date()
        sess = self.session_for(d)
        if sess and local.time() >= sess[1]:
            return d
        return self.previous_trading_day(d)

    def trading_days(self, start: date, end: date) -> list[date]:
        out: list[date] = []
        d = start
        while d <= end:
            if self.is_trading_day(d):
                out.append(d)
            d += timedelta(days=1)
        return out

    def next_open(self, now: datetime | None = None) -> datetime:
        local = to_ist(now or utcnow())
        d = local.date()
        sess = self.session_for(d)
        if not (sess and local.time() < sess[0]):
            d = self.next_trading_day(d)
            sess = self.session_for(d)
        assert sess is not None
        return datetime.combine(d, sess[0], tzinfo=IST).astimezone(UTC)


def _d(v: object) -> date:
    return v if isinstance(v, date) else date.fromisoformat(str(v))


def _t(v: object) -> time:
    return v if isinstance(v, time) else time.fromisoformat(str(v))
