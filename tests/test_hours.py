from datetime import datetime, timezone

from app.hours import from_db_timestamp, is_business_hours, next_opening_phrase


def test_weekday_morning_is_open():
    assert is_business_hours(datetime(2026, 11, 17, 9, 30)) is True  # Tuesday


def test_weekday_evening_is_closed():
    assert is_business_hours(datetime(2026, 11, 17, 19, 0)) is False


def test_weekend_is_closed():
    assert is_business_hours(datetime(2026, 11, 21, 11, 0)) is False  # Saturday


# The server clock is UTC. These would fail on the old code, which compared UTC
# hours against 8-18.


def test_utc_afternoon_is_austin_business_hours():
    # 20:00 UTC Tuesday = 2pm in Austin (CST). Old code: "closed".
    assert is_business_hours(datetime(2026, 11, 17, 20, 0, tzinfo=timezone.utc)) is True


def test_utc_morning_is_before_austin_opens():
    # 13:27 UTC Monday = 7:27am in Austin. Old code: "open".
    assert is_business_hours(from_db_timestamp("2026-11-02 13:27:02")) is False


def test_friday_evening_utc_saturday_is_still_friday_in_austin():
    # 00:30 UTC Saturday = 6:30pm Friday in Austin: closed, but because it's evening.
    assert is_business_hours(datetime(2026, 11, 21, 0, 30, tzinfo=timezone.utc)) is False
    # 23:00 UTC Friday = 5pm Friday in Austin: open.
    assert is_business_hours(datetime(2026, 11, 20, 23, 0, tzinfo=timezone.utc)) is True


def test_daylight_saving_time():
    # July: Austin is UTC-5. 13:30 UTC = 8:30am CDT, open.
    assert is_business_hours(datetime(2026, 7, 14, 13, 30, tzinfo=timezone.utc)) is True


def test_next_opening_phrase():
    assert next_opening_phrase(datetime(2026, 11, 17, 21, 0)) == "tomorrow morning"  # Tue night
    assert next_opening_phrase(datetime(2026, 11, 18, 2, 0)) == "this morning"  # Wed 2am
    assert next_opening_phrase(datetime(2026, 11, 20, 19, 0)) == "Monday morning"  # Fri night
    assert next_opening_phrase(datetime(2026, 11, 21, 11, 0)) == "Monday morning"  # Saturday
