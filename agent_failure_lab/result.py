"""Observable results shared by all the lab scenarios."""

from dataclasses import dataclass
from typing import Literal

Mode = Literal["unsafe", "safe"]
Outcome = dict[str, str | int | bool | None]


@dataclass(frozen=True)
class Result:
    scenario: str
    mode: Mode
    expected: Outcome
    observed: Outcome
    events: tuple[str, ...]

    @property
    def passed(self) -> bool:
        return self.observed == self.expected
