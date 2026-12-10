"""Frota do demo: 5 injetoras simuladas, histórico de 7 dias e comparação entre elas."""
import asyncio
import json
import time
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from app import compare as compare_calc
from app import main
from app.demo_seed import DEMO_FLEET, profile_for
from app.machines import MachineStore, seed_from_settings
from app.manager import MachineManager


def _settings(tmp_path, simulate=True):
    return SimpleNamespace(
        opcua_url="opc.tcp://127.0.0.1:4840", simulate=simulate, machine_name=DEMO_FLEET[0].name,
        profile="chy", namespace=1, db_path=str(tmp_path / "demo.db"), vnc_host="", vnc_enabled=None,
        vnc_port=5900, machines_dir=str(tmp_path / "machines"), poll_seconds=0.05, full_poll_seconds=0.2,
        retention_days=30, vnc_tcp_port=0, vnc_tcp_bind="127.0.0.1", vnc_control_timeout=300,
        vnc_audit_path=None, ads_local_net_id="")


@pytest.fixture(scope="module")
def frota(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("frota")
    store = MachineStore(str(tmp / "cfg.db"))
    seed_from_settings(store, _settings(tmp), str(tmp / "machines"))
    return tmp, store


def test_frota_criada_com_historico_molde_e_ordem(frota):
    tmp, store = frota
    machines = store.list()
    assert [m.name for m in machines] == [p.name for p in DEMO_FLEET]
    assert all(m.kind == "demo" for m in machines)
    for m in machines:
        assert (tmp / "machines" / f"{m.id}.db").exists()
        assert store.mounted_mold(m.id)["std_cycle"] == profile_for(m.name).std_cycle
    running = [o for o in store.list_orders(None) if o.status == "andamento"]
    assert len(running) == len(DEMO_FLEET)


def test_comparacao_conta_a_historia_de_cada_maquina(frota):
    tmp, store = frota
    mgr = SimpleNamespace(store=store, settings=SimpleNamespace(machines_dir=str(tmp / "machines")),
                          storage_of=lambda _id: None)
    data = compare_calc.compare(mgr, "7d")
    by = {r["name"]: r for r in data["machines"]}
    assert len(by) == 5 and data["label"] == "Últimos 7 dias"
    jm228, speed, spark, jm458 = (by["JM228 MK6 B&R"], by["SPEED 208"], by["SPARK EH 168 Inovance"],
                                  by["JM458 MK6 PRO"])
    best = max(data["machines"], key=lambda r: r["oee"])
    worst = min(data["machines"], key=lambda r: r["oee"])
    assert best["name"] == "JM228 MK6 B&R" and worst["name"] == "SPARK EH 168 Inovance"
    assert speed["quality"] == min(r["quality"] for r in data["machines"])          # refugo alto
    assert spark["availability"] == min(r["availability"] for r in data["machines"])  # muitas paradas
    assert jm458["performance"] == min(r["performance"] for r in data["machines"])   # ciclo lento
    for r in data["machines"]:
        assert 0.4 < r["oee"] < 0.95 and r["performance"] <= 1.05  # números plausíveis
        assert r["coverage"] > 0.95 and r["pieces"] > 0 and r["top_stop"] is not None
    assert spark["top_stop"]["reason"] in {"Falta de material", "Falha / alarme", "Troca de molde", "Falta de operador"}
    resumo = compare_calc.ranking_summary(data)
    assert resumo["ranking_oee"][0] == "JM228 MK6 B&R" and resumo["ranking_oee"][-1] == "SPARK EH 168 Inovance"
    assert len(json.dumps(resumo)) < 6000  # cabe na resposta da ferramenta da IA
    with pytest.raises(ValueError):
        compare_calc.compare(mgr, "ontem")


def test_cobertura_baixa_gera_aviso(frota):
    tmp, store = frota
    mgr = SimpleNamespace(store=store, settings=SimpleNamespace(machines_dir=str(tmp / "machines")),
                          storage_of=lambda _id: None)
    data = compare_calc.compare(mgr, "30d")  # o demo só tem 7 dias
    assert all(r["coverage"] < 0.3 and "compare com cuidado" in r["warnings"][0] for r in data["machines"])


def test_simuladas_continuam_em_segundo_plano(tmp_path):
    store = MachineStore(str(tmp_path / "cfg.db"))
    settings = _settings(tmp_path)
    seed_from_settings(store, settings, settings.machines_dir)
    ids = [m.id for m in store.list()]

    async def run():
        mgr = MachineManager(store, settings)
        await mgr.activate(ids[0], at_startup=True)
        try:
            assert set(mgr._demo_bg) == set(ids[1:])
            await asyncio.sleep(0.3)
            st = mgr.status_of(ids[2])
            assert st["online"] is True and st["state"] in ("produzindo", "parada", "alarme")
            # o simulado continua do contador do histórico (não volta para 1200)
            assert mgr._demo_bg[ids[2]].source.count > 10000
            # abrir outra máquina: ela sai do segundo plano e a anterior entra
            await mgr.activate(ids[2])
            assert ids[2] not in mgr._demo_bg and ids[0] in mgr._demo_bg
            assert mgr.storage_of(ids[2]) is mgr.collector.storage
            assert mgr.storage_of(ids[0]) is mgr._demo_bg[ids[0]].storage
        finally:
            await mgr.stop()
        assert mgr._demo_bg == {}
    asyncio.run(run())


def test_sem_modo_demo_nao_liga_segundo_plano(tmp_path):
    store = MachineStore(str(tmp_path / "cfg.db"))
    settings = _settings(tmp_path)
    seed_from_settings(store, settings, settings.machines_dir)
    settings.simulate = False

    async def run():
        mgr = MachineManager(store, settings)
        await mgr.activate(store.list()[0].id, at_startup=True)
        try:
            assert mgr._demo_bg == {}
        finally:
            await mgr.stop()
    asyncio.run(run())


def test_api_e_ferramenta_da_senhora_chen(frota, monkeypatch):
    tmp, store = frota
    mgr = SimpleNamespace(store=store, settings=SimpleNamespace(machines_dir=str(tmp / "machines")),
                          storage_of=lambda _id: None)
    monkeypatch.setattr(main, "_mgr", lambda app: mgr)
    client = TestClient(main.app)
    r = client.get("/api/compare", params={"period": "7d"})
    assert r.status_code == 200 and len(r.json()["machines"]) == 5
    assert client.get("/api/compare", params={"period": "x"}).status_code == 422
    out = main._tool_comparar("semana")
    assert out["periodo"] == "Últimos 7 dias" and out["ranking_pecas"][0] == "JM228 MK6 B&R"
    assert "comparar_maquinas" in [t.name for t in main.ASSISTANT_TOOLS]
