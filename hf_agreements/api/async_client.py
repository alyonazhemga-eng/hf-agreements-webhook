"""
Асинхронные массовые операции с Huntflow API.

Уроки прошлого проекта (huntflow-cli), вшитые сюда:
  - семафор создаётся ВНУТРИ корутины (иначе привязка к чужому event loop);
  - всё идёт через один asyncio.run (run_pipeline) — не плодим loop'ы;
  - URL строится полной строкой f"{BASE_URL}{path}", а не через base_url,
    иначе httpx по RFC 3986 теряет /v2 при ведущем слэше;
  - count в search_by_cursor ≤ 50;
  - 429 на POST /agreement_manual НЕ ретраим — rate limit 1 час на кандидата,
    фиксируем как rate_limited и продолжаем;
  - при падении отдельного кандидата не роняем весь батч;
  - в POST уходит INTEGER agreement_source_id (поле id из справочника),
    НЕ foreign (UUID) — проверено curl'ом: UUID API отвергает с 400.
"""

from __future__ import annotations

import asyncio

import httpx
from rich.console import Console
from rich.progress import (
    BarColumn,
    Progress,
    SpinnerColumn,
    TaskProgressColumn,
    TextColumn,
)

from ..models import BatchResult
from .sync_client import BASE_URL

console = Console()

MAX_CONCURRENT = 5       # глобальный лимит одновременных запросов
PAGE_SIZE = 50           # search_by_cursor допускает до 50
RETRIES = 3              # для GET (пагинация) — ретраи с бэкоффом
RETRY_BASE = 2.0         # секунды, умножается на номер попытки


# ──────────────────────────────────────────────────────────────────────────────
# Низкоуровневые помощники
# ──────────────────────────────────────────────────────────────────────────────

async def _get_with_retry(
    client: httpx.AsyncClient,
    url: str,
    params: dict | None = None,
) -> httpx.Response:
    """GET с ретраями. 429 — пауза с бэкоффом. 4xx (кроме 429) — сразу raise."""
    last_exc: Exception | None = None
    for attempt in range(RETRIES):
        try:
            r = await client.get(url, params=params)
            r.raise_for_status()
            return r
        except httpx.HTTPStatusError as e:
            last_exc = e
            code = e.response.status_code
            if code == 429:
                delay = 8.0 * (attempt + 1)
                console.print(f"[yellow]429 на GET, пауза {delay:.0f}с...[/yellow]")
            elif code >= 500:
                delay = RETRY_BASE * (attempt + 1)
            else:
                raise
            if attempt == RETRIES - 1:
                raise
            await asyncio.sleep(delay)
        except httpx.HTTPError as e:
            last_exc = e
            if attempt == RETRIES - 1:
                raise
            await asyncio.sleep(RETRY_BASE * (attempt + 1))
    assert last_exc is not None
    raise last_exc


async def _post_agreement_once(
    client: httpx.AsyncClient,
    url: str,
    source_id: int,
) -> tuple[bool, str | None]:
    """
    Один POST без ретраев.

    Huntflow ждёт agreement_source_id: INTEGER (поле id из справочника).
    Если передать UUID (поле foreign) — вернёт 400 type_error.integer.
    """
    body = {
        "agreement_source_id": int(source_id),
        "files": [],
        "meta": {},
    }
    try:
        r = await client.post(url, json=body)
        r.raise_for_status()
        return True, None
    except httpx.HTTPStatusError as e:
        code = e.response.status_code
        text = (e.response.text or "")[:200]
        if code == 429:
            return False, f"RATE_LIMIT: {text}"
        return False, f"{code}: {text}"
    except httpx.HTTPError as e:
        return False, f"NETWORK: {e}"


# ──────────────────────────────────────────────────────────────────────────────
# Публичное API модуля
# ──────────────────────────────────────────────────────────────────────────────

