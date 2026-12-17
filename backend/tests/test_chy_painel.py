"""Painel CHY lido direto pelo OPC-UA do proprio painel (sem o gateway CHL3200)."""
import asyncio

from app.chy_painel import ChyPainelSource, translate, FORBIDDEN, SOURCE_NAMES
from app.machines import Machine
from app.tags import alarm_label
from tests import fake_chy_painel


def _raw(**over):
    raw = dict(fake_chy_painel.REALTIME)
    raw.update(fake_chy_painel.PARA)
    raw.update(over)
    return raw


def test_traduz_producao_e_ciclo():
    out = translate(_raw())
    assert out["ProductionCount"] == 5120
    assert out["BadProduction"] == 7
    assert out["CycleMonitor"] == 28.5            # /100
    assert out["ProductionCycle"] == 29.0
    assert out["InjectLastTime"] == 1.5
    assert out["PlastLastTime"] == 6.0
    assert out["ColdLastTime"] == 9.0
    assert out["DeviceOnOff"] == 1.0


def test_traduz_temperaturas_em_graus():
    out = translate(_raw())
    assert out["TempZ1Now"] == 254.8 and out["TempZ1"] == 255.0
    assert out["MinTempZ1"] == 235.0 and out["MaxTempZ1"] == 275.0
    assert out["TempZ7Now"] == 50.0
    assert out["TempOilNow"] == 45.2


def test_posicao_usa_a_precisao_do_painel():
    assert translate(_raw())["InjectEndLastPos"] == 8.12
    assert translate(_raw(ScrewPositionPrecision=3))["InjectEndLastPos"] == 0.812


def test_alarme_vira_tag_com_codigo():
    assert translate(_raw(currentAlarm=59))["WarnChy59"] == 1.0
    assert "WarnChy0" not in translate(_raw())
    assert alarm_label("WarnChy59") == "Alarme CHY 59"


def test_nunca_le_nos_de_comando():
    """Os nos de acao do painel (purga, limpar receita, comando da maquina) ficam fora da leitura."""
    for name in ("machineActSet", "NozzlePurgeStart", "clearProPara", "PurgeEnable", "opcuaActiveKey"):
        assert name in FORBIDDEN
        assert name not in SOURCE_NAMES


def test_tipo_novo_no_cadastro():
    m = Machine(id=1, name="CHY bancada", kind="chy_painel", host="192.168.0.152")
    assert m.opcua_url == "opc.tcp://192.168.0.152:4840"
    assert m.effective_namespace == 1
    assert m.profile == "chy_painel"


def test_le_painel_falso():
    async def run():
        server, nodes = await fake_chy_painel.start(4854)
        try:
            src = ChyPainelSource("opc.tcp://127.0.0.1:4854", 1)
            await src.connect()
            tags = await src.list_tags()
            assert "ProductionCount" in tags and "CHY.cycleCount" in tags
            assert "CHY.machineActSet" not in tags  # comando: nem aparece

            vals = await src.read(["ProductionCount", "TempZ2Now", "CHY.moldName", "CycleMonitor"])
            assert vals == {"ProductionCount": 5120, "TempZ2Now": 270.1,
                            "CHY.moldName": "TESTE1.md", "CycleMonitor": 28.5}

            await nodes["currentAlarm"].write_value(fake_chy_painel._variant(59))  # so o falso muda
            vals = await src.read(["ProductionCount"])
            assert vals["WarnChy59"] == 1.0
            await nodes["currentAlarm"].write_value(fake_chy_painel._variant(0))
            vals = await src.read(["ProductionCount"])
            assert vals["WarnChy59"] == 0.0  # alarme ja visto volta para 0, nao some
            await src.close()
        finally:
            await server.stop()

    asyncio.run(run())
