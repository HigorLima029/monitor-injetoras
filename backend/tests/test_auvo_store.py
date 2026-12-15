"""Tarefas do Auvo no Monitor: sincronização, filtros, rotas e exportação."""
import io
from datetime import date
from types import SimpleNamespace

import pytest

from app.auvo_store import AuvoStore, AuvoSync, from_api

def _task(i, day, **kw):
    t = {"taskID": i, "creationDate": f"2026-11-{day:02d}T08:00:00", "taskDate": f"2026-11-{day:02d}T09:00:00",
         "taskTypeDescription": "GARANTIA", "userToName": "Gustavo", "customerId": 10,
         "customerDescription": "TRAUEN PLASTICOS", "orientation": "ATENDIMENTO EM GARANTIA",
         "report": f"Relato {i}: troquei a bomba", "pendency": "", "finished": True}
    t.update(kw)
    return t


class FakeClient:
    def __init__(self, tasks):
        self.tasks, self.calls, self.fail = tasks, [], None

    def iter_tasks(self, start, end):
        self.calls.append((start, end))
        if self.fail:
            raise RuntimeError(self.fail)
        return iter([t for t in self.tasks if start <= t["taskDate"][:10] <= end])


@pytest.fixture
def store(tmp_path):
    s = AuvoStore(str(tmp_path / "auvo.db"))
    yield s
    s.close()


def test_from_api_tipo_vazio_vira_sem_tipo():
    r = from_api(_task(1, 5, taskTypeDescription="", report=None))
    assert r["task_type"] == "Sem tipo" and r["report"] == "" and r["task_id"] == 1


def test_primeira_vez_busca_backfill_depois_so_recentes(store):
    cli = FakeClient([_task(1, 5), _task(2, 20)])
    sync = AuvoSync(cli, store, backfill_days=90, recent_days=7, today=lambda: date(2026, 11, 25))
    assert sync.run()["tasks"] == 2
    assert cli.calls[-1] == ("2026-08-27", "2026-11-26")
    sync.run()
    assert cli.calls[-1] == ("2026-11-18", "2026-11-26")


def test_atualiza_relato_sem_duplicar(store):
    cli = FakeClient([_task(1, 5, report="")])
    sync = AuvoSync(cli, store, today=lambda: date(2026, 11, 25))
    sync.run()
    cli.tasks = [_task(1, 5, report="Agora com relato")]
    sync.run(days=30)
    rows = store.query("2026-11-01", "2026-11-30")
    assert len(rows) == 1 and rows[0]["report"] == "Agora com relato"


def test_falha_fica_registrada_e_nao_derruba(store):
    cli = FakeClient([])
    cli.fail = "HTTP 401"
    sync = AuvoSync(cli, store, today=lambda: date(2026, 11, 25))
    out = sync.run()
    assert out["ok"] is False and sync.status()["last_error"] == "HTTP 401"


def test_filtros_e_opcoes(store):
    store.upsert([from_api(_task(1, 5)), from_api(_task(2, 6, userToName="Vagner", customerDescription="THS")),
                  from_api(_task(3, 7, taskTypeDescription="START-UP", report="nivelamento JM 328"))])
    assert [r["task_id"] for r in store.query("2026-11-01", "2026-11-30")] == [3, 2, 1]
    assert [r["task_id"] for r in store.query("2026-11-06", "2026-11-06")] == [2]
    assert [r["task_id"] for r in store.query("2026-11-01", "2026-11-30", responsible="Vagner")] == [2]
    assert [r["task_id"] for r in store.query("2026-11-01", "2026-11-30", text="JM 328")] == [3]
    assert store.options("2026-11-01", "2026-11-30")["task_type"] == ["GARANTIA", "START-UP"]


@pytest.fixture
def client(tmp_path, monkeypatch, accounts, client_as):
    """Conta mãe logada; a integração usa um Auvo falso."""
    from app import main
    from app.machines import MachineStore
    from app.manager import Fleet

    cfg = SimpleNamespace(machines_dir=str(tmp_path / "m"), poll_seconds=1, full_poll_seconds=60,
                          retention_days=7, vnc_control_timeout=300, ads_local_net_id="")
    monkeypatch.setattr(main.app.state, "fleet", Fleet(MachineStore(str(tmp_path / "c.db")), cfg), raising=False)
    st = AuvoStore(str(tmp_path / "auvo.db"))
    monkeypatch.setattr(main.app.state, "auvo", AuvoSync(FakeClient([_task(1, 5), _task(2, 6, report="=SOMA(A1)")]), st,
                                                         today=lambda: date(2026, 11, 25)), raising=False)
    c = client_as("mae")
    c.extra = client_as
    yield c
    st.close()


def test_rotas(client):
    assert client.post("/api/auvo/sync", params={"days": 60}).json()["tasks"] == 2
    st = client.get("/api/auvo/status").json()
    assert st["enabled"] and st["tasks"] == 2 and st["last_sync"]
    data = client.get("/api/auvo/tasks", params={"start": "2026-11-01", "end": "2026-11-30"}).json()
    assert [t["task_id"] for t in data["tasks"]] == [2, 1] and data["options"]["responsible"] == ["Gustavo"]
    assert client.get("/api/auvo/tasks", params={"start": "2026-11-30", "end": "2026-11-01"}).status_code == 422


def test_exporta_excel_e_csv_protegendo_formula(client):
    from openpyxl import load_workbook
    client.post("/api/auvo/sync", params={"days": 60})
    q = {"start": "2026-11-01", "end": "2026-11-30"}
    r = client.get("/api/auvo/export", params={**q, "format": "xlsx"})
    ws = load_workbook(io.BytesIO(r.content)).active
    assert ws.title == "Tarefas Auvo" and ws["H1"].value == "Relato"
    assert ws["H2"].value == "'=SOMA(A1)" and ws["C2"].value == "2026-11-06 09:00"
    csv = client.get("/api/auvo/export", params={**q, "format": "csv"}).content.decode("utf-8-sig")
    assert csv.splitlines()[0].startswith("Código;Data cadastro tarefa;Data;Tipo da tarefa")


def test_so_a_equipe(client, accounts):
    tec = client.extra("tecnico")
    assert tec.get("/api/auvo/status").status_code == 200
    cid = accounts.add_client("ABC").id
    cli = client.extra("cliente", cid)
    for r in (cli.get("/api/auvo/status"), cli.post("/api/auvo/sync"), cli.get("/api/auvo/tasks"),
              cli.get("/api/auvo/export")):
        assert r.status_code == 403


def test_desligado_sem_chave(client, monkeypatch):
    from app import main
    monkeypatch.setattr(main.app.state, "auvo", None)
    assert client.get("/api/auvo/status").json()["enabled"] is False
    assert client.get("/api/auvo/tasks").status_code == 503


def test_excel_aceita_texto_com_caractere_de_controle():
    from openpyxl import load_workbook
    from app import reports
    t = reports.Table("auvo", ["Relato"], [["linha1\x0blinha2\x00"], ["x" * 40000]], title="Tarefas Auvo")
    ws = load_workbook(io.BytesIO(reports.to_xlsx([t]))).active
    assert ws["A2"].value == "linha1 linha2 " and len(ws["A3"].value) == reports.XLSX_MAX_CELL + 1
