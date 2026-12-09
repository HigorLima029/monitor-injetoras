import asyncio
import re
import time
from pathlib import Path

import pytest

from app.collector import Collector
from app.sources import OpcUaSource, SimulatedSource
from app.storage import Storage
from tests import fake_gateway

APP_DIR = Path(__file__).resolve().parents[1] / "app"


def test_codigo_nao_escreve_na_maquina():
    """Garantia de segurança: nenhuma chamada de escrita OPC-UA no código."""
    pattern = re.compile(r"write_value|set_value|write_attribute|write_params|set_attribute|write_by_name|write_control|plc\.write\(")
    for py in APP_DIR.glob("*.py"):
        assert not pattern.search(py.read_text(encoding="utf-8")), py.name


def test_le_gateway_falso(tmp_path):
    async def run():
        server, nodes = await fake_gateway.start(4851)
        try:
            src = OpcUaSource("opc.tcp://127.0.0.1:4851", 1, cache_file=str(tmp_path / "c.json"))
            await src.connect()
            tags = await src.list_tags()
            assert "ProductionCount" in tags and "WarnCycleTooLong" in tags
            vals = await src.read(["ProductionCount", "TempZ1Now", "WiFiSsid"])
            assert vals == {"ProductionCount": 100.0, "TempZ1Now": 268.4, "WiFiSsid": "Higorp"}

            storage = Storage(":memory:")
            col = Collector(src, storage, poll_seconds=0.1, full_poll_seconds=999)
            col.tags = tags
            await col.poll_once()
            assert col.machine_state() == "parada"

            await nodes["WarnCycleTooLong"].write_value(1.0)  # só o servidor de teste é alterado
            await nodes["ProductionCount"].write_value(101.0)
            await col.poll_once()
            assert col.active_alarms == {"WarnCycleTooLong"}
            assert col.machine_state() == "alarme"

            await nodes["WarnCycleTooLong"].write_value(0.0)
            await col.poll_once()
            assert col.machine_state() == "produzindo"
            events = storage.alarm_events(0)
            assert len(events) == 1 and events[0]["ended"] is not None
            await src.close()
            assert (tmp_path / "c.json").exists()
        finally:
            await server.stop()

    asyncio.run(run())


def test_incrementos_por_hora():
    s = Storage(":memory:")
    base = time.time() - 7200
    for i, count in enumerate([10, 12, 15, 15, 20, 26]):
        s.add_samples(base + i * 1200, {"ProductionCount": float(count)})
    per = s.increments("ProductionCount", base - 1, 3600)
    assert sum(v for _, v in per) == 16


def test_incrementos_ignoram_salto_de_zero_e_saltos_impossiveis():
    s = Storage(":memory:")
    base = time.time() - 3600
    # painel mandou 0 ao conectar, depois o contador real; depois um salto absurdo
    for i, count in enumerate([0, 22327, 22328, 22330, 90000, 90001]):
        s.add_samples(base + i * 10, {"ProductionCount": float(count)})
    per = s.increments("ProductionCount", base - 1, 3600)
    assert sum(v for _, v in per) == 4  # 22327->22328->22330 e 90000->90001


