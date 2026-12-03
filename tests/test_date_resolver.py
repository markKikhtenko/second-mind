from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from second_mind.date_resolver import DateResolutionError, DateResolver

MSK = timezone(timedelta(hours=3))


@pytest.mark.parametrize(
    ("reference", "expression", "expected"),
    [
        (datetime(2026, 12, 2, 12, tzinfo=MSK), "ближайший понедельник", date(2026, 12, 7)),
        (datetime(2026, 12, 7, 9, tzinfo=MSK), "в понедельник", date(2026, 12, 14)),
        (datetime(2026, 1, 30, 12, tzinfo=MSK), "через два дня", date(2026, 2, 1)),
        (datetime(2026, 12, 31, 12, tzinfo=MSK), "завтра", date(2027, 1, 1)),
        (datetime(2027, 1, 31, 12, tzinfo=MSK), "через месяц", date(2027, 2, 28)),
        (datetime(2028, 2, 29, 12, tzinfo=MSK), "через год", date(2029, 2, 28)),
        (datetime(2026, 12, 2, 12, tzinfo=MSK), "5 января", date(2027, 1, 5)),
    ],
)
def test_date_resolver_relative_weekday_and_calendar_boundaries(
    reference: datetime, expression: str, expected: date
) -> None:
    result = DateResolver().resolve(expression, reference=reference)

    assert result.due_date == expected
    assert result.due_at is None


def test_date_resolver_preserves_explicit_time_and_timezone() -> None:
    result = DateResolver().resolve(
        "завтра в 10:30", reference=datetime(2026, 12, 31, 20, tzinfo=MSK)
    )

    assert result.due_date is None
    assert result.due_at == datetime(2027, 1, 1, 10, 30, tzinfo=MSK)


def test_date_resolver_rejects_ambiguous_time_of_day() -> None:
    with pytest.raises(DateResolutionError, match="точное время"):
        DateResolver().resolve(
            "в ближайший понедельник вечером",
            reference=datetime(2026, 12, 2, 12, tzinfo=MSK),
        )
