"""
Авторизация в Huntflow.

Токен хранится в macOS Keychain:
  сервис — "hf_agreements"
  ключ   — "api_token"

Публичный API модуля:
  get_token()          — вернуть токен (из Keychain или запросить у пользователя)
  clear_token()        — удалить токен из Keychain
  validate_token(tok)  — проверить токен через GET /v2/accounts, вернуть bool
  _validate_or_exit()  — то же, но с выходом из процесса при невалидном токене
"""

from __future__ import annotations

import sys

import httpx
import keyring
from rich.console import Console
from rich.panel import Panel
from rich.prompt import Prompt

BASE_URL = "https://api.huntflow.ru/v2"
_SERVICE = "hf_agreements"
_KEY = "api_token"

console = Console()


# ── public ───────────────────────────────────────────────────────────────────

def get_token() -> str:
    """Вернуть токен из Keychain или запросить у пользователя и сохранить."""
    token = keyring.get_password(_SERVICE, _KEY)
    if token:
        return token
    return _prompt_and_save()


def clear_token() -> None:
    """Удалить сохранённый токен из Keychain."""
    try:
        keyring.delete_password(_SERVICE, _KEY)
        console.print("[green]✓ Токен удалён из Keychain[/green]")
    except keyring.errors.PasswordDeleteError:
        console.print("[yellow]Токен не найден[/yellow]")


def validate_token(token: str) -> bool:
    """Проверить токен через GET /v2/accounts. True — валиден."""
    try:
        r = httpx.get(
            f"{BASE_URL}/accounts",
            headers={"Authorization": f"Bearer {token}"},
            timeout=15,
        )
        r.raise_for_status()
        return True
    except httpx.HTTPStatusError as e:
        if e.response.status_code == 401:
            return False
        # 5xx, 403 и прочее — не «невалидный токен», а другая проблема
        raise
    except httpx.HTTPError:
        # сети нет — токен не виноват
        return True


# ── internal ─────────────────────────────────────────────────────────────────

def _prompt_and_save() -> str:
    console.print(Panel(
        "[bold]Авторизация в Huntflow[/bold]\n\n"
        "Токен: Настройки → Интеграции → API\n"
        "[dim]Будет сохранён в macOS Keychain[/dim]",
        title="🔐 Авторизация",
        border_style="blue",
    ))
    token = Prompt.ask("API токен", password=True).strip()
    if not token:
        console.print("[red]✗ Пустой токен — выходим[/red]")
        sys.exit(1)
    _validate_or_exit(token)
    keyring.set_password(_SERVICE, _KEY, token)
    console.print("[green]✓ Токен сохранён в Keychain[/green]")
    return token


def _validate_or_exit(token: str) -> None:
    """Проверить токен и выйти из процесса, если он невалиден (401)."""
    try:
        r = httpx.get(
            f"{BASE_URL}/accounts",
            headers={"Authorization": f"Bearer {token}"},
            timeout=15,
        )
        r.raise_for_status()
    except httpx.HTTPStatusError as e:
        if e.response.status_code == 401:
            console.print("[red]✗ Неверный токен[/red]")
            sys.exit(1)
        raise