"""Fonte OPC-UA para injetoras CHY lidas direto do PAINEL (sem o gateway Mega CHL3200).

O painel CHY tem um servidor OPC-UA proprio (open62541) na porta 4840, com nos ns=1;s=<nome>
nas pastas "realtime data" (valores ao vivo) e "para" (receita). Descoberto na bancada em
14/12/2026 (painel 192.168.0.152, maquina JM128MK6.6). Aqui esses nos sao traduzidos para as
tags internas do Monitor (ProductionCount, TempZ1Now, ...), para os dashboards funcionarem igual.

PRIMEIRA VERSAO (escalas a confirmar com a maquina PRODUZINDO; na bancada o ao vivo vem 0):
  - temperaturas em decimos de grau (heatingStage1Set = 2550 -> 255,0 C);
  - tempos em centesimos de segundo (maxChargeTime = 6000 -> 60 s);
  - posicoes da rosca com as casas decimais que o proprio painel informa (ScrewPositionPrecision);
  - currentAlarm traz o codigo do alarme ativo (0 = nenhum).

IMPORTANTE: somente leitura. O painel publica nos de COMANDO no meio da receita (purga, limpar
receita, comando da maquina). Eles ficam em FORBIDDEN e nunca sao lidos nem listados; nenhuma
escrita OPC-UA existe neste arquivo (o teste de seguranca cobre).
"""
from __future__ import annotations

from asyncua import Client, ua

from .sources import close_client

TEMP_SCALE = 0.1
TIME_SCALE = 0.01
ZONES = 8

# Nos de acao/configuracao do painel: o Monitor nunca le, lista nem mostra.
FORBIDDEN = frozenset({
    "machineActSet", "NozzlePurgeStart", "NozzlePurgeEnable", "PurgeEnable", "AddPurgeTime",
    "clearProPara", "productionPreparation", "absProMaterials", "absProMaterialsTime",
    "opcuaActiveKey", "id0", "id1",
})

# tag interna -> no do painel, com o fator de escala
TIMES = {
    "CycleMonitor": "machineCycleTime",
    "ProductionCycle": "productionCycleTime",
    "InjectLastTime": "injectTime",
    "PlastLastTime": "chargeTime",
    "ColdLastTime": "coolingTime",
    "ClampLastTime": "moldCloseTime",
    "OpenLastTime": "moldOpenTime",
    "EjectLastTime": "ejectTime",
}
RAW = {
    "ProductionCount": "cycleCount",
    "BadProduction": "productwastenums",
    "InjectMaxPress": "injectPeakPressure",
    "InjectMaxSpeed": "injectPeakSpeed",
    "PowerConsume": "totalEnergyConsumption",
}
SCREW_POS = {"InjectEndLastPos": "injectEndPosition", "PlastEndLastPos": "chargeEndPosition"}
SCREW_PRECISION = "ScrewPositionPrecision"
ALARM_FIELD = "currentAlarm"
ALARM_PREFIX = "WarnChy"

_ZONE_FIELDS = []
for _z in range(1, ZONES + 1):
    _ZONE_FIELDS += [f"barrelTemp{_z}", f"heatingStage{_z}Set",
                     f"heatingStage{_z}UpperTolerance", f"heatingStage{_z}LowerTolerance"]

SOURCE_NAMES = sorted(
    (set(TIMES.values()) | set(RAW.values()) | set(SCREW_POS.values()) | set(_ZONE_FIELDS)
     | {SCREW_PRECISION, ALARM_FIELD, "oilTemp"}) - FORBIDDEN
)

INTERNAL_TAGS = sorted(
    set(TIMES) | set(RAW) | set(SCREW_POS) | {"TempOilNow", "DeviceOnOff"}
    | {f"{p}Z{z}{s}" for z in range(1, ZONES + 1)
       for p, s in (("Temp", "Now"), ("Temp", ""), ("MinTemp", ""), ("MaxTemp", ""))}
)


def alarm_tag(code: int) -> str:
    return f"{ALARM_PREFIX}{code}"


def _num(v):
    if isinstance(v, bool):
        return float(v)
    if isinstance(v, (int, float)):
        return v
    try:
        return float(str(v).strip())
    except (TypeError, ValueError):
        return None


def _scaled(v, factor):
    n = _num(v)
    return None if n is None else round(n * factor, 4)


