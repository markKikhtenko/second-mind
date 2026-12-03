from __future__ import annotations

import calendar
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta


class DateResolutionError(ValueError):
    """Raised when a user date expression cannot be resolved without guessing."""


@dataclass(frozen=True, slots=True)
class ResolvedDate:
    expression: str
    due_date: date | None = None
    due_at: datetime | None = None

    def tool_fields(self) -> dict[str, date | datetime | None]:
        return {"due_at": self.due_at, "due_date": self.due_date}


_NUMBER_WORDS = {
    "один": 1,
    "одна": 1,
    "два": 2,
    "две": 2,
    "три": 3,
    "четыре": 4,
    "пять": 5,
    "шесть": 6,
    "семь": 7,
    "восемь": 8,
    "девять": 9,
    "десять": 10,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
}

_MONTHS = {
    "январ": 1,
    "феврал": 2,
    "март": 3,
    "апрел": 4,
    "ма": 5,
    "июн": 6,
    "июл": 7,
    "август": 8,
    "сентябр": 9,
    "октябр": 10,
    "ноябр": 11,
    "декабр": 12,
    "january": 1,
    "february": 2,
    "march": 3,
    "april": 4,
    "may": 5,
    "june": 6,
    "july": 7,
    "august": 8,
    "september": 9,
    "october": 10,
    "november": 11,
    "december": 12,
}

_WEEKDAYS = {
    "понедельник": 0,
    "вторник": 1,
    "сред": 2,
    "четверг": 3,
    "пятниц": 4,
    "суббот": 5,
    "воскресен": 6,
    "monday": 0,
    "tuesday": 1,
    "wednesday": 2,
    "thursday": 3,
    "friday": 4,
    "saturday": 5,
    "sunday": 6,
}


def _number(value: str) -> int:
    normalized = value.casefold().replace("ё", "е")
    if normalized.isdigit():
        return int(normalized)
    if normalized in _NUMBER_WORDS:
        return _NUMBER_WORDS[normalized]
    raise DateResolutionError(f"Не удалось распознать число в выражении даты: {value}")


