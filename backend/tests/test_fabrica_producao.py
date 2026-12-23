"""Comparar: produção da fábrica ao longo do tempo, empilhada por máquina."""
import time
from datetime import datetime
from types import SimpleNamespace

import pytest

from app.machines import Machine, MachineStore

H = 3600


@pytest.fixture
def fp(tmp_path, monkeypatch, accounts, client_as):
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
    # 3 dias de histórico: ABC 1 faz 1 peça a cada 60 s, ABC 2 a cada 120 s, XYZ 1 a cada 30 s
    for mid, step in ((a1, 60), (a2, 120), (x1, 30)):
        st = fleet.runtime(mid).collector.storage
        n = 0
        for i in range(0, 3 * 24 * H, 60):
            n += 60 // step if step <= 60 else (1 if i % step == 0 else 0)
            st.add_samples(now - 3 * 24 * H + i, {"ProductionCount": float(n)})
    return SimpleNamespace(tec=tec, abc=abc, xyz=xyz, a1=a1, a2=a2, x1=x1, client_as=client_as, store=store, now=now)


def _totals(d):
    out = {m["id"]: 0 for m in d["machines"]}
    for b in d["buckets"]:
        for k, v in b["pieces"].items():
            out[int(k)] += v
    return out


def test_24h_por_hora_empilhado_por_maquina(fp):
    r = fp.tec.get("/api/compare/production?period=24h")
    assert r.status_code == 200
    d = r.json()
    assert d["bucket"] == "hora" and 24 <= len(d["buckets"]) <= 25
    t = _totals(d)
    assert t[fp.a1] == pytest.approx(24 * 60, rel=0.05)
    assert t[fp.a2] == pytest.approx(24 * 30, rel=0.05)
    assert t[fp.x1] == pytest.approx(24 * 120, rel=0.05)
    assert [m["name"] for m in d["machines"]] == ["XYZ 1", "ABC 1", "ABC 2"]  # quem produziu mais primeiro


def test_7_dias_agrupa_por_dia_local(fp):
    d = fp.tec.get("/api/compare/production?period=7d").json()
    assert d["bucket"] == "dia"
    for b in d["buckets"]:
        dt = datetime.fromtimestamp(b["t"])
        assert (dt.hour, dt.minute) == (0, 0)  # começa à meia-noite daqui, não do UTC
    assert len(d["buckets"]) in (7, 8) and sum(1 for b in d["buckets"] if b["pieces"]) in (3, 4)
    assert _totals(d)[fp.a1] == pytest.approx(3 * 24 * 60, rel=0.05)


def test_cliente_ve_so_as_dele_e_equipe_filtra(fp):
    cli = fp.client_as("cliente", fp.abc)
    d = cli.get(f"/api/compare/production?period=24h&client_id={fp.xyz}").json()
    assert sorted(m["name"] for m in d["machines"]) == ["ABC 1", "ABC 2"]
    d = fp.tec.get(f"/api/compare/production?period=24h&client_id={fp.xyz}").json()
    assert [m["name"] for m in d["machines"]] == ["XYZ 1"]


def test_periodo_invalido(fp):
    assert fp.tec.get("/api/compare/production?period=ontem").status_code == 422


def test_bate_com_o_total_do_comparar_mesmo_com_molde_de_2_cavidades(fp):
    from app.molds import Mold
    mold = fp.store.add_mold(Mold(None, "M2", "Molde 2 cav", cavities=2, client_id=fp.abc))
    fp.store.mount_mold(fp.a1, mold.id, now=fp.now - 12 * H)  # só as últimas 12 h com 2 cavidades
    prod = _totals(fp.tec.get("/api/compare/production?period=24h").json())
    comp = {m["id"]: m["pieces"] for m in fp.tec.get("/api/compare?period=24h").json()["machines"]}
    for mid in (fp.a1, fp.a2, fp.x1):
        assert prod[mid] == pytest.approx(comp[mid], abs=2), mid
    assert comp[fp.a1] == pytest.approx(12 * 60 + 12 * 120, rel=0.05)


def test_dias_sem_producao_aparecem_vazios(fp):
    d = fp.tec.get("/api/compare/production?period=30d").json()
    assert len(d["buckets"]) in (30, 31)  # um por dia, mesmo sem peças (eixo do tempo contínuo)
    assert sum(1 for b in d["buckets"] if not b["pieces"]) >= 26