def translate(raw: dict[str, object]) -> dict[str, object]:
    """Converte os nos lidos do painel CHY para as tags internas do Monitor."""
    out: dict[str, object] = {}
    for tag, field in TIMES.items():
        if field in raw:
            out[tag] = _scaled(raw[field], TIME_SCALE)
    for tag, field in RAW.items():
        if field in raw:
            out[tag] = _num(raw[field])
    precision = _num(raw.get(SCREW_PRECISION))
    pos_factor = 10 ** -int(precision) if precision is not None and 0 <= precision <= 6 else 1.0
    for tag, field in SCREW_POS.items():
        if field in raw:
            out[tag] = _scaled(raw[field], pos_factor)
    for z in range(1, ZONES + 1):
        now, sp = raw.get(f"barrelTemp{z}"), _num(raw.get(f"heatingStage{z}Set"))
        if now is not None:
            out[f"TempZ{z}Now"] = _scaled(now, TEMP_SCALE)
        if sp is not None:
            out[f"TempZ{z}"] = _scaled(sp, TEMP_SCALE)
            up, low = _num(raw.get(f"heatingStage{z}UpperTolerance")), _num(raw.get(f"heatingStage{z}LowerTolerance"))
            if low is not None:
                out[f"MinTempZ{z}"] = _scaled(sp - low, TEMP_SCALE)
            if up is not None:
                out[f"MaxTempZ{z}"] = _scaled(sp + up, TEMP_SCALE)
    if "oilTemp" in raw:
        out["TempOilNow"] = _scaled(raw["oilTemp"], TEMP_SCALE)
    out["DeviceOnOff"] = 1.0
    code = _num(raw.get(ALARM_FIELD))
    if code is not None and code > 0:
        out[alarm_tag(int(code))] = 1.0
    return out


class ChyPainelSource:
    """Le o OPC-UA do painel CHY e entrega nos nomes internos do Monitor. Somente leitura."""

    CHUNK = 200
    RAW_PREFIX = "CHY."

    def __init__(self, url: str, namespace: int = 1):
        self.url = url
        self.namespace = namespace
        self._client: Client | None = None
        self._names: list[str] = []          # nomes de todos os nos legiveis do painel
        self._nodes: dict[str, object] = {}
        self._seen_alarms: set[int] = set()

    async def connect(self) -> None:
        client = Client(self.url, timeout=30, watchdog_intervall=30)
        await client.connect()
        self._client = client
        self._nodes = {}

    async def close(self) -> None:
        client, self._client = self._client, None
        if client is not None:
            await close_client(client)

    async def _browse_names(self) -> list[str]:
        """Nomes das variaveis ns=<namespace>;s=... nas pastas do painel, sem os nos proibidos."""
        assert self._client is not None
        names: list[str] = []
        for folder in await self._client.nodes.objects.get_children_descriptions():
            if folder.NodeClass != ua.NodeClass.Object or folder.NodeId.NamespaceIndex != self.namespace:
                continue
            for d in await self._client.get_node(folder.NodeId).get_children_descriptions():
                nid = d.NodeId
                if (d.NodeClass == ua.NodeClass.Variable and nid.NamespaceIndex == self.namespace
                        and nid.NodeIdType == ua.NodeIdType.String and nid.Identifier not in FORBIDDEN):
                    names.append(nid.Identifier)
        return sorted(set(names))

    async def list_tags(self) -> list[str]:
        if not self._names:
            self._names = await self._browse_names()
        alarms = [alarm_tag(c) for c in sorted(self._seen_alarms)]
        return INTERNAL_TAGS + alarms + [self.RAW_PREFIX + n for n in self._names]

    def _node(self, name: str):
        node = self._nodes.get(name)
        if node is None:
            assert self._client is not None
            node = self._client.get_node(ua.NodeId(name, self.namespace))
            self._nodes[name] = node
        return node

    async def _read_names(self, names: list[str]) -> dict[str, object]:
        assert self._client is not None
        names = [n for n in names if n not in FORBIDDEN]
        out: dict[str, object] = {}
        for i in range(0, len(names), self.CHUNK):
            chunk = names[i:i + self.CHUNK]
            results = await self._client.read_attributes([self._node(n) for n in chunk], ua.AttributeIds.Value)
            out.update((n, r.Value.Value if r.StatusCode.is_good() and r.Value is not None else None)
                       for n, r in zip(chunk, results))
        return out

    async def read(self, tags: list[str]) -> dict[str, object]:
        p = self.RAW_PREFIX
        raw_wanted = [t[len(p):] for t in tags if t.startswith(p)]
        need_internal = any(not t.startswith(p) for t in tags)
        names = set(raw_wanted) | (set(SOURCE_NAMES) if need_internal else set())
        raw = await self._read_names(sorted(names))
        internal = translate(raw) if need_internal else {}
        out: dict[str, object] = {}
        if need_internal and ALARM_FIELD in raw:
            # alarmes ja vistos continuam indo (em 0) para o coletor saber que acabaram
            code = _num(raw.get(ALARM_FIELD))
            if code is not None and code > 0:
                self._seen_alarms.add(int(code))
            for c in self._seen_alarms:
                out[alarm_tag(c)] = internal.get(alarm_tag(c), 0.0)
        for t in tags:
            out[t] = raw.get(t[len(p):]) if t.startswith(p) else internal.get(t)
        return out
