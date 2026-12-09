"""Fonte OPC-UA para paineis B&R da Chen Hsong com o mapeamento Euromap 63 (ex.: JM228).

O painel publica as variaveis em ns=<urn:B&R/pv/>;s=::EM63Mapp:pEm63a.<Campo> (maquina)
e ::EM63Mapp:pEm63m.<Campo> (producao). Paineis mais novos (ex.: SPEED208, software V4.05)
publicam os mesmos campos numa estrutura so: PLC > Modules > :: > Global PV > IMMdata.<Campo>.
As duas formas sao aceitas. Aqui elas sao traduzidas para os mesmos nomes
internos usados com o gateway da CHY (ProductionCount, TempZ1Now, ...), para que os
dashboards funcionem sem mudanca.

IMPORTANTE: somente leitura. Nenhuma escrita OPC-UA (o teste de seguranca cobre este arquivo).
"""
from __future__ import annotations

import re

from asyncua import Client, ua

from .sources import close_client

NS_URI = "urn:B&R/pv/"
PREFIX = "::EM63Mapp:"

# Alarme sintetico: o Euromap 63 nao traz a lista de alarmes, so o estado geral da maquina.
ALARM_ERROR = "WarnMachineError"

# campo Euromap 63 -> tag interna (valores simples)
SIMPLE = {
    "pEm63m.ActCntCyc": "ProductionCount",
    "pEm63m.ActCntPrtRej": "BadProduction",
    "pEm63a.ActTimCyc": "CycleMonitor",
    "pEm63a.ActTimFill": "InjectLastTime",
    "pEm63a.ActTimPlst": "PlastLastTime",
    "pEm63a.myActTimCool": "ColdLastTime",
    "pEm63a.myActTimMldCls": "ClampLastTime",
    "pEm63a.myActTimMldOpn": "OpenLastTime",
    "pEm63a.myActTimEject": "EjectLastTime",
    "pEm63a.ActPrsMachHydMax": "InjectMaxPress",
    "pEm63a.ActStkCsh": "InjectEndLastPos",
    "pEm63a.ActStkPlst": "PlastEndLastPos",
    "pEm63a.SetTmpOil": "TempOil",
    "pEm63a.ActTmpOil": "TempOilNow",
}
# listas por zona do canhao (Barrel Zone 01..08)
ZONE_ARRAYS = {
    "pEm63a.ActSwitStaBrlZn": "switch",
    "pEm63a.SetTmpBrlZn": "set",
    "pEm63a.ActTmpBrlZn": "act",
    "pEm63a.SetTmpBrlZnLdev": "low",
    "pEm63a.SetTmpBrlZnHdev": "high",
}
# Tempos de fase "my*" (fechamento, abertura, resfriamento, extracao): em alguns paineis vem em
# milissegundos (JM208MK6, software V1.58: fechamento 1220 = 1,22 s), em outros pode vir em segundos.
PHASE_FIELDS = ["pEm63a.myActTimCool", "pEm63a.myActTimMldCls", "pEm63a.myActTimMldOpn", "pEm63a.myActTimEject"]
# Painéis novos (IMMdata, ex.: SPEED208 V4.05) usam os nomes padrão do Euromap 63, sem o "my":
# valem quando o campo "my*" não existe no painel. Na SPEED208 vêm em segundos (fechamento 1,38).
PHASE_ALT = {
    "pEm63a.ActTimCool": "ColdLastTime",
    "pEm63a.ActTimMldCls": "ClampLastTime",
    "pEm63a.ActTimMldOpn": "OpenLastTime",
    "pEm63a.ActTimEject": "EjectLastTime",
}
STATUS_FIELDS = ["pEm63m.ActStsMach", "pEm63m.ActStsCyc", "pEm63m.SetCntCyc", "pEm63m.ActDescJob",
                 "pEm63m.AlarmCodeList", "pEm63m.ActAlarmText"]  # alarmes: só nos painéis com IMMdata
# Alarmes ativos do painel B&R (IMMdata.AlarmCodeList): uma tag por código, WarnBr<código>.
ALARM_PREFIX_BR = "WarnBr"
# Texto de cada código, como o painel mostra (vem em IMMdata.ActAlarmText: "23 2026-12-09 02:24:33 Molde Fechado").
BR_ALARM_TEXT: dict[int, str] = {}
_ALARM_LINE = re.compile(r"^\s*(\d+)\s+\d{4}-\d{2}-\d{2}\s+\d{1,2}:\d{2}(?::\d{2})?\s*(.*)$")


def br_alarm_label(tag: str) -> str | None:
    """Nome do alarme a partir da tag WarnBr<código>; None se a tag não for desse tipo."""
    if not tag.startswith(ALARM_PREFIX_BR):
        return None
    try:
        code = int(tag[len(ALARM_PREFIX_BR):])
    except ValueError:
        return None
    text = BR_ALARM_TEXT.get(code)
    return f"{text} (alarme {code})" if text else f"Alarme B&R {code}"


