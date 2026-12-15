"""Servidor OPC-UA falso que imita o painel CHY (servidor open62541 do proprio painel, porta 4840).

Nos ns=1;s=<nome>, nas pastas "realtime data" (ao vivo) e "para" (receita), como no painel
real lido na bancada em 14/12/2026 (192.168.0.152). Valores de uma maquina produzindo; o painel
real parado na bancada manda o "realtime data" todo em 0.
"""
from __future__ import annotations

from asyncua import Server, ua

REALTIME = {
    "cycleCount": 5120,
    "machineWorkState": 3,
    "machineActionState": 2,
    "currentAlarm": 0,
    "idle": 0,
    "barrelTemp1": 2548,      # /10 -> 254,8 C
    "barrelTemp2": 2701,
    "barrelTemp3": 2600,
    "barrelTemp4": 2499,
    "barrelTemp5": 2003,
    "barrelTemp6": 1998,
    "barrelTemp7": 500,
    "barrelTemp8": 0,
    "oilTemp": 452,           # /10 -> 45,2 C
    "machineCycleTime": 2850,  # /100 -> 28,5 s
    "productionCycleTime": 2900,
    "injectTime": 150,
    "chargeTime": 600,
    "coolingTime": 900,
    "moldCloseTime": 200,
    "moldOpenTime": 180,
    "ejectTime": 60,
    "injectPeakPressure": 1180,
    "injectPeakSpeed": 95,
    "injectEndPosition": 812,   # /100 -> 8,12 mm (ScrewPositionPrecision = 2 no falso)
    "chargeEndPosition": 11500,
    "totalEnergyConsumption": 1234,
    "productwastenums": 7,
}

PARA = {
    "heatingStage1Set": 2550, "heatingStage1UpperTolerance": 200, "heatingStage1LowerTolerance": 200,
    "heatingStage2Set": 2700, "heatingStage2UpperTolerance": 200, "heatingStage2LowerTolerance": 200,
    "heatingStage3Set": 2600, "heatingStage3UpperTolerance": 200, "heatingStage3LowerTolerance": 200,
    "heatingStage4Set": 2500, "heatingStage4UpperTolerance": 200, "heatingStage4LowerTolerance": 200,
    "heatingStage5Set": 2000, "heatingStage5UpperTolerance": 200, "heatingStage5LowerTolerance": 200,
    "heatingStage6Set": 2000, "heatingStage6UpperTolerance": 200, "heatingStage6LowerTolerance": 200,
    "heatingStage7Set": 500, "heatingStage7UpperTolerance": 0, "heatingStage7LowerTolerance": 0,
    "heatingStage8Set": 0, "heatingStage8UpperTolerance": 0, "heatingStage8LowerTolerance": 0,
    "ScrewPositionPrecision": 2,
    "moldPositionPrecision": 2,
    "moldName": "TESTE1.md",
    "machineType": "JM128MK6.6SIROBO.sy",
    # nos de comando que existem no painel real: o Monitor nunca pode tocar neles
    "machineActSet": 0,
    "NozzlePurgeStart": 0,
    "clearProPara": 0,
}


def _variant(value):
    if isinstance(value, str):
        return ua.Variant(value, ua.VariantType.String)
    return ua.Variant(value, ua.VariantType.Int32)


async def start(port: int = 4854):
    server = Server()
    await server.init()
    server.set_endpoint(f"opc.tcp://127.0.0.1:{port}")
    ns = 1  # o painel real usa o namespace 1 do proprio servidor (urn:open62541.server.application)
    nodes = {}
    for folder_name, folder_id, values in (("realtime data", 50510, REALTIME), ("para", 50226, PARA)):
        folder = await server.nodes.objects.add_object(ua.NodeId(folder_id, ns), folder_name)
        for name, value in values.items():
            nodes[name] = await folder.add_variable(ua.NodeId(name, ns), name, _variant(value))
            await nodes[name].set_writable()  # so o servidor de teste altera os valores
    await server.start()
    return server, nodes
