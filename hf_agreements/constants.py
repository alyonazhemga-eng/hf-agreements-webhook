"""
Справочник источников согласия на обработку ПД.

Значения зафиксированы из веб-интерфейса Huntflow:
https://huntflow.ru/app/settings/orgs/positivehr/additional-dictionary-list/manual_agreement_source

При добавлении новой записи в Huntflow — обновить вручную.
Ключ словаря — короткий slug для CLI (--source).
"""

from __future__ import annotations
from .models import AgreementSource

# ── Известные источники согласия ─────────────────────────────────────────────
#
# id      — integer. Именно это значение уходит в POST /agreement_manual
#           как agreement_source_id. API принимает ТОЛЬКО integer
#           (в схеме Swagger это уже было написано, но в вебе в колонке
#           "Foreign" лежит UUID — не путать!).
# foreign — справочное поле (UUID-строка или slug). В POST НЕ уходит.
# name    — человекочитаемое название.
#
AGREEMENT_SOURCES: dict[str, AgreementSource] = {
    "career_site": AgreementSource(
        id=1741128,
        foreign="career_site",
        name="Получено согласие на карьерном сайте",
    ),
    "document_signing": AgreementSource(
        id=1741129,
        foreign="document_signing",
        name="Получено согласие за пределами Хантфлоу",
    ),
    "hands_off": AgreementSource(
        id=1754799,
        foreign="8c59a22a-ecaf-44ed-8ca6-34d05a18b940",
        name="Hands-off",
    ),
}

DEFAULT_SOURCE_SLUG = "hands_off"


def resolve_source(value: str) -> AgreementSource:
    """
    Принимает:
      - slug    ("hands_off")
      - id      ("1754799")
      - foreign ("8c59a22a-ecaf-44ed-8ca6-34d05a18b940")
    Возвращает AgreementSource или кидает ValueError.
    """
    v = value.strip()
    if v in AGREEMENT_SOURCES:
        return AGREEMENT_SOURCES[v]
    for src in AGREEMENT_SOURCES.values():
        if str(src.id) == v or src.foreign == v:
            return src
    raise ValueError(
        f"Источник '{value}' не найден. Доступные: "
        + ", ".join(AGREEMENT_SOURCES.keys())
    )