def test_api_com_simulador(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from app import main

    from types import SimpleNamespace

    from app.machines import Machine, MachineStore
    from app.manager import MachineManager

    cfg = SimpleNamespace(
        machines_dir=str(tmp_path / "machines"), poll_seconds=0.05, full_poll_seconds=0.2,
        retention_days=7, vnc_tcp_port=0, vnc_tcp_bind="127.0.0.1", vnc_control_timeout=300,
        vnc_audit_path=None, ads_local_net_id="")
    store = MachineStore(str(tmp_path / "m.db"))
    store.set_active(store.add(Machine(None, "Demo", "demo", "127.0.0.1")).id)
    monkeypatch.setattr(main.app.state, "manager", MachineManager(
        store, cfg, source_factory=lambda m: SimulatedSource(cycle_seconds=0.05, seed=1)), raising=False)
    with TestClient(main.app) as client:
        col = main.app.state.manager.collector
        time.sleep(0.6)
        live = client.get("/api/live").json()
        assert live["status"]["connected"] is True
        assert "TempZ1Now" in live["values"]
        hist = client.get("/api/history", params={"tags": "ProductionCount", "minutes": 5}).json()
        assert hist["series"]["ProductionCount"]
        prod = client.get("/api/production", params={"hours": 1}).json()
        assert prod["produced"] > 0
        assert client.get("/api/alarms").json()["monitored"] > 50
        tags = client.get("/api/tags", params={"q": "temp"}).json()
        assert all("temp" in r["tag"].lower() for r in tags["rows"])
        vals = client.get("/api/values", params={"tags": "Clamp1Pres,Open4Pos,Hold2Time,Nada"}).json()
        assert vals["values"]["Clamp1Pres"] == 40.0 and vals["values"]["Open4Pos"] == 360.0
        assert vals["values"]["Nada"] is None
        assert "Hold2Time" in col.fast_tags
        with client.websocket_connect("/ws") as ws:
            assert "status" in ws.receive_json()


def test_le_painel_br_euromap63():
    from app.em63 import Em63Source
    from tests import fake_br

    async def run():
        server, nodes = await fake_br.start(4852)
        try:
            src = Em63Source("opc.tcp://127.0.0.1:4852")
            await src.connect()
            tags = await src.list_tags()
            assert "ProductionCount" in tags and "EM63.pEm63a.myActIPAddr" in tags
            vals = await src.read(["ProductionCount", "BadProduction", "ProductionGoodCount",
                                   "CycleMonitor", "TempZ1", "TempZ1Now", "MaxTempZ1", "TempZ5",
                                   "TempOilNow", "WarnMachineError", "EM63.pEm63a.myActIPAddr"])
            assert vals["ProductionCount"] == 9283 and vals["BadProduction"] == 3
            assert vals["ProductionGoodCount"] == 9280 and vals["CycleMonitor"] == 31.4
            assert vals["TempZ1"] == 180.0 and vals["TempZ1Now"] == 176.5 and vals["MaxTempZ1"] == 20.0
            assert vals["TempZ5"] is None  # zona desligada no painel
            assert vals["TempOilNow"] == 41.0 and vals["WarnMachineError"] == 0.0
            assert vals["EM63.pEm63a.myActIPAddr"] == "10.86.20.253"

            col = Collector(src, Storage(":memory:"), poll_seconds=0.1, full_poll_seconds=999)
            col.tags = tags
            await col.poll_once()
            assert col.machine_state() == "parada"
            await nodes["pEm63m.ActStsMach"].write_value("Error")  # só o servidor de teste muda
            await col.poll_once()
            assert col.active_alarms == {"WarnMachineError"} and col.machine_state() == "alarme"
            await nodes["pEm63m.ActStsMach"].write_value("Production")
            await nodes["pEm63m.ActCntCyc"].write_value(9284)
            await col.poll_once()
            assert col.machine_state() == "produzindo"
            await src.close()
        finally:
            await server.stop()

    asyncio.run(run())




def test_le_painel_br_layout_immdata():
    """SPEED208: os campos Euromap 63 ficam em Global PV > IMMdata (sem ::EM63Mapp)."""
    from app.em63 import Em63Source
    from tests import fake_br

    async def run():
        server, nodes = await fake_br.start_immdata(4853)
        try:
            src = Em63Source("opc.tcp://127.0.0.1:4853")
            await src.connect()
            tags = await src.list_tags()
            assert "ProductionCount" in tags and "EM63.IMMdata.ActCntCyc" in tags
            assert not any(t.startswith("EM63.pEm63") for t in tags)  # sem nomes duplicados na tela
            vals = await src.read(["ProductionCount", "CycleMonitor", "TempZ1", "TempZ1Now", "TempZ4Now",
                                   "TempZ5", "WarnMachineError", "MachineStatusText", "EM63.IMMdata.SetDescMach"])
            assert vals["ProductionCount"] == 6046 and vals["CycleMonitor"] == 18.5
            assert vals["TempZ1"] == 200.0 and vals["TempZ1Now"] == 27.0 and vals["TempZ4Now"] == 30.2
            assert vals["TempZ5"] is None  # zona desligada
            assert vals["WarnMachineError"] == 0.0 and vals["MachineStatusText"] == "13000"
            assert vals["EM63.IMMdata.SetDescMach"] == "SPEED208"

            col = Collector(src, Storage(":memory:"), poll_seconds=0.1, full_poll_seconds=999)
            col.tags = tags
            await col.poll_once()
            await nodes["ActCntCyc"].write_value(6047)  # só o servidor de teste muda
            await col.poll_once()
            assert col.machine_state() == "produzindo"
            # reconectar refaz o browse e continua lendo
            await src.close()
            await src.connect()
            assert (await src.read(["ProductionCount"]))["ProductionCount"] == 6047
            await src.close()
        finally:
            await server.stop()

    asyncio.run(run())


def test_le_painel_inovance():
    from app.inovance import InovanceSource
    from tests import fake_inovance

    async def run():
        server, nodes = await fake_inovance.start(4853)
        try:
            src = InovanceSource("opc.tcp://127.0.0.1:4853", 1)
            await src.connect()
            tags = await src.list_tags()
            assert "ProductionCount" in tags and "INO.Temp7 Real" in tags
            vals = await src.read(["ProductionCount", "ProductionGoodCount", "CycleMonitor",
                                   "ProductionCycle", "TempNozzleNow", "TempZ1Now", "TempZ5Now",
                                   "TempNozzle", "InjectLastTime", "PlastLastTime", "OperatorMode",
                                   "DeviceOnOff", "ProductionStatus", "WarnIno100101",
                                   "INO.Temp7 Real"])
            assert vals["ProductionCount"] == 67881.0 and vals["ProductionGoodCount"] == 67881.0
            assert vals["CycleMonitor"] == 28.5 and vals["ProductionCycle"] == 28.5
            assert vals["TempNozzleNow"] == 210.0 and vals["TempZ1Now"] == 200.0
            assert vals["TempZ5Now"] == 160.0 and vals["TempNozzle"] == 215.0
            assert vals["InjectLastTime"] == 1.5 and vals["PlastLastTime"] == 6.0
            assert not any(t.startswith("INO.Lv") for t in tags)  # senhas de nivel ficam de fora
            assert vals["OperatorMode"] == 3.0 and vals["DeviceOnOff"] == 1.0
            assert vals["ProductionStatus"] == 1.0 and vals["WarnIno100101"] == 0.0
            assert "WarnIno29100101" in tags  # alarmes conhecidos entram na lista
            assert vals["INO.Temp7 Real"] == 50.0  # leitura crua passa direto

            col = Collector(src, Storage(":memory:"), poll_seconds=0.1, full_poll_seconds=999)
            col.tags = tags
            await col.poll_once()
            assert col.machine_state() == "parada"
            await nodes["Alarm1"].write_value(float(0x29100101))  # porta de segurança aberta
            await nodes["Alarm2"].write_value(float(0x12345678))  # código fora da tabela
            await col.poll_once()
            assert col.active_alarms == {"WarnIno29100101", "WarnIno12345678"}
            assert col.machine_state() == "alarme"
            from app.tags import alarm_label
            assert alarm_label("WarnIno29100101") == "Porta de segurança aberta"
            assert alarm_label("WarnIno12345678") == "Alarme do painel 0x12345678"
            await nodes["Alarm1"].write_value(0.0)
            await nodes["Alarm2"].write_value(0.0)
            await col.poll_once()
            assert col.active_alarms == set()
            await nodes["OpenCnt Low Real"].write_value(2346.0)  # ciclou: +1 peça
            await col.poll_once()
            assert col.machine_state() == "produzindo"
            await src.close()
        finally:
            await server.stop()

    asyncio.run(run())


def test_fases_em_milissegundos_viram_segundos():
    from app.em63 import translate

    # JM208MK6 (software V1.58): fases em ms, ciclo em s
    ms = translate({"pEm63a.ActTimCyc": 2.8, "pEm63a.myActTimMldCls": 1220, "pEm63a.myActTimMldOpn": 1600,
                    "pEm63a.myActTimCool": 0, "pEm63a.myActTimEject": 0})
    assert ms["ClampLastTime"] == 1.22 and ms["OpenLastTime"] == 1.6 and ms["ColdLastTime"] == 0
    # painel que já manda em segundos fica como está
    s = translate({"pEm63a.ActTimCyc": 31.4, "pEm63a.myActTimMldCls": 2.1, "pEm63a.myActTimCool": 12.0})
    assert s["ClampLastTime"] == 2.1 and s["ColdLastTime"] == 12.0
    # sem ciclo conhecido: valores enormes só podem ser ms
    assert translate({"pEm63a.myActTimMldOpn": 1620})["OpenLastTime"] == 1.62


def test_leitura_travada_vira_sem_conexao_e_reconecta():
    class Travada:
        def __init__(self):
            self.conexoes = 0
            self.trava = True

        async def connect(self):
            self.conexoes += 1

        async def close(self):
            pass

        async def list_tags(self):
            return ["ProductionCount"]

        async def read(self, tags):
            if self.trava and self.conexoes == 1:
                await asyncio.sleep(3600)  # conexão que caiu "em silêncio"
            return {"ProductionCount": 1.0}

    async def run():
        src = Travada()
        col = Collector(src, Storage(":memory:"), poll_seconds=0.05, read_timeout=0.2)
        col.last_ok = time.time() - 120  # leitura antiga: sem leitura nova, não pode dizer "parada"
        col.connected = True
        assert col.machine_state() == "offline" and col.status()["connected"] is False
        col.last_ok = None
        col.start()
        await asyncio.sleep(0.5)
        assert "não respondeu" in (col.last_error or "")
        await asyncio.sleep(5.5)  # espera de 5 s antes de reconectar
        assert src.conexoes >= 2 and col.connected and col.machine_state() != "offline"
        await col.stop()

    asyncio.run(run())


class _SlowClient:
    """Client OPC-UA falso cujo disconnect() trava (gateway em 4G meio caído)."""

    def __init__(self):
        self.socket_closed = 0

    async def disconnect(self):
        await asyncio.sleep(30)

    def disconnect_socket(self):
        self.socket_closed += 1


@pytest.mark.parametrize("make", [
    lambda: OpcUaSource("opc.tcp://127.0.0.1:1", 1),
    lambda: __import__("app.em63", fromlist=["Em63Source"]).Em63Source("opc.tcp://127.0.0.1:1"),
])
def test_close_lento_fecha_o_socket(monkeypatch, make):
    import app.sources as sources_mod

    async def run():
        monkeypatch.setattr(sources_mod, "DISCONNECT_TIMEOUT", 0.1)
        src = make()
        cli = src._client = _SlowClient()
        t0 = time.monotonic()
        await src.close()
        assert time.monotonic() - t0 < 1 and cli.socket_closed == 1 and src._client is None
        # cancelado de fora (limite do gerenciador) antes do limite interno: o socket fecha igual
        monkeypatch.setattr(sources_mod, "DISCONNECT_TIMEOUT", 4)
        cli = src._client = _SlowClient()
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(src.close(), 0.1)
        assert cli.socket_closed == 1 and src._client is None

    asyncio.run(run())


def test_alarmes_do_painel_br_immdata():
    """SPEED208: AlarmCodeList/ActAlarmText viram alarmes WarnBr<código> com o texto do painel."""
    from app.em63 import Em63Source
    from app.tags import alarm_label
    from tests import fake_br

    async def run():
        server, nodes = await fake_br.start_immdata(4854)
        try:
            src = Em63Source("opc.tcp://127.0.0.1:4854")
            await src.connect()
            tags = await src.list_tags()
            col = Collector(src, Storage(":memory:"), poll_seconds=0.1, full_poll_seconds=999)
            col.tags = tags
            await col.poll_once()
            assert not col.active_alarms
            await nodes["AlarmCodeList"].write_value([23] + [0] * 49)
            await nodes["ActAlarmText"].write_value(["23 2026-12-09 02:24:33 Molde Fechado"] + ["0"] * 49)
            await col.poll_once()
            assert col.active_alarms == {"WarnBr23"}
            assert alarm_label("WarnBr23") == "Molde Fechado (alarme 23)"
            assert "WarnBr23" in await src.list_tags()
            await nodes["AlarmCodeList"].write_value([0] * 50)
            await col.poll_once()
            assert not col.active_alarms  # alarme saiu
            await src.close()
        finally:
            await server.stop()

    asyncio.run(run())


def test_chy_ciclo_em_production_cycle(tmp_path):
    """Gateway da CHY JM168-MK6.6: CycleMonitor fica 0 e o ciclo vem em ProductionCycle."""
    from tests import fake_gateway

    async def run():
        server, nodes = await fake_gateway.start(4857)
        try:
            src = OpcUaSource("opc.tcp://127.0.0.1:4857", 1, cache_file=str(tmp_path / "c.json"))
            await src.connect()
            await src.list_tags()
            await nodes["CycleMonitor"].write_value(0.0)
            await nodes["ProductionCycle"].write_value(4.8)
            vals = await src.read(["CycleMonitor", "TempZ1Now"])
            assert vals["CycleMonitor"] == 4.8 and set(vals) == {"CycleMonitor", "TempZ1Now"}
            await nodes["CycleMonitor"].write_value(30.5)  # quando o gateway manda, vale o dele
            assert (await src.read(["CycleMonitor"]))["CycleMonitor"] == 30.5
            await src.close()
        finally:
            await server.stop()

    asyncio.run(run())


def test_fases_do_painel_br_immdata_com_nomes_padrao():
    """SPEED208 (IMMdata): fases em ActTimCool/ActTimMldCls/... (sem o "my"), em segundos."""
    from app.em63 import translate
    out = translate({"pEm63a.ActTimCyc": 3.46, "pEm63a.ActTimCool": 0.24, "pEm63a.ActTimMldCls": 1.38,
                     "pEm63a.ActTimMldOpn": 0.44, "pEm63a.ActTimEject": 0.0, "pEm63a.ActTimFill": 0.0})
    assert (out["ColdLastTime"], out["ClampLastTime"], out["OpenLastTime"], out["EjectLastTime"]) == (0.24, 1.38, 0.44, 0.0)
    assert out["CycleMonitor"] == 3.46
    # painel antigo: o campo "my*" tem prioridade e continua convertido de ms
    old = translate({"pEm63a.ActTimCyc": 20.0, "pEm63a.myActTimMldCls": 1220, "pEm63a.ActTimMldCls": 9.9})
    assert old["ClampLastTime"] == 1.22
