"""API pública (v1), passo 2: os dados de cada máquina. Mesmo isolamento do passo 1: máquina
fora da chave = 404; módulo fora da chave (ou que o cliente perdeu) = 403; só campos públicos."""
import time
from types import SimpleNamespace

import pytest

from app import main
from app.machines import Machine, MachineStore
from tests.conftest import HttpsClient

H = 3600


@pytest.fixture
def d(tmp_path, monkeypatch, accounts, client_as):
    from app.manager import Fleet
    from app.orders import Order
    from app.sources import SimulatedSource
    cfg = SimpleNamespace(machines_dir=str(tmp_path / "machines"), poll_seconds=1, full_poll_seconds=60,
                          retention_days=7, vnc_control_timeout=300, ads_local_net_id="")
    store = MachineStore(str(tmp_path / "m.db"))
    abc = accounts.add_client("ABC", modules=("oee", "paradas", "ordens")).id
    xyz = accounts.add_client("XYZ", modules=("oee",)).id
    a1 = store.add(Machine(None, "ABC 1", "demo", "10.0.0.1", client_id=abc)).id
    a2 = store.add(Machine(None, "ABC 2", "demo", "10.0.0.2", client_id=abc)).id
    x1 = store.add(Machine(None, "XYZ 1", "demo", "10.0.0.3", client_id=xyz)).id
    store.add_order(Order(None, "OP-1", "Tampa", 1000, a1, notes="nota interna"))
    store.add_order(Order(None, "OP-9", "Pote", 500, x1))
    fleet = Fleet(store, cfg, source_factory=lambda m: SimulatedSource(seed=2))
    monkeypatch.setattr(main.app.state, "fleet", fleet, raising=False)
    from app import api_v1
    api_v1._hits.clear()
    mae = client_as("mae")
    now = time.time()
    st = fleet.runtime(a1).collector.storage
    for i in range(0, 6 * H, 20):
        st.add_samples(now - 6 * H + i, {"ProductionCount": float(1000 + i // 20), "CycleMonitor": 20.0})
    st.start_stop(now - 3 * H, "falha", ended=now - 3 * H + 600)
    raw = HttpsClient()
    raw.portal = mae.portal

    def key(**body):
        body = {"name": "k", "client_id": abc, "machines": "all", "modules": [], **body}
        r = mae.post("/api/api-keys", json=body)
        assert r.status_code == 201, r.text
        return {"Authorization": f"Bearer {r.json()['key']}"}

    return SimpleNamespace(raw=raw, key=key, abc=abc, a1=a1, a2=a2, x1=x1, accounts=accounts)


def test_ao_vivo(d):
    h = d.key()
    r = d.raw.get(f"/api/v1/machines/{d.a1}/live", headers=h)
    assert r.status_code == 200
    j = r.json()
    assert set(j) == {"id", "name", "online", "state", "active_alarms", "cycle_time_s", "counter", "temperatures"}
    assert all(set(t) == {"zone", "actual_c", "setpoint_c"} for t in j["temperatures"])


def test_producao_por_hora_e_por_dia(d):
    h = d.key()
    j = d.raw.get(f"/api/v1/machines/{d.a1}/production?hours=24", headers=h).json()
    assert j["bucket"] == "hour" and j["pieces"] == pytest.approx(6 * 180, rel=0.05)
    assert sum(b["pieces"] for b in j["buckets"]) == j["pieces"]
    assert all(set(b) == {"start", "pieces"} for b in j["buckets"])
    j = d.raw.get(f"/api/v1/machines/{d.a1}/production?hours=168", headers=h).json()
    assert j["bucket"] == "day" and j["pieces"] == pytest.approx(6 * 180, rel=0.05)
    assert d.raw.get(f"/api/v1/machines/{d.a1}/production?hours=9999", headers=h).status_code == 422


def test_alarmes(d):
    j = d.raw.get(f"/api/v1/machines/{d.a1}/alarms?hours=24", headers=d.key()).json()
    assert set(j) == {"active", "events"}


def test_paradas_so_com_o_modulo_na_chave(d):
    assert d.raw.get(f"/api/v1/machines/{d.a1}/stops", headers=d.key()).status_code == 403
    j = d.raw.get(f"/api/v1/machines/{d.a1}/stops?hours=24", headers=d.key(modules=["paradas"])).json()
    s = [x for x in j["stops"] if x["reason"] == "Falha / alarme"]
    assert s and set(s[0]) == {"start", "end", "minutes", "reason", "planned"} and s[0]["minutes"] == pytest.approx(10, abs=0.2)


def test_oee_so_com_o_modulo_na_chave(d):
    assert d.raw.get(f"/api/v1/machines/{d.a1}/oee", headers=d.key()).status_code == 403
    j = d.raw.get(f"/api/v1/machines/{d.a1}/oee?hours=24", headers=d.key(modules=["oee"])).json()
    assert set(j) == {"hours", "oee", "availability", "performance", "quality", "pieces", "bad"}


def test_ordens_so_das_maquinas_da_chave_sem_notas(d):
    assert d.raw.get("/api/v1/orders", headers=d.key()).status_code == 403
    j = d.raw.get("/api/v1/orders", headers=d.key(modules=["ordens"])).json()
    assert [o["code"] for o in j["orders"]] == ["OP-1"]  # a OP-9 é da XYZ
    assert set(j["orders"][0]) == {"id", "code", "product", "machine_id", "machine_name", "planned", "produced",
                                   "status", "due", "started_at", "finished_at"}
    assert "nota interna" not in str(j)
    only_a2 = d.key(machines=[d.a2], modules=["ordens"])
    assert d.raw.get("/api/v1/orders", headers=only_a2).json()["orders"] == []


def test_maquina_fora_da_chave_e_404(d):
    only_a2 = d.key(machines=[d.a2], modules=["oee", "paradas"])
    for path in ("live", "production", "alarms", "stops", "oee"):
        assert d.raw.get(f"/api/v1/machines/{d.a1}/{path}", headers=only_a2).status_code == 404, path
        assert d.raw.get(f"/api/v1/machines/{d.x1}/{path}", headers=only_a2).status_code == 404, path
        assert d.raw.get(f"/api/v1/machines/999/{path}", headers=only_a2).status_code == 404, path


def test_cliente_perde_o_modulo_e_a_chave_perde_junto(d):
    h = d.key(modules=["oee"])
    assert d.raw.get(f"/api/v1/machines/{d.a1}/oee", headers=h).status_code == 200
    d.accounts.update_client(d.abc, modules=["paradas"])
    assert d.raw.get(f"/api/v1/machines/{d.a1}/oee", headers=h).status_code == 403


def test_offline_nao_mostra_leitura_velha_como_se_fosse_de_agora(d, monkeypatch):
    """Alarme aberto na última leitura fica no banco até a máquina voltar: offline, a API responde
    null (não se sabe), nunca "N alarmes ativos agora"."""
    from app.tags import ALARM_PREFIX
    fleet = main.app.state.fleet
    c = fleet.runtime(d.a1).collector
    c.active_alarms = {ALARM_PREFIX + "001"}
    real = fleet.status_of
    state = {"online": False}
    monkeypatch.setattr(fleet, "status_of", lambda i: {**real(i), "online": state["online"], "active_alarms": 1})
    h = d.key()

    def one():
        return next(m for m in d.raw.get("/api/v1/machines", headers=h).json()["machines"] if m["id"] == d.a1)

    base = f"/api/v1/machines/{d.a1}"
    assert one()["active_alarms"] is None
    live = d.raw.get(base + "/live", headers=h).json()
    assert live["active_alarms"] is None and live["cycle_time_s"] is None and live["counter"] is None
    assert live["temperatures"] == []
    assert d.raw.get(base + "/alarms", headers=h).json()["active"] is None
    state["online"] = True
    assert one()["active_alarms"] == 1
    assert len(d.raw.get(base + "/alarms", headers=h).json()["active"]) == 1


def test_datas_em_iso_com_fuso(d):
    """Datas legíveis e sem ambiguidade: 2026-12-21T00:00:00-03:00 (nunca Unix)."""
    import re
    from datetime import datetime
    iso = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d$")
    h = d.key(modules=["paradas", "ordens"])
    now = time.time()
    st = main.app.state.fleet.runtime(d.a1).collector.storage
    st._conn.execute("INSERT INTO alarm_events(tag, started, ended) VALUES (?,?,?)", ("x", now - 600.7, now - 300.2))
    base = f"/api/v1/machines/{d.a1}"
    prod = d.raw.get(base + "/production?hours=168", headers=h).json()["buckets"]
    assert all(iso.match(b["start"]) and "T00:00:00" in b["start"] for b in prod)  # dia local
    stop = next(s for s in d.raw.get(base + "/stops", headers=h).json()["stops"] if s["reason"] == "Falha / alarme")
    assert iso.match(stop["start"]) and iso.match(stop["end"])
    assert datetime.fromisoformat(stop["start"]).timestamp() == pytest.approx(now - 3 * H, abs=30)
    ev = next(e for e in d.raw.get(base + "/alarms", headers=h).json()["events"] if e["end"])
    assert iso.match(ev["start"]) and iso.match(ev["end"])
    o = d.raw.get("/api/v1/orders", headers=h).json()["orders"][0]
    assert o["due"] is None and o["started_at"] is None
    spec = d.raw.get("/api/v1/openapi.json").json()["components"]["schemas"]
    assert spec["Bucket"]["properties"]["start"]["format"] == "date-time"
