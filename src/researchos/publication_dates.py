"""Resolve a lookback once, using the date on which research starts."""

import re
import unicodedata
from calendar import monthrange
from datetime import date, timedelta

DateRange = tuple[date, date]

DIGITS = dict(zip("零一二三四五六七八九", range(10), strict=True)) | {"两": 2}
WORDS = dict(
    zip(
        (
            "one",
            "two",
            "three",
            "four",
            "five",
            "six",
            "seven",
            "eight",
            "nine",
            "ten",
            "eleven",
            "twelve",
        ),
        range(1, 13),
        strict=True,
    )
)
CHINESE = re.compile(
    r"(?:最近|过去|近)(?:的)?\s*([0-9]{1,3}|[一二两三四五六七八九十]{1,3})\s*个?\s*(月|周|星期|天|日|年)"
)
ENGLISH = re.compile(
    r"\b(?:last|past|recent)\s+([0-9]{1,3}|" + "|".join(WORDS) + r")\s+(day|week|month|year)s?\b"
)


def count(value: str) -> int:
    if value.isdecimal():
        return int(value)
    if value in WORDS:
        return WORDS[value]
    if "十" in value:
        tens, _, ones = value.partition("十")
        return (DIGITS.get(tens, 0) if tens else 1) * 10 + DIGITS.get(ones, 0)
    return DIGITS.get(value, 0)


def relative_publication_dates(question: str, today: date) -> DateRange | None:
    question = unicodedata.normalize("NFKC", question).casefold()
    if match := CHINESE.search(question):
        quantity, unit = match.groups()
        unit = {
            "月": "month",
            "周": "week",
            "星期": "week",
            "天": "day",
            "日": "day",
            "年": "year",
        }[unit]
    elif match := ENGLISH.search(question):
        quantity, unit = match.groups()
    else:
        return None
    number = count(quantity)
    if number < 1:
        return None
    earliest = date(1800, 1, 1)
    if unit in ("day", "week"):
        start = max(earliest, today - timedelta(days=number * (7 if unit == "week" else 1)))
    else:
        months = number * (12 if unit == "year" else 1)
        year, month_index = divmod(today.year * 12 + today.month - 1 - months, 12)
        month = month_index + 1
        start = (
            earliest
            if year < earliest.year
            else date(year, month, min(today.day, monthrange(year, month)[1]))
        )
    return start, today


def validate_date_range(dates: DateRange) -> None:
    if not date(1800, 1, 1) <= dates[0] <= dates[1] <= date(2100, 12, 31):
        raise ValueError("日期区间需要从早到晚且位于 1800–2100")