async def fetch_applicant_ids_for_vacancy(
    token: str,
    account_id: int,
    vacancy_id: int,
) -> list[dict]:
    """
    Пагинация через /applicants/search_by_cursor?vacancy={id}.
    Возвращает [{id, first_name, last_name, ...}, ...] — сырые items из API.
    """
    headers = {"Authorization": f"Bearer {token}"}
    url = f"{BASE_URL}/accounts/{account_id}/applicants/search_by_cursor"
    out: list[dict] = []
    cursor: str | None = None

    async with httpx.AsyncClient(headers=headers, timeout=30) as client:
        sem = asyncio.Semaphore(MAX_CONCURRENT)   # локальный, не глобальный!
        while True:
            params: dict = {"vacancy": vacancy_id, "count": PAGE_SIZE}
            if cursor:
                params["next_page_cursor"] = cursor

            async with sem:
                r = await _get_with_retry(client, url, params=params)
            data = r.json() or {}
            items = data.get("items") or []
            out.extend(items)

            cursor = data.get("next_page_cursor")
            if not cursor or not items:
                break
            await asyncio.sleep(0.2)   # мягкая пауза, чтобы не собирать 429

    return out


async def set_agreements_batch(
    token: str,
    account_id: int,
    applicant_ids: list[int],
    source_id: int,
) -> dict[int, tuple[bool, str | None]]:
    """
    Параллельно ставит согласие каждому кандидату.
    Возвращает {applicant_id: (ok, error_text)}.
    """
    headers = {"Authorization": f"Bearer {token}"}
    results: dict[int, tuple[bool, str | None]] = {}
    sem = asyncio.Semaphore(MAX_CONCURRENT)

    async with httpx.AsyncClient(headers=headers, timeout=30) as client:
        async def _one(aid: int) -> tuple[int, bool, str | None]:
            url = (
                f"{BASE_URL}/accounts/{account_id}"
                f"/applicants/{aid}/agreement_manual"
            )
            async with sem:
                ok, err = await _post_agreement_once(client, url, source_id)
                return aid, ok, err

        for coro in asyncio.as_completed([_one(a) for a in applicant_ids]):
            aid, ok, err = await coro
            results[aid] = (ok, err)
    return results


async def run_pipeline(
    token: str,
    account_id: int,
    vacancy_id: int,
    source_id: int,
    dry_run: bool,
    console: Console,
) -> tuple[list[dict], BatchResult]:
    """
    Единая точка входа — ОДИН asyncio.run на весь пайплайн.
    Возвращает (applicants_raw, BatchResult).
    При dry_run = True — POST не выполняется, BatchResult пустой.
    """
    # ── Фаза 1: собрать кандидатов вакансии ───────────────────────────────────
    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TaskProgressColumn(),
        console=console,
    ) as progress:
        task = progress.add_task("Сбор кандидатов вакансии...", total=None)
        applicants = await fetch_applicant_ids_for_vacancy(
            token, account_id, vacancy_id
        )
        progress.update(
            task,
            description=f"Найдено кандидатов: {len(applicants)}",
            total=1,
            completed=1,
        )

    console.print(
        f"[cyan]Вакансия {vacancy_id}: найдено {len(applicants)} кандидатов[/cyan]"
    )

    result = BatchResult()
    if dry_run or not applicants:
        return applicants, result

    # ── Фаза 2: POST по каждому кандидату ─────────────────────────────────────
    ids = [int(a["id"]) for a in applicants if a.get("id") is not None]

    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TaskProgressColumn(),
        console=console,
    ) as progress:
        task = progress.add_task("Проставляем согласия...", total=len(ids))
        raw_results = await set_agreements_batch(
            token, account_id, ids, source_id
        )
        progress.update(task, completed=len(ids))

    # ── Фаза 3: разложить по корзинам ─────────────────────────────────────────
    for aid, (ok, err) in raw_results.items():
        if ok:
            result.ok.append(aid)
        elif err and err.startswith("RATE_LIMIT"):
            result.rate_limited.append(aid)
        else:
            result.failed.append((aid, err or "unknown"))

    return applicants, result