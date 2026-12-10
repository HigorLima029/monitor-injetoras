"""Histórico de alteração de parâmetros."""

import pytest

from app.params import ParamTracker, is_candidate
from app.storage import Storage

@pytest.fixture
def storage(tmp_path):
    s = Storage(str(tmp_path / "h.db"))
    yield s
    s.close()


def test_quais_variaveis_sao_parametros():
    assert is_candidate("Clamp1Pres") and is_candidate("BackPress") and is_candidate("TempZ1")
    assert is_candidate("Inject Max Speed Set")
    for t in ("TempZ1Now", "CycTime Real", "ActMoldPres", "ProductionCount", "WarnRobotAlarm",
              "PieceCount", "WaterConsumption", "WiFiStatus", "InjPrs Sensor Real"):
        assert not is_candidate(t), t


def test_primeira_leitura_vira_base_e_registra_antes_depois(storage):
    p = ParamTracker(storage)
    base = {"Clamp1Pres": 80.0, "TempZ1": 240.0, "TempZ1Now": 238.2}
    assert p.on_full_read(0, base) == []  # base: não registra nada (o erro do iChen)
    p.on_full_read(60, base)
    p.on_full_read(120, base)
    ch = p.on_full_read(180, {**base, "TempZ1": 250.0, "TempZ1Now": 241.0})
    assert ch == [("TempZ1", 240.0, 250.0)]  # valor real (Now) não entra
    [row] = storage.param_changes(0)
    assert (row["tag"], row["old"], row["new"], row["ts"]) == ("TempZ1", "240", "250", 180)


def test_variavel_que_muda_o_tempo_todo_e_ignorada(storage):
    p = ParamTracker(storage)
    for i in range(12):  # "Accumulator" muda a cada leitura: é processo, não ajuste
        p.on_full_read(i * 60, {"Accumulator": float(i), "Clamp1Pres": 80.0})
    assert storage.param_changes(0) == []
    assert "Accumulator" in p.volatile


def test_reconectar_refaz_a_base(storage):
    p = ParamTracker(storage)
    for i in range(3):
        p.on_full_read(i * 60, {"BackPress": 10.0})
    p.reset()
    assert p.on_full_read(300, {"BackPress": 15.0}) == []  # mudou enquanto estava desconectado: vira base


def test_marcar_como_nao_parametro(storage):
    p = ParamTracker(storage)
    for i in range(3):
        p.on_full_read(i * 60, {"CoolTime": 10.0, "BackPress": 5.0})
    p.on_full_read(180, {"CoolTime": 12.0, "BackPress": 6.0})
    storage.set_param_ignored("CoolTime", True)
    assert [r["tag"] for r in storage.param_changes(0)] == ["BackPress"]  # some do histórico
    for i in range(4, 7):
        p.on_full_read(i * 60, {"CoolTime": 12.0, "BackPress": 6.0})
    p.on_full_read(420, {"CoolTime": 15.0, "BackPress": 6.0})
    assert [r["tag"] for r in storage.param_changes(0)] == ["BackPress"]  # nem registra mais
    storage.set_param_ignored("CoolTime", False)
    # volta a aparecer o que foi registrado antes de ignorar (o 12 -> 15 não foi gravado)
    assert sorted((r["tag"], r["new"]) for r in storage.param_changes(0)) == [("BackPress", "6"), ("CoolTime", "12")]
