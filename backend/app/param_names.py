"""Nome em português dos parâmetros da injetora, a partir do nome da variável no painel.

Os nomes seguem um padrão (Hold1Pres = recalque, estágio 1, pressão), então regras cobrem
quase tudo. O que o nome não explica (Timer14) fica genérico: nada de inventar. Sem unidades,
que ainda precisam ser conferidas no painel.
"""
from __future__ import annotations

import re

from .tags import KPI_META, humanize

_WHAT = {"Pos": "posição", "Pres": "pressão", "Press": "pressão", "Speed": "velocidade", "Time": "tempo",
         "BackPres": "contrapressão", "Limit": "limite", "Mode": "modo", "EndPos": "posição final",
         "StartPos": "posição inicial"}
_W = "BackPres|EndPos|StartPos|Press|Pres|Pos|Speed|Time|Limit|Mode"

_FIXED = {
    "BackPress": "Contrapressão", "BackPressureStageSelect": "Contrapressão: número de estágios",
    "CoolTime": "Tempo de resfriamento", "ColdMode": "Resfriamento: modo",
    "SuckBack": "Descompressão (sucção)", "HoldChange": "Troca para recalque: modo",
    "HoldChangePos": "Troca para recalque: posição", "HoldChangeMaxPress": "Troca para recalque: pressão máxima",
    "HoldPresStageSelect": "Recalque: número de estágios", "InjectionStageSelect": "Injeção: número de estágios",
    "PlastStageSelect": "Dosagem: número de estágios", "ClampStageSelect": "Fechamento: número de estágios",
    "EjectInStageSelect": "Extrator, recuo: número de estágios",
    "EjectOutStageSelect": "Extrator, avanço: número de estágios",
    "InjectionPres": "Injeção: pressão", "PlastMode": "Dosagem: modo", "PlastMaxSpeed": "Dosagem: velocidade máxima",
    "EjectMode": "Extrator: modo", "EjectStartPos": "Extrator: posição de início",
    "EjectBackTime": "Extrator: tempo de recuo", "EjectConfirm": "Extrator: confirmação",
    "TempNozzle": "Bico: temperatura ajustada", "TempOil": "Óleo: temperatura ajustada",
    "MoldCavity": "Molde: número de cavidades", "MoldNumber": "Molde: número", "MoldHiPres": "Molde: alta pressão",
    "MoldLoPres": "Molde: baixa pressão", "LpProtect": "Proteção do molde (baixa pressão)",
    "NozzAdvanceMode": "Unidade de injeção: modo de avanço", "HoldMoveSpeed": "Recalque: velocidade de avanço",
    "AutoPurge": "Purga automática", "AutoStop": "Parada automática", "AutoDoorClose": "Porta: fechamento automático",
    "DoorOpenTime": "Porta: tempo aberta", "AutoForceAdj": "Força de fechamento: ajuste automático",
    "HydraulicMoldAdj": "Ajuste hidráulico do molde", "Preheat": "Pré-aquecimento", "KeepWarm": "Manter aquecido",
    "Robot": "Robô", "Airblow": "Sopro de ar", "GasInj": "Injeção a gás", "FastInj": "Injeção rápida",
    "FastPlast": "Dosagem rápida", "FastClamp": "Fechamento rápido", "ShutOffNozzle": "Bico valvulado",
    "Accumulator": "Acumulador", "ClosedLoopMode": "Malha fechada: modo", "QualityControl": "Controle de qualidade",
    "RemoteStop": "Parada remota", "EmptyBarrel": "Esvaziar canhão", "CoreInKeep": "Machos: manter dentro",
    "HotRunnerHighAlarm": "Câmara quente: alarme de temperatura alta",
    "HotRunnerLowAlarm": "Câmara quente: alarme de temperatura baixa",
    "ScrewColdProtectTIme": "Proteção de rosca fria: tempo",
    "ScrewColdProtectUserTIme": "Proteção de rosca fria: tempo do usuário",
}


def _part(z: str) -> str:
    return {"Nozzle": "Bico", "Oil": "Óleo"}.get(z) or f"Zona {z[1:]}"


def _stage(name: str):
    def f(m) -> str:
        d = m.groupdict()
        unit = " (unidade B)" if d.get("b") else ""
        dbl = " (dupla)" if d.get("dbl") else ""
        n = f", estágio {d['n']}" if d.get("n") else ""
        return f"{name}{unit}{n}: {_WHAT[d['w']]}{dbl}"
    return f


