"""Gráfico livre: a Senhora Chen escolhe variáveis e período e a tela desenha com o histórico real."""
import time
from types import SimpleNamespace

import pytest

from app.machines import Machine, MachineStore

H = 3600


@pytest.fixture
def gx(tmp_path, monkeypatch, accounts, client_as):
    from app import main
    from app.manager import Fleet
    from app.sources import SimulatedSource

    cfg = SimpleNamespace(
        machines_dir=str(tmp_path / "machines"), poll_seconds=1, full_poll_seconds=60,
        retention_days=7, vnc_control_timeout=300, ads_local_net_id="", imagens_dir=str(tmp_path / "img"))
    store = MachineStore(str(tmp_path / "m.db"))
    abc = accounts.add_client("Plásticos ABC").id
    xyz = accounts.add_client("XYZ").id
    mid = store.add(Machine(None, "JM208 CHY", "demo", "127.0.0.1", client_id=abc)).id
    mx = store.add(Machine(None, "Outra", "demo", "127.0.0.2", client_id=xyz)).id
    fleet = Fleet(store, cfg, source_factory=lambda m: SimulatedSource(seed=2))
    monkeypatch.setattr(main.app.state, "fleet", fleet, raising=False)
    c = client_as("cliente", abc)
    st = fleet.runtime(mid).collector.storage
    now = time.time()
    # 48 h de histórico: ontem 1 peça a cada 40 s, hoje 1 a cada 20 s; ciclo 20 s e bico a 220 °C
    count = 1000
    for i in range(0, 48 * H, 20):
        ts = now - 48 * H + i
        if i >= 24 * H or i % 40 == 0:
            count += 1
        st.add_samples(ts, {"ProductionCount": float(count), "CycleMonitor": 20.0, "TempNozzleNow": 220.0})
    return SimpleNamespace(c=c, mid=mid, mx=mx, abc=abc, accounts=accounts, main=main,
                           url=f"/api/machines/{mid}/chart")


def _tool(gx, **kw):
    m = gx.main
    me = gx.c.get("/api/me").json()
    u = m._fleet().accounts.get_user(me["id"])
    panels: list = []
    t1, t2 = m._ASK.set((u, m._fleet().store.get(gx.mid))), m._PANELS.set(panels)
    try:
        return m._tool_mostrar_grafico(**kw), panels
    finally:
        m._ASK.reset(t1)
        m._PANELS.reset(t2)


def test_linha_com_nomes_do_dia_a_dia(gx):
    r = gx.c.get(gx.url, params={"vars": "temperatura do bico,ciclo", "hours": 8})
    assert r.status_code == 200
    d = r.json()
    assert d["kind"] == "line" and d["hours"] == 8
    by = {s["key"]: s for s in d["series"]}
    assert set(by) == {"TempNozzleNow", "CycleMonitor"}
    assert by["TempNozzleNow"]["unit"] == "°C" and by["CycleMonitor"]["unit"] == "s"
    assert len(by["TempNozzleNow"]["points"]) > 50  # o simulador também grava: só confere que veio a série
    assert min(t for t, _ in by["CycleMonitor"]["points"]) >= time.time() - 8 * H - 600


def test_pecas_comparando_com_o_periodo_anterior(gx):
    d = gx.c.get(gx.url, params={"vars": "peças", "hours": 24, "compare": 1}).json()
    assert d["kind"] == "bar" and d["bucket_seconds"] == H
    atual = next(s for s in d["series"] if not s["previous"])
    antes = next(s for s in d["series"] if s["previous"])
    assert sum(v for _, v in atual["points"]) == pytest.approx(24 * 180, rel=0.02)
    assert sum(v for _, v in antes["points"]) == pytest.approx(24 * 90, rel=0.03)
    # o período anterior vem deslocado para ficar sobreposto ao atual
    assert min(t for t, _ in antes["points"]) >= time.time() - 24 * H - H


def test_nao_mistura_barras_e_linhas(gx):
    r = gx.c.get(gx.url, params={"vars": "peças,ciclo"})
    assert r.status_code == 400 and "separados" in r.json()["detail"]


def test_variavel_desconhecida(gx):
    r = gx.c.get(gx.url, params={"vars": "pressão do óleo da lua"})
    assert r.status_code == 400
    out, panels = _tool(gx, variaveis=["pressão do óleo da lua"])
    assert "erro" in out and "Tempo de ciclo" in out["disponiveis"] and panels == []


def test_precisa_de_relatorios_ou_senhora_chen(gx):
    gx.accounts.update_client(gx.abc, modules=[])
    assert gx.c.get(gx.url, params={"vars": "ciclo"}).status_code == 403
    gx.accounts.update_client(gx.abc, modules=["chen"])
    assert gx.c.get(gx.url, params={"vars": "ciclo"}).status_code == 200


def test_cliente_nao_ve_maquina_de_outro(gx):
    assert gx.c.get(f"/api/machines/{gx.mx}/chart", params={"vars": "ciclo"}).status_code == 404


def test_senhora_chen_mostra_o_grafico_na_conversa(gx):
    out, panels = _tool(gx, variaveis=["peças"], horas=24, comparar_periodo_anterior=True)
    assert panels == [{"tipo": "grafico", "machine_id": gx.mid, "horas": 24,
                       "variaveis": ["pecas"], "comparar": True}]
    assert "mostrado na conversa" in out["aviso"]
    s = out["series"][0]
    assert s["variavel"] == "Peças produzidas" and s["total"] > s["total_periodo_anterior"]


def test_senhora_chen_linha_resume_minimo_maximo_e_media(gx):
    out, panels = _tool(gx, variaveis=["bico"], horas=8)
    s = out["series"][0]
    assert s["media"] == pytest.approx(220, abs=3) and s["minimo"] <= s["media"] <= s["maximo"] and s["unidade"] == "°C"
    assert panels[0]["variaveis"] == ["TempNozzleNow"]
