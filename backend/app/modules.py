"""Módulos que a conta mãe liga ou desliga por cliente.

A base (Visão geral, Temperaturas, Produção, Alarmes) é sempre liberada e não aparece aqui.
Cada módulo tem uma chave (gravada no cadastro do cliente) e o nome que aparece na tela.
Conta mãe e técnico sempre têm todos; a trava vale só para os usuários do cliente.
"""
from __future__ import annotations

MODULES: tuple[dict, ...] = (
    {"key": "paradas", "label": "Paradas"},
    {"key": "oee", "label": "OEE"},
    {"key": "parametros", "label": "Parâmetros"},
    {"key": "relatorios", "label": "Relatórios"},
    {"key": "variaveis", "label": "Variáveis"},
    {"key": "chen", "label": "Senhora Chen"},
    {"key": "biblioteca", "label": "Manuais e vídeos"},
    {"key": "tela", "label": "Tela ao vivo"},
    {"key": "perifericos", "label": "Periféricos"},
    {"key": "moldes", "label": "Moldes"},
    {"key": "ordens", "label": "Ordens"},
    {"key": "fabrica", "label": "Painel da fábrica"},
    {"key": "comparar", "label": "Comparar"},
)
ALL: tuple[str, ...] = tuple(m["key"] for m in MODULES)
LABEL = {m["key"]: m["label"] for m in MODULES}
MODULO_BLOQUEADO = "Módulo não liberado para este cliente."


def normalize(keys) -> tuple[str, ...]:
    """Chaves válidas, sem repetição, na ordem da lista. Chave desconhecida: ValueError."""
    wanted = set(keys or ())
    unknown = wanted - set(ALL)
    if unknown:
        raise ValueError(f"Módulo desconhecido: {', '.join(sorted(unknown))}.")
    return tuple(k for k in ALL if k in wanted)