_ZONE = r"(?P<z>Nozzle|Oil|Z\d+)"
_RULES = [(re.compile(rf"^{p}$"), f) for p, f in [
    (rf"Inject(?P<b>B?)(?P<n>\d+)(?P<w>{_W})", _stage("Injeção")),
    (rf"Hold(?P<b>B?)(?P<n>\d+)(?P<w>{_W})", _stage("Recalque")),
    (rf"Plast(?P<b>B?)(?P<n>\d+)(?P<w>{_W})", _stage("Dosagem")),
    (rf"Clamp(?P<n>\d+)(?P<w>{_W})", _stage("Fechamento")),
    (rf"Open(?P<n>\d+)(?P<w>{_W})", _stage("Abertura")),
    (rf"ClampForce(?P<w>{_W})", _stage("Força de fechamento")),
    (rf"ClampHp(?P<w>{_W})", _stage("Fechamento em alta pressão")),
    (rf"ClampLp(?P<w>{_W})", _stage("Fechamento em baixa pressão")),
    (rf"EjectOut(?P<n>\d+)(?P<w>{_W})(?P<dbl>Dbl)?", _stage("Extrator, avanço")),
    (rf"EjectIn(?P<n>\d+)(?P<w>{_W})(?P<dbl>Dbl)?", _stage("Extrator, recuo")),
    (rf"DecompBef(?P<b>B?)(?P<w>{_W})", _stage("Descompressão antes da dosagem")),
    (rf"Decomp(?P<dbl>Dbl)?(?P<w>{_W})", _stage("Descompressão")),
    (rf"NozzFast(?P<dbl>Dbl)?(?P<w>{_W})", _stage("Unidade de injeção, avanço rápido")),
    (rf"NozzSlow(?P<dbl>Dbl)?(?P<w>{_W})", _stage("Unidade de injeção, avanço lento")),
    (rf"NozzAdvance(?P<n>\d+)(?P<w>{_W})", _stage("Unidade de injeção, avanço")),
    (rf"NozzBack(?P<n>\d*)(?P<dbl>Dbl)?(?P<w>{_W})", _stage("Unidade de injeção, recuo")),
    (rf"AutoPurgeInject(?P<dbl>Dbl)?(?P<w>{_W})", _stage("Purga automática, injeção")),
    (rf"AutoPurgePlast(?P<dbl>Dbl)?(?P<w>{_W})", _stage("Purga automática, dosagem")),
    (rf"AutoPurgeDecomp(?P<dbl>Dbl)?(?P<w>{_W})", _stage("Purga automática, descompressão")),
    (rf"Core(?P<c>[A-Z])(?P<d>In|Out)(?P<w>{_W})",
     lambda m: f"Macho {m['c']}, {'entrada' if m['d'] == 'In' else 'saída'}: {_WHAT[m['w']]}"),
    (rf"Air(?P<n>\d+)(?P<w>{_W})", lambda m: f"Sopro de ar {m['n']}: {_WHAT[m['w']]}"),
    (rf"Temp{_ZONE}", lambda m: f"{_part(m['z'])}: temperatura ajustada"),
    (rf"MaxTemp{_ZONE}", lambda m: f"{_part(m['z'])}: limite máximo de temperatura"),
    (rf"MinTemp{_ZONE}", lambda m: f"{_part(m['z'])}: limite mínimo de temperatura"),
    (rf"StandbyTemp{_ZONE}", lambda m: f"{_part(m['z'])}: temperatura de espera"),
    (rf"ColdStartTemp{_ZONE}", lambda m: f"{_part(m['z'])}: temperatura de partida a frio"),
    (rf"Duty{_ZONE}", lambda m: f"{_part(m['z'])}: potência do aquecimento"),
    (r"HotRunner(?P<n>\d+)", lambda m: f"Câmara quente, zona {m['n']}: temperatura ajustada"),
    (r"SeqInj(?P<d>On|Off)(?P<n>\d+)Pos",
     lambda m: f"Injeção sequencial, bico {m['n']}: posição para {'abrir' if m['d'] == 'On' else 'fechar'}"),
    (r"Timer(?P<n>\d+)", lambda m: f"Temporizador {m['n']}"),
]]

# O que o parâmetro faz, para quem não é da área. Vale o primeiro começo de nome que bater.
_HELP = [
    ("Contrapressão", "Resistência que a rosca enfrenta enquanto dosa; mais alta mistura melhor o material, mas esquenta e demora mais."),
    ("Troca para recalque", "Momento em que a máquina para de encher o molde e passa a só segurar a pressão."),
    ("Injeção sequencial", "Abre e fecha cada bico da câmara quente na hora certa durante o enchimento."),
    ("Injeção", "Fase em que o plástico derretido é empurrado para dentro do molde."),
    ("Recalque", "Pressão mantida depois de encher o molde, para compensar o encolhimento da peça."),
    ("Dosagem", "A rosca gira e derrete o material para o próximo ciclo."),
    ("Descompressão", "Pequeno recuo da rosca para aliviar a pressão e o bico não pingar."),
    ("Tempo de resfriamento", "Tempo com o molde fechado para a peça endurecer antes de sair."),
    ("Força de fechamento", "Força que mantém o molde fechado contra a pressão da injeção."),
    ("Fechamento", "Movimento de fechar o molde."),
    ("Abertura", "Movimento de abrir o molde."),
    ("Proteção do molde", "Fecha com pouca força no final, para não esmagar uma peça presa."),
    ("Extrator", "Pinos que empurram a peça para fora do molde."),
    ("Macho", "Parte móvel do molde que forma furos ou reentrâncias na peça."),
    ("Unidade de injeção", "Movimento do canhão para encostar o bico no molde ou se afastar dele."),
    ("Purga", "Limpeza do canhão, expulsando o material antigo."),
    ("Câmara quente", "Canais aquecidos dentro do molde, que mantêm o plástico derretido até a peça."),
    ("Bico", "Ponta do canhão, por onde o plástico entra no molde."),
    ("Óleo", "Óleo hidráulico que movimenta a máquina."),
    ("Zona", "Trecho aquecido do canhão, onde o material derrete."),
    ("Temporizador", "Tempo interno da máquina; a função exata aparece no painel."),
]


def param_label(tag: str) -> str:
    """Nome em português; se nenhuma regra servir, o nome original separado em palavras."""
    if tag in KPI_META:
        return KPI_META[tag]["label"]
    if tag in _FIXED:
        return _FIXED[tag]
    for rx, f in _RULES:
        m = rx.match(tag)
        if m:
            return f(m)
    return humanize(tag)


def param_help(tag: str) -> str | None:
    """Uma frase simples sobre o que o parâmetro faz (None se não houver)."""
    label = param_label(tag)
    if label == humanize(tag):
        return None
    return next((h for start, h in _HELP if label.startswith(start)), None)
