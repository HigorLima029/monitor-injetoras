"""Comparar: paradas por motivo da fábrica inteira, somando as máquinas."""
import time
from types import SimpleNamespace

import pytest

from app.machines import Machine, MachineStore

H = 3600


@pytest.fixture
def fs(tmp_path, monkeypatch, accounts, client_as):
    from app import main
    from app.manager import Fleet
    from app.sources import SimulatedSource

    cfg = SimpleNamespace(
        machines_dir=str(tmp_path / "machines"), poll_seconds=1, full_poll_seconds=60,
        retention_days=7, vnc_control_timeout=300, ads_local_net_id="", imagens_dir=str(tmp_path / "img"))
    store = MachineStore(str(tmp_path / "m.db"))
    abc = accounts.add_client("ABC").id
    xyz = accounts.add_client("XYZ").id
    a1 = store.add(Machine(None, "ABC 1", "demo", "10.0.0.1", client_id=abc)).id
    a2 = store.add(Machine(None, "ABC 2", "demo", "10.0.0.2", client_id=abc)).id
    x1 = store.add(Machine(None, "XYZ 1", "demo", "10.0.0.3", client_id=xyz)).id
    fleet = Fleet(store, cfg, source_factory=lambda m: SimulatedSource(seed=2))
    monkeypatch.setattr(main.app.state, "fleet", fleet, raising=False)
    tec = client_as("tecnico")
    now = time.time()
    st = {mid: fleet.runtime(mid).collector.storage for mid in (a1, a2, x1)}
    st[a1].start_stop(now - 5 * H, "intervalo", ended=now - 5 * H + 1800)         # 30 min (planejada)
    st[a1].start_stop(now - 3 * H, "falha", ended=now - 3 * H + 600)               # 10 min
    st[a2].start_stop(now - 2 * H, "falha", ended=now - 2 * H + 1200)              # 20 min
    st[a2].start_stop(now - 25 * H, "falha", ended=now - 23 * H)                   # 2 h, só 1 h dentro de 24 h
    st[x1].start_stop(now - 4 * H, None, ended=now - 4 * H + 900)                  # 15 min sem motivo
    st[x1].start_stop(now - 10 * H, "sem_comunicacao", ended=now - 6 * H)          # 4 h sem comunicação
    return SimpleNamespace(tec=tec, abc=abc, xyz=xyz, a1=a1, a2=a2, x1=x1, client_as=client_as)


def _by_label(d):
    return {r["label"]: r for r in d["reasons"]}


def test_soma_as_maquinas_por_motivo(fs):
    d = fs.tec.get("/api/compare/stops?period=24h").json()
    r = _by_label(d)
    # o simulador também pode registrar paradas: confere só os motivos do teste
    assert r["Falha / alarme"]["minutes"] == pytest.approx(10 + 20 + 60, abs=0.5)
    assert r["Falha / alarme"]["by_machine"][str(fs.a2)] == pytest.approx(80, abs=0.5)
    assert r["Falha / alarme"]["count"] >= 3
    assert r["Intervalo / refeição"]["minutes"] == pytest.approx(30, abs=0.5) and r["Intervalo / refeição"]["planned"]
    assert r["Sem motivo"]["minutes"] >= 15
    labels = [x["label"] for x in d["reasons"]]
    assert labels.index("Falha / alarme") < labels.index("Intervalo / refeição")  # maior primeiro


def test_sem_comunicacao_fica_fora_do_grafico(fs):
    d = fs.tec.get("/api/compare/stops?period=24h").json()
    assert "Sem comunicação" not in _by_label(d)
    assert d["no_comm_minutes"] >= 240 - 0.5


def test_cliente_ve_so_as_dele(fs):
    cli = fs.client_as("cliente", fs.abc)
    d = cli.get(f"/api/compare/stops?period=24h&client_id={fs.xyz}").json()
    assert {m["name"] for m in d["machines"]} <= {"ABC 1", "ABC 2"}
    assert d["no_comm_minutes"] == pytest.approx(0, abs=0.5)  # as 4 h sem comunicação são da XYZ


def test_periodo_invalido(fs):
    assert fs.tec.get("/api/compare/stops?period=ontem").status_code == 422
