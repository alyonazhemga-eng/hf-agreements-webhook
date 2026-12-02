from __future__ import annotations
import httpx

BASE_URL = "https://api.huntflow.ru/v2"


class HFClient:
    def __init__(self, token: str, timeout: float = 30.0) -> None:
        self._headers = {"Authorization": f"Bearer {token}"}
        self._timeout = timeout

    def _get(self, path: str, params: dict | None = None) -> dict:
        url = f"{BASE_URL}{path}"           # полный URL — не теряем /v2
        r = httpx.get(url, headers=self._headers, params=params, timeout=self._timeout)
        r.raise_for_status()
        return r.json()

    def accounts(self) -> list[dict]:
        return self._get("/accounts").get("items", [])

    def current_account_id(self) -> int:
        accs = self.accounts()
        if not accs:
            raise RuntimeError("Не удалось получить ни одного аккаунта")
        return int(accs[0]["id"])

    def get_vacancy(self, account_id: int, vacancy_id: int) -> dict | None:
        try:
            return self._get(f"/accounts/{account_id}/vacancies/{vacancy_id}")
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 404:
                return None
            raise

    def get_applicant(self, account_id: int, applicant_id: int) -> dict:
        return self._get(f"/accounts/{account_id}/applicants/{applicant_id}")

    def email_accounts(self) -> list[dict]:
        return self._get("/email_accounts")["items"]

    def request_agreement_email(self, account_id: int, applicant_id: int) -> dict:
        url = f"{BASE_URL}/accounts/{account_id}/applicants/{applicant_id}/agreement_email"
        response = httpx.post(url, headers=self._headers, timeout=self._timeout)
        response.raise_for_status()
        return response.json()
