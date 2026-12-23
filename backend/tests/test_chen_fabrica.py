"""Senhora Chen traz o dashboard da fábrica (produção e paradas de todas as máquinas) para a conversa."""
import time
from types import SimpleNamespace

import pytest

from app.machines import Machine, MachineStore

H = 3600


@pytest.fixture
def cf(tmp_path, monkeypatch, accounts, client_as):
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
    cli = client_as("cliente", abc)
    now = time.time()
    for mid, step in ((a1, 20), (a2, 60), (x1, 10)):
        st = fleet.runtime(mid).collector.storage
        for i in range(0, 6 * H, 20):
            st.add_samples(now - 6 * H + i, {"ProductionCount": float(1000 + i // step)})
    fleet.runtime(a2).collector.storage.start_stop(now - 2 * H, "falha", ended=now - H)
    return SimpleNamespace(main=main, fleet=fleet, cli=cli, abc=abc, a1=a1, a2=a2, x1=x1, accounts=accounts)


def _call(cf, **kw):
    m = cf.main
    me = cf.cli.get("/api/me").json()
    u = cf.fleet.accounts.get_user(me["id"])
    panels: list = []
    t1, t2 = m._ASK.set((u, cf.fleet.store.get(cf.a1))), m._PANELS.set(panels)
    try:
        return m._tool_mostrar_fabrica(**kw), panels
    finally:
        m._ASK.reset(t1)
        m._PANELS.reset(t2)


def test_mostra_o_dashboard_da_fabrica_na_conversa(cf):
    out, panels = _call(cf, periodo="24h")
    assert panels == [{"tipo": "fabrica", "periodo": "24h"}]
    assert "mostrado na conversa" in out["aviso"]
    # só as máquinas do cliente: ABC 1 produziu mais que ABC 2; a XYZ não aparece
    assert [m["maquina"] for m in out["producao_por_maquina"]] == ["ABC 1", "ABC 2"]
    assert out["pecas"] == sum(m["pecas"] for m in out["producao_por_maquina"])
    assert out["maiores_motivos_de_parada"][0]["motivo"] == "Falha / alarme"
    assert out["maiores_motivos_de_parada"][0]["maquina_que_mais_parou"] == "ABC 2"
    assert "XYZ" not in str(out)


def test_periodo_em_palavras(cf):
    _, panels = _call(cf, periodo="semana")
    assert panels[0]["periodo"] == "7d"


def test_sem_o_modulo_comparar_nao_mostra(cf):
    cf.accounts.update_client(cf.abc, modules=["chen"])
    out, panels = _call(cf, periodo="24h")
    assert "erro" in out and panels == []
