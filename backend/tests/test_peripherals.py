import asyncio
from types import SimpleNamespace
import time

import pytest
from fastapi.testclient import TestClient

from app import main
from app.machines import Machine, MachineStore
from app.manager import Fleet
from app.peripherals import (SHINI, Peripheral, PeripheralWatcher, ShiniSource, shini_events,
                             shini_state)
from app.storage import Storage
from tests import fake_shini
from tests.test_api_machines import _settings


# ---- cadastro -------------------------------------------------------------
def test_cadastro_de_periferico(tmp_path):
    store = MachineStore(str(tmp_path / "m.db"))
    m = store.add(Machine(None, "JM208", "em63", "10.210.0.71"))
    p = store.add_peripheral(Peripheral(None, m.id, SHINI, "Shini", "10.210.0.71", 4841))
    assert p.id and p.enabled and p.url == "opc.tcp://10.210.0.71:4841"
    assert p.public()["kind_label"] == "Alimentador Shini SAL-810G"
    assert [x.id for x in store.list_peripherals(m.id)] == [p.id]

    p2 = store.update_peripheral(p.id, {"name": "Shini 2", "enabled": False, "machine_id": 999})
    assert p2.name == "Shini 2" and p2.enabled is False and p2.machine_id == m.id  # não troca de máquina

    for bad in ({"kind": "robô"}, {"name": " "}, {"host": ""}, {"port": 0}, {"port": True}):
        with pytest.raises(ValueError):
            store.update_peripheral(p.id, bad)
    with pytest.raises(KeyError):
        store.add_peripheral(Peripheral(None, 999, SHINI, "x", "1.2.3.4", 4841))

    store.delete(m.id)  # apagar a máquina leva junto os periféricos dela
    assert store.list_peripherals() == []


# ---- estado ---------------------------------------------------------------
def test_estado_e_eventos():
    base = {"Online": True, "Acao.Standby": True}
    assert shini_state(base, True) == "standby"
    assert shini_state({**base, "Acao.Succao": True}, True) == "succao"
    assert shini_state({**base, "Acao.AlarmeFaltaMaterial": True}, True) == "alarme"
    assert shini_state({**base, "Online": False}, True) == "offline"
    assert shini_state(base, False) == "offline"
    assert shini_events(base, True) == set()
    assert shini_events({**base, "Acao.AlarmeFaltaMaterial": True, "Acao.AlarmeFiltroEntupido": True}, True) == {
        "falta_material", "filtro_entupido"}
    assert shini_events(base, False) == {"sem_comunicacao"}
    assert shini_events({**base, "Online": False}, True) == {"sem_comunicacao"}


class FakeSource:
    def __init__(self):
        self.values = {"Online": True, "Acao.Standby": True}
        self.fail = False

    async def connect(self):
        if self.fail:
            raise OSError("sem rede")

    async def close(self):
        pass

    async def read(self):
        if self.fail:
            raise OSError("caiu")
        return dict(self.values)


def test_watcher_registra_inicio_e_fim_dos_alarmes():
    async def run():
        storage = Storage(":memory:")
        p = Peripheral(1, 1, SHINI, "Shini", "x", 4841)
        src = FakeSource()
        w = PeripheralWatcher(p, storage, poll_seconds=0.01, source_factory=lambda _p: src)
        await w.poll_once()
        assert w.snapshot()["state"] == "standby" and storage.peripheral_events(0) == []

        src.values["Acao.AlarmeFaltaMaterial"] = True
        await w.poll_once()
        ev = storage.peripheral_events(0)
        assert [(e["kind"], e["ended"]) for e in ev] == [("falta_material", None)]
        assert ev[0]["label"] == "Falta de material" and ev[0]["peripheral_name"] == "Shini"
        await w.poll_once()  # alarme que continua não abre outro evento
        assert len(storage.peripheral_events(0)) == 1

        src.values["Acao.AlarmeFaltaMaterial"] = False
        await w.poll_once()
        assert storage.peripheral_events(0)[0]["ended"] is not None

        # perda de comunicação vira evento e volta a fechar quando o Shini responde
        src.values["Online"] = False
        await w.poll_once()
        assert w.snapshot()["state"] == "offline"
        assert {e["kind"] for e in storage.peripheral_events(0) if e["ended"] is None} == {"sem_comunicacao"}
        src.values["Online"] = True
        await w.poll_once()
        assert all(e["ended"] is not None for e in storage.peripheral_events(0))

        # evento aberto sobrevive a reinício: o watcher novo continua de onde parou
        src.values["Acao.AlarmeFiltroEntupido"] = True
        await w.poll_once()
        w2 = PeripheralWatcher(p, storage, poll_seconds=0.01, source_factory=lambda _p: src)
        assert w2.active == {"filtro_entupido"}
        storage.close()

    asyncio.run(run())


