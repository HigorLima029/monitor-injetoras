"""Cliente da API do Auvo (https://api.auvo.com.br/v2), só leitura.

Login com apiKey + apiToken devolve um token de 30 minutos; o cliente renova sozinho
um pouco antes de vencer e também quando a API responde 401.
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

# transporte(method, url, headers, body) -> (status, texto). Trocável nos testes.
Transport = Callable[[str, str, dict, bytes | None], tuple[int, str]]

TOKEN_TTL = 30 * 60
RENEW_BEFORE = 2 * 60
PAGE_MAX = 100


class AuvoError(RuntimeError):
    pass


def _urllib_transport(method: str, url: str, headers: dict, body: bytes | None) -> tuple[int, str]:
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


class AuvoClient:
    def __init__(self, api_key: str, api_token: str, base_url: str = "https://api.auvo.com.br/v2",
                 transport: Transport | None = None, clock: Callable[[], float] = time.time):
        if not api_key or not api_token:
            raise AuvoError("AUVO_API_KEY e AUVO_API_TOKEN precisam estar no .env")
        self._key = api_key
        self._secret = api_token
        self.base_url = base_url.rstrip("/")
        self._send = transport or _urllib_transport
        self._clock = clock
        self._token: str | None = None
        self._expires = 0.0

    # --- autenticação -------------------------------------------------------
    def login(self) -> None:
        body = json.dumps({"apiKey": self._key, "apiToken": self._secret}).encode()
        status, text = self._send("POST", f"{self.base_url}/login",
                                  {"Content-Type": "application/json"}, body)
        data = self._json(status, text, "login")
        token = (data.get("result") or {}).get("accessToken")
        if not token:
            raise AuvoError("login sem accessToken na resposta (confira a chave e o token)")
        self._token = token
        self._expires = self._clock() + TOKEN_TTL

    def _ensure_token(self) -> None:
        if not self._token or self._clock() >= self._expires - RENEW_BEFORE:
            self.login()

    # --- chamadas -----------------------------------------------------------
    def get(self, path: str, params: dict[str, Any] | None = None) -> dict:
        query = urllib.parse.urlencode({k: v for k, v in (params or {}).items() if v is not None})
        url = f"{self.base_url}{path}" + (f"?{query}" if query else "")
        for attempt in (1, 2):
            self._ensure_token()
            status, text = self._send("GET", url, {"Authorization": f"Bearer {self._token}"}, None)
            if status == 401 and attempt == 1:
                self._token = None  # token vencido antes da hora: renova e tenta de novo
                continue
            return self._json(status, text, path)
        raise AuvoError(f"{path}: não autorizado")

    def list_tasks(self, start: str, end: str, page: int = 1, page_size: int = PAGE_MAX,
                   **filters: Any) -> tuple[list[dict], int]:
        """Tarefas entre start e end (yyyy-MM-dd). Devolve (tarefas da página, total)."""
        flt = {"startDate": start, "endDate": end, **filters}
        data = self.get("/tasks", {"paramFilter": json.dumps(flt), "page": page,
                                   "pageSize": min(page_size, PAGE_MAX), "selectfields": ""})
        result = data.get("result") or {}
        items = result.get("entityList") or []
        total = (result.get("pagedSearchReturnData") or {}).get("totalItems", len(items))
        return items, int(total or 0)

    def iter_tasks(self, start: str, end: str, **filters: Any):
        page = 1
        while True:
            items, total = self.list_tasks(start, end, page=page, **filters)
            yield from items
            if not items or page * PAGE_MAX >= total:
                return
            page += 1

    def get_task(self, task_id: int | str) -> dict:
        return (self.get(f"/tasks/{task_id}").get("result")) or {}

    def get_customer(self, customer_id: int | str) -> dict:
        return (self.get(f"/customers/{customer_id}").get("result")) or {}

    @staticmethod
    def _json(status: int, text: str, what: str) -> dict:
        if status >= 400:
            raise AuvoError(f"{what}: HTTP {status} {text[:200]}")
        try:
            return json.loads(text) if text else {}
        except ValueError as e:
            raise AuvoError(f"{what}: resposta não é JSON") from e
