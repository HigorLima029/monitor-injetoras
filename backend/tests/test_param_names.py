"""Nomes dos parâmetros em português."""
import json
from pathlib import Path

import pytest

from app import param_names
from app.param_names import param_help, param_label
from app.params import is_candidate
from app.tags import humanize


@pytest.mark.parametrize("tag,label", [
    ("BackPress", "Contrapressão"),
    ("Hold1Pres", "Recalque, estágio 1: pressão"),
    ("Inject2Speed", "Injeção, estágio 2: velocidade"),
    ("InjectB2Speed", "Injeção (unidade B), estágio 2: velocidade"),
    ("Plast3BackPres", "Dosagem, estágio 3: contrapressão"),
    ("CoolTime", "Tempo de resfriamento"),
    ("TempZ3", "Zona 3: temperatura ajustada"),
    ("MaxTempNozzle", "Bico: limite máximo de temperatura"),
    ("ClampLpPres", "Fechamento em baixa pressão: pressão"),
    ("EjectOut1Pos", "Extrator, avanço, estágio 1: posição"),
    ("NozzBackSpeed", "Unidade de injeção, recuo: velocidade"),
    ("CoreAInPres", "Macho A, entrada: pressão"),
    ("DecompBefPos", "Descompressão antes da dosagem: posição"),
    ("Timer14", "Temporizador 14"),
    ("TorsArgClamp3", humanize("TorsArgClamp3")),  # sem certeza: não inventa
])
def test_nomes(tag, label):
    assert param_label(tag) == label


def test_cobre_a_maior_parte_e_nao_repete_nome():
    tags = [t for t in json.loads((Path(param_names.__file__).parent / "demo_recipe.json").read_text()) if is_candidate(t)]
    feitos = {t: param_label(t) for t in tags if param_label(t) != humanize(t)}
    assert len(feitos) / len(tags) > 0.8
    assert len(set(feitos.values())) == len(feitos)  # dois parâmetros nunca com o mesmo nome


def test_explicacao():
    assert "rosca" in param_help("BackPress") and "encolhimento" in param_help("Hold1Pres")
    assert param_help("TorsArgClamp3") is None