def active_alarms(raw: dict[str, object]) -> set[int]:
    """Códigos ativos (diferentes de zero) e, de quebra, guarda o texto de cada um."""
    codes: set[int] = set()
    for v in raw.get("pEm63m.AlarmCodeList") or []:
        n = _num(v)
        if n and n > 0:
            codes.add(int(n))
    for line in raw.get("pEm63m.ActAlarmText") or []:
        m = _ALARM_LINE.match(str(line or ""))
        if m and m.group(2).strip():
            BR_ALARM_TEXT[int(m.group(1))] = m.group(2).strip()[:120]
    return codes
MAX_ZONES = 5  # o painel do Monitor tem Zona 1..5


def _num(v):
    if isinstance(v, bool):
        return float(v)
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return float(str(v).strip())
    except (TypeError, ValueError):
        return None


def _phases_to_seconds(raw: dict[str, object], out: dict[str, object]) -> None:
    """Converte os tempos de fase para segundos quando o painel manda em milissegundos.

    Compara com o tempo total do ciclo (sempre em segundos no Euromap 63): se a soma das fases
    passa de 5x o ciclo, so pode estar em ms. Sem ciclo conhecido, uma fase acima de 300 "s" tambem.
    """
    names = {**{f: SIMPLE[f] for f in PHASE_FIELDS}, **PHASE_ALT}
    phases = {tag for f, tag in names.items() if f in raw and out.get(tag) is not None}
    if not phases:
        return
    values = [out[t] for t in phases]
    cycle = out.get("CycleMonitor") or 0
    in_ms = sum(values) > 5 * cycle if cycle > 0 else max(values) > 300
    if in_ms:
        for tag in phases:
            out[tag] = round(out[tag] / 1000.0, 3)


def translate(raw: dict[str, object]) -> dict[str, object]:
    """Converte os campos Euromap 63 lidos para as tags internas do Monitor."""
    out: dict[str, object] = {}
    for field, tag in SIMPLE.items():
        if field in raw:
            out[tag] = _num(raw[field])
    for field, tag in PHASE_ALT.items():
        if field in raw and out.get(tag) is None:
            out[tag] = _num(raw[field])
    _phases_to_seconds(raw, out)
    count, bad = out.get("ProductionCount"), out.get("BadProduction")
    if count is not None:
        out["DefectCount"] = bad
        out["ProductionGoodCount"] = max(0.0, count - (bad or 0.0))
    out["ProductionCycle"] = out.get("CycleMonitor")
    target = _num(raw.get("pEm63m.SetCntCyc"))
    out["TargetProductionCount"] = target if target else None

    lists = {kind: raw.get(field) for field, kind in ZONE_ARRAYS.items()}
    switches = lists.get("switch") or []
    for i in range(MAX_ZONES):
        n = i + 1
        on = i < len(switches) and str(switches[i]).strip() not in ("0", "", "False", "false")

        def pick(kind):
            arr = lists.get(kind) or []
            return _num(arr[i]) if on and i < len(arr) else None

        out[f"TempZ{n}"] = pick("set")
        out[f"TempZ{n}Now"] = pick("act")
        out[f"MinTempZ{n}"] = pick("low")
        out[f"MaxTempZ{n}"] = pick("high")

    status = str(raw.get("pEm63m.ActStsMach") or "")
    out["MachineStatusText"] = status or None
    out["DeviceOnOff"] = 1.0
    out["ProductionStatus"] = 1.0 if status.lower().startswith(("prod", "auto")) else 0.0
    out[ALARM_ERROR] = 1.0 if status.lower() == "error" else 0.0
    return out


INTERNAL_TAGS = sorted(set(translate({}).keys()) | set(SIMPLE.values()) | {"DefectCount", "ProductionGoodCount"})


