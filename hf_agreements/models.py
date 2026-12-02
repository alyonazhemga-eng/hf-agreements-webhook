from __future__ import annotations
from dataclasses import dataclass, field


@dataclass(frozen=True)
class AgreementSource:
    """
    Источник согласия.

    id      — integer из Huntflow. Уходит в POST /agreement_manual
              как agreement_source_id (API принимает ТОЛЬКО integer).
    foreign — справочное поле из веба (UUID-строка или slug).
              В POST НЕ уходит, нужно только для сверки с UI.
    """
    id: int
    foreign: str = ""
    name: str = ""


@dataclass(frozen=True)
class Applicant:
    id: int
    first_name: str = ""
    last_name: str = ""

    @property
    def full_name(self) -> str:
        return f"{self.last_name} {self.first_name}".strip() or f"#{self.id}"


@dataclass
class BatchResult:
    ok: list[int] = field(default_factory=list)
    rate_limited: list[int] = field(default_factory=list)
    failed: list[tuple[int, str]] = field(default_factory=list)

    @property
    def total(self) -> int:
        return len(self.ok) + len(self.rate_limited) + len(self.failed)