from datetime import UTC, date, datetime

from common.timeutil import fmt_ist, to_ist


def test_ist_display_and_utc_storage():
    dt = datetime(2026, 11, 24, 4, 0, tzinfo=UTC)
    assert fmt_ist(dt) == "24-11-2026 09:30 IST"
    assert to_ist(dt).utcoffset().total_seconds() == 19800


def test_market_hours_from_calendar_not_hardcoded(calendar):
    open_ = datetime(2026, 11, 24, 4, 0, tzinfo=UTC)   # 09:30 IST Tuesday
    pre = datetime(2026, 11, 24, 3, 30, tzinfo=UTC)    # 09:00 IST
    after = datetime(2026, 11, 24, 10, 1, tzinfo=UTC)  # 15:31 IST
    assert calendar.is_market_open(open_) and not calendar.is_market_open(pre) and not calendar.is_market_open(after)


def test_weekend_and_holiday(calendar):
    assert not calendar.is_trading_day(date(2026, 11, 28))  # Saturday
    assert not calendar.is_trading_day(date(2026, 12, 25))  # configured holiday
    assert calendar.next_trading_day(date(2026, 12, 24)) == date(2026, 12, 28)
    assert calendar.previous_trading_day(date(2026, 12, 28)) == date(2026, 12, 24)


def test_last_completed_session(calendar):
    during = datetime(2026, 11, 24, 6, 0, tzinfo=UTC)  # 11:30 IST Tue (open) -> previous day
    after = datetime(2026, 11, 24, 11, 0, tzinfo=UTC)  # 16:30 IST Tue
    sunday = datetime(2026, 11, 29, 6, 0, tzinfo=UTC)
    assert calendar.last_completed_session(during) == date(2026, 11, 23)
    assert calendar.last_completed_session(after) == date(2026, 11, 24)
    assert calendar.last_completed_session(sunday) == date(2026, 11, 27)