def test_watcher_sem_rede_marca_sem_comunicacao():
    async def run():
        storage = Storage(":memory:")
        src = FakeSource()
        src.fail = True
        w = PeripheralWatcher(Peripheral(1, 1, SHINI, "Shini", "x", 4841), storage, poll_seconds=0.01,
                              read_timeout=1, source_factory=lambda _p: src)
        w.start()
        for _ in range(100):
            if w.last_error:
                break
            await asyncio.sleep(0.01)
        snap = w.snapshot()
        assert snap["state"] == "offline" and "sem rede" in snap["last_error"]
        assert [e["kind"] for e in storage.peripheral_events(0)] == ["sem_comunicacao"]
        await w.stop()
        storage.close()

    asyncio.run(run())


# ---- leitura real pelo OPC-UA (servidor falso do shini_gw) -----------------
def test_le_shini_falso():
    async def run():
        server, nodes = await fake_shini.start(4861)
        try:
            src = ShiniSource("opc.tcp://127.0.0.1:4861")
            await src.connect()
            v = await src.read()
            assert v["Online"] is True and v["Estado"] == "Standby"
            assert v["Acao.Standby"] is True and v["Acao.Succao"] is False
            assert v["Parametros.TempoSuccao"] == 15
            await fake_shini.set_values(nodes, **{"Acao.Succao": True, "Acao.Standby": False, "IO.SaidaSuccao": True,
                                                   "Estado": "Succao"})
            v = await src.read()
            assert shini_state(v, True) == "succao" and v["IO.SaidaSuccao"] is True
            await src.close()
        finally:
            await server.stop()

    asyncio.run(run())


def test_namespace_errado_da_erro_claro():
    async def run():
        from tests import fake_gateway
        server, _ = await fake_gateway.start(4862)
        try:
            src = ShiniSource("opc.tcp://127.0.0.1:4862")
            with pytest.raises(RuntimeError, match="urn:chenhsong:shini"):
                await src.connect()
        finally:
            await server.stop()

    asyncio.run(run())


# ---- API ------------------------------------------------------------------
@pytest.fixture
def api(tmp_path, monkeypatch, accounts, client_as):
    """Conta mãe logada. A máquina A é do cliente ABC; a B, do XYZ."""
    store = MachineStore(str(tmp_path / "m.db"))
    abc = accounts.add_client("ABC").id
    xyz = accounts.add_client("XYZ").id
    a = store.add(Machine(None, "A", "demo", "127.0.0.1", client_id=abc)).id
    b = store.add(Machine(None, "B", "demo", "127.0.0.2", client_id=xyz)).id
    sources = {}

    def factory(p):
        sources[p.id] = FakeSource()
        return sources[p.id]

    monkeypatch.setattr(main.app.state, "fleet", Fleet(store, _settings(tmp_path), peripheral_source_factory=factory),
                        raising=False)
    client = client_as("mae")
    client.extra = SimpleNamespace(client_as=client_as, abc=abc, xyz=xyz)
    yield client, store, a, b, sources


