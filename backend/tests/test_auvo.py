"""Cliente do Auvo com transporte falso (sem rede)."""
import json
import urllib.parse

import pytest

from app.auvo import AuvoClient, AuvoError


class FakeAuvo:
    def __init__(self, total=3):
        self.calls = []
        self.logins = 0
        self.tasks = [{"taskID": i, "taskTypeDescription": "GARANTIA", "orientation": f"o{i}"}
                      for i in range(1, total + 1)]
        self.expire_next = False

    def __call__(self, method, url, headers, body):
        self.calls.append((method, url, headers))
        path = urllib.parse.urlparse(url).path.removeprefix("/v2")
        if path == "/login":
            self.logins += 1
            creds = json.loads(body)
            if creds != {"apiKey": "k", "apiToken": "t"}:
                return 401, "{}"
            return 200, json.dumps({"result": {"accessToken": f"tok{self.logins}"}})
        if headers.get("Authorization") is None:
            return 401, "{}"
        if self.expire_next:
            self.expire_next = False
            return 401, "{}"
        q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        if path == "/tasks":
            page, size = int(q["page"][0]), int(q["pageSize"][0])
            items = self.tasks[(page - 1) * size: page * size]
            return 200, json.dumps({"result": {"entityList": items,
                                               "pagedSearchReturnData": {"totalItems": len(self.tasks)}}})
        if path.startswith("/tasks/"):
            return 200, json.dumps({"result": {"taskID": int(path.split("/")[-1]), "report": "troquei a bomba"}})
        return 404, "nao achei"


def test_login_e_lista_com_filtro():
    fake = FakeAuvo()
    cli = AuvoClient("k", "t", transport=fake)
    items, total = cli.list_tasks("2026-11-01", "2026-12-01", page_size=2)
    assert total == 3 and [t["taskID"] for t in items] == [1, 2]
    url = fake.calls[-1][1]
    flt = json.loads(urllib.parse.parse_qs(urllib.parse.urlparse(url).query)["paramFilter"][0])
    assert flt == {"startDate": "2026-11-01", "endDate": "2026-12-01"}
    assert fake.calls[-1][2]["Authorization"] == "Bearer tok1"


def test_iter_tasks_percorre_paginas(monkeypatch):
    import app.auvo as auvo
    monkeypatch.setattr(auvo, "PAGE_MAX", 2)
    fake = FakeAuvo(total=5)
    cli = AuvoClient("k", "t", transport=fake)
    assert [t["taskID"] for t in cli.iter_tasks("2026-11-01", "2026-12-01")] == [1, 2, 3, 4, 5]


def test_renova_token_quando_vence_pelo_relogio():
    fake = FakeAuvo()
    agora = [1000.0]
    cli = AuvoClient("k", "t", transport=fake, clock=lambda: agora[0])
    cli.get_task(1)
    agora[0] += 29 * 60  # passou de 28 min: renova antes de vencer
    cli.get_task(1)
    assert fake.logins == 2


def test_renova_token_quando_api_responde_401():
    fake = FakeAuvo()
    cli = AuvoClient("k", "t", transport=fake)
    cli.get_task(1)
    fake.expire_next = True
    assert cli.get_task(7)["report"] == "troquei a bomba"
    assert fake.logins == 2


def test_chave_errada_e_vazia():
    with pytest.raises(AuvoError):
        AuvoClient("", "", transport=FakeAuvo())
    with pytest.raises(AuvoError, match="login"):
        AuvoClient("k", "errado", transport=FakeAuvo()).login()


def test_erro_nao_mostra_o_token():
    fake = FakeAuvo()
    cli = AuvoClient("k", "t", transport=fake)
    with pytest.raises(AuvoError) as e:
        cli.get("/nada")
    assert "tok1" not in str(e.value) and "HTTP 404" in str(e.value)