class Em63Source:
    """Le o Euromap 63 do painel B&R e entrega nos nomes internos do Monitor."""

    CHUNK = 200

    def __init__(self, url: str, fallback_namespace: int = 6):
        self.url = url
        self.fallback_ns = fallback_namespace
        self._client: Client | None = None
        self._ns = fallback_namespace
        self._fields: list[str] = []  # todos os campos pEm63a.* / pEm63m.* encontrados
        self._nodes: dict[str, object] = {}
        self._layout = ""                # "em63mapp" ou "immdata"
        self._raw: list[str] = []        # campos brutos para a tela Variaveis
        self._seen_alarms: set[int] = set()  # códigos de alarme do painel já vistos nesta conexão

    async def connect(self) -> None:
        client = Client(self.url, timeout=30, watchdog_intervall=30)
        await client.connect()
        self._client = client
        try:
            self._ns = await client.get_namespace_index(NS_URI)
        except Exception:
            self._ns = self.fallback_ns
        self._nodes = {}
        if self._layout == "immdata":  # os nos vem do browse: refaz depois de reconectar
            await self._browse_immdata()

    async def close(self) -> None:
        client, self._client = self._client, None
        if client is not None:
            await close_client(client)

    async def _browse_fields(self) -> list[str]:
        assert self._client is not None
        found: list[str] = []
        for struct in ("pEm63a", "pEm63m"):
            node = self._client.get_node(ua.NodeId(f"{PREFIX}{struct}", self._ns))
            try:
                children = await node.get_children()
            except Exception:
                continue
            for child in children:
                ident = child.nodeid.Identifier
                if isinstance(ident, str) and ident.startswith(PREFIX):
                    found.append(ident[len(PREFIX):])
        if found:
            self._layout = "em63mapp"
            self._raw = sorted(set(found))
            return self._raw
        return await self._browse_immdata()

    @staticmethod
    async def _child(node, name: str):
        """Filho pelo nome (sem depender do indice do namespace, que muda de painel para painel)."""
        for ch in await node.get_children():
            if (await ch.read_browse_name()).Name == name:
                return ch
        return None

    async def _browse_immdata(self) -> list[str]:
        """Layout dos paineis mais novos: PLC > Modules > :: > Global PV > IMMdata.<Campo>."""
        assert self._client is not None
        node = self._client.nodes.objects
        try:
            for name in ("PLC", "Modules", "::", "Global PV", "IMMdata"):
                node = await self._child(node, name)
                if node is None:
                    return []
            children = await node.get_children()
        except Exception:
            return []
        raw: list[str] = []
        for ch in children:
            name = (await ch.read_browse_name()).Name
            raw.append(f"IMMdata.{name}")
            # mesmo campo nos dois nomes que o resto do codigo usa (pEm63a/pEm63m)
            for alias in (f"pEm63a.{name}", f"pEm63m.{name}", f"IMMdata.{name}"):
                self._nodes[alias] = ch
        if not raw:
            return []
        self._layout = "immdata"
        self._raw = sorted(raw)
        names = [r[len("IMMdata."):] for r in self._raw]
        return sorted({f"pEm63a.{n}" for n in names} | {f"pEm63m.{n}" for n in names} | set(self._raw))

    async def list_tags(self) -> list[str]:
        if not self._fields:
            self._fields = await self._browse_fields()
            if not self._fields:
                raise RuntimeError("Nao achei os dados Euromap 63 no servidor OPC-UA (nem ::EM63Mapp nem "
                                   "Global PV/IMMdata). Nao e um painel B&R Euromap 63?")
        # tags internas + os campos brutos (para a tela Variaveis)
        return (INTERNAL_TAGS + [f"{ALARM_PREFIX_BR}{c}" for c in sorted(self._seen_alarms)]
                + [f"EM63.{f}" for f in self._raw])

    def _node(self, field: str):
        node = self._nodes.get(field)
        if node is None:
            assert self._client is not None and self._layout != "immdata", f"campo desconhecido: {field}"
            node = self._client.get_node(ua.NodeId(f"{PREFIX}{field}", self._ns))
            self._nodes[field] = node
        return node

    async def _read_fields(self, fields: list[str]) -> dict[str, object]:
        assert self._client is not None
        out: dict[str, object] = {}
        for i in range(0, len(fields), self.CHUNK):
            chunk = fields[i:i + self.CHUNK]
            try:
                values = await self._client.read_values([self._node(f) for f in chunk])
            except ua.UaStatusCodeError:
                # algum campo que o painel recusa: le um por um. Erro de rede (timeout, conexao
                # fechada) sobe direto, senao seriam dezenas de esperas de 30 s seguidas.
                values = []
                for f in chunk:
                    try:
                        values.append(await self._node(f).read_value())
                    except ua.UaStatusCodeError:
                        values.append(None)
            out.update(zip(chunk, values))
        return out

    async def read(self, tags: list[str]) -> dict[str, object]:
        raw_wanted = [t[5:] for t in tags if t.startswith("EM63.")]
        needed = set(SIMPLE) | set(PHASE_ALT) | set(ZONE_ARRAYS) | set(STATUS_FIELDS)
        known = set(self._fields) if self._fields else needed
        fields = sorted((needed & known) | set(raw_wanted))
        raw = await self._read_fields(fields)
        internal = translate(raw)
        out: dict[str, object] = {}
        if "pEm63m.AlarmCodeList" in raw:
            # Todos os códigos já vistos, pedidos ou não: um alarme novo também chega ao coletor.
            active = active_alarms(raw)
            self._seen_alarms |= active
            for code in self._seen_alarms:
                out[f"{ALARM_PREFIX_BR}{code}"] = 1.0 if code in active else 0.0
        for t in tags:
            if t.startswith("EM63."):
                v = raw.get(t[5:])
                out[t] = list(v) if isinstance(v, (list, tuple)) else v
            elif t in internal:
                out[t] = internal[t]
        return out
