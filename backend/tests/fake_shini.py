"""Servidor OPC-UA falso que imita o shini_gw (namespace urn:chenhsong:shini, ids string).

Uso manual:  python -m tests.fake_shini  (escuta em opc.tcp://127.0.0.1:4841)
"""
from __future__ import annotations

import asyncio

from asyncua import Server, ua

from app.peripherals import ACAO, IO, MAIN, PARAMS, SHINI_NAMESPACE

DEFAULTS = {
    "Online": True, "Estado": "Standby", "AcaoBruta": 2, "IOBruto": 0,
    "LeiturasOk": 15, "Erros": 0, "SegundosDesdeUltimaLeitura": 1,
}
PARAM_DEFAULTS = {"TempoSuccao": 15, "TempoChecagemDescarga": 10, "ContagemAlarmeFalta": 3}


def _variant(name: str, value):
    if isinstance(value, bool):
        return ua.Variant(value, ua.VariantType.Boolean)
    if isinstance(value, str):
        return ua.Variant(value, ua.VariantType.String)
    if name in ("LeiturasOk", "Erros", "SegundosDesdeUltimaLeitura"):
        return ua.Variant(value, ua.VariantType.UInt32)
    return ua.Variant(value, ua.VariantType.UInt16)


async def start(port: int = 4841) -> tuple[Server, dict]:
    server = Server()
    await server.init()
    server.set_endpoint(f"opc.tcp://127.0.0.1:{port}")
    ns = await server.register_namespace(SHINI_NAMESPACE)
    root = await server.nodes.objects.add_folder(ua.NodeId("Shini", ns), "Shini")
    nodes = {}

    async def add(parent, node_id: str, name: str, value):
        nodes[node_id[len("Shini."):]] = await parent.add_variable(ua.NodeId(node_id, ns), name, _variant(name, value))

    for n in MAIN:
        await add(root, f"Shini.{n}", n, DEFAULTS[n])
    fa = await root.add_folder(ua.NodeId("Shini.Acao", ns), "Acao")
    for n in ACAO:
        await add(fa, f"Shini.Acao.{n}", n, n == "Standby")
    fio = await root.add_folder(ua.NodeId("Shini.IO", ns), "IO")
    for n in IO:
        await add(fio, f"Shini.IO.{n}", n, False)
    fp = await root.add_folder(ua.NodeId("Shini.Parametros", ns), "Parametros")
    for n, _, _ in PARAMS:
        await add(fp, f"Shini.Parametros.{n}", n, PARAM_DEFAULTS.get(n, 0))
    await server.start()
    return server, nodes


async def set_values(nodes: dict, **changes) -> None:
    """Muda o servidor de teste (ex.: set_values(nodes, **{"Acao.Succao": True}))."""
    for key, value in changes.items():
        await nodes[key].write_value(_variant(key.split(".")[-1], value))  # só o servidor falso


async def _main() -> None:
    server, _ = await start()
    print("shini falso em opc.tcp://127.0.0.1:4841 (Ctrl+C para sair)")
    try:
        while True:
            await asyncio.sleep(1)
    finally:
        await server.stop()


if __name__ == "__main__":
    asyncio.run(_main())
