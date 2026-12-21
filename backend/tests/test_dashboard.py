"""Relatório de dashboard: uma visão pronta por máquina e período (números, peças por hora,
paradas por motivo e OEE), na página Relatórios e trazida pela Senhora Chen para a conversa."""
import time
from types import SimpleNamespace

import pytest

from app.machines import Machine, MachineStore


@pytest.fixture
def db(tmp_path, monkeypatch, accounts, client_as):
    from app import main
    from app.manager import Fleet
    from app.sources import SimulatedSource

    cfg = SimpleNamespace(
        machines_dir=str(tmp_path / "machines"), poll_seconds=1, full_poll_seconds=60,
        retention_days=7, vnc_control_timeout=300, ads_local_net_id="", imagens_dir=str(tmp_path / "img"))
    store = MachineStore(str(tmp_path / "m.db"))
    abc = accounts.add_client("Plásticos ABC").id
    xyz = accounts.add_client("XYZ").id
    mid = store.add(Machine(None, "JM208 B&R", "demo", "127.0.0.1", client_id=abc)).id
    mx = store.add(Machine(None, "Outra", "demo", "127.0.0.2", client_id=xyz)).id
    fleet = Fleet(store, cfg, source_factory=lambda m: SimulatedSource(seed=2))
    monkeypatch.setattr(main.app.state, "fleet", fleet, raising=False)
    c = client_as("cliente", abc)  # liga o app (e as máquinas) antes de gravar o histórico
    st = fleet.runtime(mid).collector.storage
    now = time.time()
    for i in range(0, 3 * 3600, 10):  # 3 h: 1 peça a cada 20 s
        st.add_samples(now - 3 * 3600 + i, {"ProductionCount": 1000.0 + i // 20})
    st.start_stop(now - 1800, "troca_molde", ended=now - 1500)  # 5 min
    st.start_stop(now - 900, ended=now - 780)  # 2 min, sem motivo
    return SimpleNamespace(c=c, url=f"/api/machines/{mid}/dashboard",
                           mid=mid, mx=mx, abc=abc, accounts=accounts, client_as=client_as, main=main)


def test_dashboard_traz_os_quatro_blocos(db):
    r = db.c.get(db.url + "?hours=24")
    assert r.status_code == 200
    d = r.json()
    assert d["machine"] == "JM208 B&R" and d["hours"] == 24
    k = d["kpis"]
    assert k["pieces"] > 0 and k["stops"] == 2 and k["stopped_min"] == pytest.approx(7, abs=0.2)
    assert d["bucket"] == "hora" and len(d["per_bucket"]) >= 3
    assert sum(b["pieces"] for b in d["per_bucket"]) == k["pieces"]
    motivos = {s["reason"]: s["minutes"] for s in d["stops_by_reason"]}
    assert motivos["Troca de molde"] == pytest.approx(5, abs=0.1) and "Sem motivo" in motivos
    assert d["stops_by_reason"][0]["reason"] == "Troca de molde"  # maior primeiro
    assert set(d["oee"]) == {"oee", "availability", "performance", "quality"}


def test_sete_dias_agrupa_por_dia(db):
    d = db.c.get(db.url + "?hours=168").json()
    assert d["bucket"] == "dia" and len(d["per_bucket"]) <= 8


def test_blocos_respeitam_os_modulos_do_cliente(db):
    db.accounts.update_client(db.abc, modules=["relatorios"])  # sem OEE e sem Paradas
    d = db.c.get(db.url).json()
    assert d["oee"] is None and d["stops_by_reason"] is None
    assert d["kpis"]["pieces"] > 0


def test_precisa_de_relatorios_ou_senhora_chen(db):
    db.accounts.update_client(db.abc, modules=[])
    assert db.c.get(db.url).status_code == 403
    db.accounts.update_client(db.abc, modules=["chen"])
    assert db.c.get(db.url).status_code == 200


def test_cliente_nao_ve_maquina_de_outro(db):
    assert db.c.get(f"/api/machines/{db.mx}/dashboard").status_code == 404


def test_senhora_chen_traz_o_dashboard_para_a_conversa(db):
    m = db.main
    user = db.c.get("/api/me").json()
    u = m._fleet().accounts.get_user(user["id"])
    panels: list = []
    t1, t2 = m._ASK.set((u, m._fleet().store.get(db.mid))), m._PANELS.set(panels)
    try:
        out = m._tool_mostrar_dashboard(horas=24)
    finally:
        m._ASK.reset(t1)
        m._PANELS.reset(t2)
    assert panels == [{"tipo": "dashboard", "machine_id": db.mid, "horas": 24}]
    assert out["pecas"] > 0 and out["maior_motivo_de_parada"]["motivo"] == "Troca de molde"
    assert "mostrado na conversa" in out["aviso"]


def test_senhora_chen_sem_maquina_escolhida(db):
    m = db.main
    t = m._ASK.set(None)
    try:
        assert "erro" in m._tool_mostrar_dashboard(horas=8)
    finally:
        m._ASK.reset(t)
