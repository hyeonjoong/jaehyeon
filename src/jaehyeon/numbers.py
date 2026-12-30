"""Numbers in text: reading them, and deciding whether a printed number stands behind a quoted one."""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal
from functools import lru_cache

UNITS = {"천": 10**3, "만": 10**4, "억": 10**8, "조": 10**12}
# Dates, times, version numbers and the digits in file paths and links are not results.
NOT_NUMBERS = re.compile(
    r"(?<![\w/])(?:~|\.{1,2}|\w+:/|[A-Za-z]:)?/(?=[\w.@%+=,~/-]{0,400}[A-Za-z_])[\w.@%+=,~/-]+|(?<![\w./-])[\w.-]+(?:/[\w.-]+)+\.[A-Za-z]\w*"
    r"|\d{4}-\d\d?-\d\d?(T[\d:.]+Z?)?|\d{1,2}:\d\d(:\d\d)?|(?<![\w.])v?\d+\.\d+\.\d+[\w.]*"
)
NUMBER = re.compile(
    r"(?P<sign>(?<![\w.)\]])[-+\u2212])?[$\u20ac\u00a3\u20a9]?(?<![\w.])(?P<whole>\d{1,3}(?:,\d{3})+(?!\d)|\d+)(?P<frac>\.\d+)?(?P<exp>[eE][-+]?\d+)?(?P<unit>\s?%|[천만억조])?(?![A-Za-z_\d]|\.\w)"
)


@dataclass(frozen=True)
class Number:
    text: str
    value: Decimal
    step: Decimal  # worth of the last digit written
    percent: bool
    plain: bool  # a whole number without a unit

    @property
    def telling(self) -> bool:
        """Long enough that finding it in an output is not a coincidence."""
        digits = len(re.sub(r"\D", "", self.text).strip("0"))
        if self.plain:
            return abs(self.value) >= 100 and not 1900 <= self.value <= 2100
        return digits >= 2


@lru_cache(maxsize=8192)
def find(text: str, columns: bool = False) -> tuple[Number, ...]:
    """Numbers as a person writes them. With columns, a comma can also stand between two values, as in a CSV file."""
    if columns:
        return find(text) + find(re.sub(r"(?<=[\d%]),(?=[-+.\d])", " ; ", text)) if re.search(r"\d,[-+.\d]", text) else find(text)
    text = re.sub(r"(?<![\d,.])\d+(?:,\d+)+(?!\d)", lambda m: m[0] if re.fullmatch(r"\d{1,3}(,\d{3})+", m[0]) else "x" * len(m[0]), text)
    out = []
    for m in NUMBER.finditer(NOT_NUMBERS.sub(lambda m: " " * len(m[0]), text)):
        digits = m["whole"].replace(",", "") + (m["frac"] or "")
        exp = int(m["exp"][1:]) if m["exp"] else 0
        if abs(exp) > 400:
            continue
        unit = (m["unit"] or "").strip()
        scale = Decimal(10) ** exp * UNITS.get(unit, 1)
        value = Decimal(digits) * scale
        if m["sign"] in ("-", "\u2212"):
            value = -value
        step = Decimal(10) ** -(len(m["frac"] or ".") - 1) * scale
        out.append(Number(m[0].strip(), value, step, unit == "%", not m["frac"] and not unit and not m["exp"]))
    return tuple(out)


def backs(printed: Number, quoted: Number) -> bool:
    """True when quoted is what a person would write for printed: equal, or rounded, or turned into a percentage."""
    choices = [(printed.value, printed.step)]
    if quoted.percent and not printed.percent:
        choices.append((printed.value * 100, printed.step * 100))
    if quoted.value >= 0 and not quoted.text.startswith("+"):
        choices += [(-value, step) for value, step in choices]  # "fell by 5.2" for -5.2
    for value, step in choices:
        if value == quoted.value:
            return True
        # Half a digit either way, and never from a printed number that is coarser than the quoted one.
        if not quoted.plain and step <= quoted.step and abs(value - quoted.value) <= quoted.step / 2:
            return True
    return False


def shown_in(quoted: Number, text: str) -> bool:
    return any(backs(p, quoted) for p in find(text, columns=True))