def _wait(cond, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


def _live(client, mid):
    return client.get(f"/api/machines/{mid}/peripherals/live").json()["peripherals"]


def test_api_de_perifericos(api):
    client, store, a, b, sources = api
    kinds = client.get("/api/peripheral-kinds").json()["kinds"]
    assert kinds == [{"kind": SHINI, "label": "Alimentador Shini SAL-810G", "default_port": 4841}]

    r = client.post(f"/api/machines/{a}/peripherals", json={"name": "Shini", "host": "10.210.0.71"})
    assert r.status_code == 201
    p = r.json()
    assert p["port"] == 4841 and p["machine_id"] == a and p["kind"] == SHINI
    assert client.post(f"/api/machines/{a}/peripherals", json={"name": "x", "host": "1.1.1.1", "kind": "robô"}).status_code == 422
    assert client.post("/api/machines/999/peripherals", json={"name": "x", "host": "1.1.1.1"}).status_code == 404

    # a máquina passa a ler o periférico na hora, sem reabrir
    assert _wait(lambda: _live(client, a)[0]["state"] == "standby")
    live = _live(client, a)[0]
    assert live["name"] == "Shini" and live["online"] is True and live["acao"]["Standby"] is True
    assert {x["key"] for x in live["params"]} >= {"TempoSuccao", "TotalAlarmesFalta"}

    sources[p["id"]].values["Acao.AlarmeFaltaMaterial"] = True
    assert _wait(lambda: _live(client, a)[0]["state"] == "alarme")
    ev = client.get(f"/api/machines/{a}/peripherals/events").json()["events"]
    assert ev[0]["kind"] == "falta_material" and ev[0]["ended"] is None

    assert [x["name"] for x in client.get(f"/api/machines/{a}/peripherals").json()["peripherals"]] == ["Shini"]

    r = client.put(f"/api/peripherals/{p['id']}", json={"enabled": False})
    assert r.status_code == 200 and r.json()["enabled"] is False
    assert _live(client, a)[0]["state"] == "desativado"

    # periférico de outra máquina não aparece nesta
    client.post(f"/api/machines/{b}/peripherals", json={"name": "Shini B", "host": "10.0.0.2"})
    assert [x["name"] for x in _live(client, a)] == ["Shini"]

    assert client.delete(f"/api/peripherals/{p['id']}").status_code == 204
    assert client.delete(f"/api/peripherals/{p['id']}").status_code == 404
    assert _live(client, a) == []


def test_cliente_ve_o_estado_sem_dados_de_conexao(api, accounts):
    client, store, a, b, sources = api
    p = client.post(f"/api/machines/{a}/peripherals", json={"name": "Shini", "host": "10.210.0.71", "notes": "senha no caderno"}).json()
    cli = client.extra.client_as("cliente", client.extra.abc)
    assert _wait(lambda: _live(cli, a) and _live(cli, a)[0]["state"] == "standby")
    live = _live(cli, a)[0]
    assert not {"host", "port", "url", "last_error", "notes"} & set(live)
    assert "10.210.0.71" not in str(live)
    assert cli.get(f"/api/machines/{a}/peripherals/events").status_code == 200
    # cadastro (tem IP e porta): não
    assert cli.get(f"/api/machines/{a}/peripherals").status_code == 403
    assert cli.post(f"/api/machines/{a}/peripherals", json={"name": "x", "host": "1.1.1.1"}).status_code == 403
    assert cli.put(f"/api/peripherals/{p['id']}", json={"enabled": False}).status_code == 403
    assert cli.delete(f"/api/peripherals/{p['id']}").status_code == 403
    # máquina de outro cliente: não existe para ele
    assert cli.get(f"/api/machines/{b}/peripherals/live").status_code == 404
    # técnico vê o cadastro, mas só a conta mãe muda (igual ao cadastro da máquina)
    tec = client.extra.client_as("tecnico")
    assert tec.get(f"/api/machines/{a}/peripherals").status_code == 200
    assert tec.put(f"/api/peripherals/{p['id']}", json={"enabled": False}).status_code == 403
    rows = [r for r in accounts.audit() if r["action"] == "cadastro" and r["machine_id"] == a]
    assert any("periférico Shini" in r["detail"] for r in rows)


def test_shini_simulado_ciclo_e_alarmes():
    import asyncio
    from app.peripherals import DEMO_CYCLE, DEMO_FALTA_EVERY, DemoShiniSource, shini_events, shini_state

    def at(t):
        src = DemoShiniSource(clock=lambda: t)
        return asyncio.run(src.read())

    base = 3600 * 5 + DEMO_CYCLE * 3  # início de um ciclo, fora das janelas de falta e de filtro
    v = at(base + 10)
    assert shini_state(v, True) == "standby" and v["Acao.Standby"] and v["Online"]
    v = at(base + 35)
    assert shini_state(v, True) == "succao" and v["IO.SaidaSuccao"] and v["Estado"] == "Succao"
    assert v["Parametros.TempoSuccao"] == 15
    assert v["Parametros.TotalMisturas"] > v["Parametros.TotalLimpezas"] > v["Parametros.TotalAlarmesFalta"]
    v = at(base + 57)
    assert v["Acao.LimpezaFiltro"] and v["IO.SaidaValvulaSopro"]
    v = at(3600 * 5 + DEMO_FALTA_EVERY + 5)  # 1º ciclo da janela de 20 min, na hora da sucção
    assert shini_state(v, True) == "alarme" and shini_events(v, True) == {"falta_material"}
    assert v["IO.EntradaFaltaMaterial"] and v["IO.SaidaAlarme"]
    v = at(3600 * 7 + 10)
    assert shini_events(v, True) == {"filtro_entupido"}
    assert sum(1 for k, x in v.items() if k.startswith("Acao.") and x) == 1  # sempre uma ação só


def test_maquina_demo_usa_shini_simulado(tmp_path):
    import asyncio
    from types import SimpleNamespace
    from app.machines import Machine, MachineStore
    from app.manager import Fleet
    from app.peripherals import SHINI, DemoShiniSource, Peripheral

    async def run():
        store = MachineStore(str(tmp_path / "m.db"))
        m = store.add(Machine(None, "Demo", "demo", "127.0.0.1"))
        store.add_peripheral(Peripheral(None, m.id, SHINI, "Shini", "10.86.20.253", 4841))
        settings = SimpleNamespace(machines_dir=str(tmp_path / "machines"), poll_seconds=0.05,
                                   full_poll_seconds=0.2, retention_days=7, vnc_control_timeout=300,
                                   ads_local_net_id="")
        fleet = Fleet(store, settings)
        await fleet.start()
        try:
            for _ in range(60):
                live = fleet.peripherals_live(m.id)
                if live and live[0].get("connected"):
                    break
                await asyncio.sleep(0.05)
            (w,) = fleet.runtime(m.id).peripherals.values()
            assert isinstance(w.source, DemoShiniSource)
            assert fleet.peripherals_live(m.id)[0]["connected"] is True
        finally:
            await fleet.stop()
        store.close()

    asyncio.run(run())