def _add_months(value: date, months: int) -> date:
    index = value.year * 12 + value.month - 1 + months
    year, month_index = divmod(index, 12)
    month = month_index + 1
    day = min(value.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def _add_years(value: date, years: int) -> date:
    day = min(value.day, calendar.monthrange(value.year + years, value.month)[1])
    return date(value.year + years, value.month, day)


class DateResolver:
    """Resolve calendar expressions deterministically from a fixed local reference."""

    _relative_pattern = re.compile(
        r"(?:через|in)\s+(?:(?P<count>\d+|[a-zа-яё]+)\s+)?"
        r"(?P<unit>д(?:ень|ня|ней)?|недел(?:ю|и|ь)?|месяц(?:а|ев)?|"
        r"год(?:а)?|лет|days?|weeks?|months?|years?)\b",
        re.IGNORECASE,
    )
    _numeric_date_pattern = re.compile(
        r"(?<!\d)(?P<day>\d{1,2})[./-](?P<month>\d{1,2})"
        r"(?:[./-](?P<year>\d{2}|\d{4}))?(?!\d)"
    )
    _iso_date_pattern = re.compile(r"(?<!\d)(?P<year>\d{4})-(?P<month>\d{2})-(?P<day>\d{2})(?!\d)")
    _time_pattern = re.compile(
        r"(?:\b(?:в|at)\s*(?P<prefixed_hour>[01]?\d|2[0-3])"
        r"(?:[:.](?P<prefixed_minute>[0-5]\d))?\b|"
        r"\b(?P<hour>[01]?\d|2[0-3])[:](?P<minute>[0-5]\d)\b)",
        re.IGNORECASE,
    )

    def resolve(
        self,
        expression: str,
        *,
        reference: datetime | date | None = None,
    ) -> ResolvedDate:
        source = expression.strip()
        if not source:
            raise DateResolutionError("Выражение даты не задано")
        normalized = source.casefold().replace("ё", "е")
        if any(word in normalized for word in ("вечером", "утром", "днем", "ночью")):
            raise DateResolutionError("Для части суток требуется точное время")

        if reference is None:
            reference_datetime = datetime.now().astimezone()
        elif isinstance(reference, datetime):
            reference_datetime = reference
        else:
            reference_datetime = datetime.combine(reference, time.min).astimezone()
        if reference_datetime.tzinfo is None or reference_datetime.utcoffset() is None:
            reference_datetime = reference_datetime.astimezone()
        reference_date = reference_datetime.date()

        resolved_date = self._resolve_date(normalized, reference_date)
        resolved_time = self._resolve_time(normalized)
        if resolved_time is None:
            return ResolvedDate(source, due_date=resolved_date)
        return ResolvedDate(
            source,
            due_at=datetime.combine(
                resolved_date,
                resolved_time,
                tzinfo=reference_datetime.tzinfo,
            ),
        )

    def _resolve_date(self, value: str, reference: date) -> date:
        iso = self._iso_date_pattern.search(value)
        if iso:
            return self._validated_date(
                int(iso.group("year")), int(iso.group("month")), int(iso.group("day"))
            )

        relative = self._relative_pattern.search(value)
        if relative:
            count = _number(relative.group("count")) if relative.group("count") else 1
            unit = relative.group("unit").casefold()
            if unit.startswith(("д", "day")):
                return reference + timedelta(days=count)
            if unit.startswith(("нед", "week")):
                return reference + timedelta(weeks=count)
            if unit.startswith(("месяц", "month")):
                return _add_months(reference, count)
            return _add_years(reference, count)

        if re.search(r"\b(послезавтра|day after tomorrow)\b", value):
            return reference + timedelta(days=2)
        if re.search(r"\b(завтра|tomorrow)\b", value):
            return reference + timedelta(days=1)
        if re.search(r"\b(сегодня|today)\b", value):
            return reference

        numeric = self._numeric_date_pattern.search(value)
        if numeric:
            year_text = numeric.group("year")
            year = int(year_text) if year_text else reference.year
            if year_text and len(year_text) == 2:
                year += 2000
            candidate = self._validated_date(
                year, int(numeric.group("month")), int(numeric.group("day"))
            )
            if not year_text and candidate < reference:
                candidate = self._validated_date(
                    reference.year + 1, candidate.month, candidate.day
                )
            return candidate

        named = re.search(
            r"(?<!\d)(?P<day>\d{1,2})\s+(?P<month>[a-zа-я]+)"
            r"(?:\s+(?P<year>\d{4}))?",
            value,
        )
        if named:
            month_name = named.group("month")
            month = next(
                (number for prefix, number in _MONTHS.items() if month_name.startswith(prefix)),
                None,
            )
            if month is not None:
                year_text = named.group("year")
                year = int(year_text) if year_text else reference.year
                candidate = self._validated_date(year, month, int(named.group("day")))
                if not year_text and candidate < reference:
                    candidate = self._validated_date(year + 1, month, candidate.day)
                return candidate

        weekday = next(
            (number for stem, number in _WEEKDAYS.items() if re.search(rf"\b{stem}[a-zа-я]*\b", value)),
            None,
        )
        if weekday is not None:
            days_ahead = (weekday - reference.weekday()) % 7
            # A bare or "nearest" weekday is always the next occurrence. This
            # avoids silently treating an already-started day as a future deadline.
            return reference + timedelta(days=days_ahead or 7)

        raise DateResolutionError(f"Не удалось однозначно определить дату: {value}")

    def _resolve_time(self, value: str) -> time | None:
        match = self._time_pattern.search(value)
        if not match:
            return None
        hour = match.group("prefixed_hour") or match.group("hour")
        minute = match.group("prefixed_minute") or match.group("minute") or "0"
        return time(int(hour), int(minute))

    @staticmethod
    def _validated_date(year: int, month: int, day: int) -> date:
        try:
            return date(year, month, day)
        except ValueError as exc:
            raise DateResolutionError(f"Некорректная календарная дата: {day:02d}.{month:02d}.{year}") from exc
