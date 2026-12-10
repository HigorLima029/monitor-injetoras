"""OEE: disponibilidade x desempenho x qualidade."""
from datetime import datetime

import pytest

from app import oee
from app.machines import Machine, MachineStore
from app.molds import Mold
from app.storage import Storage


@pytest.fixture
def env(tmp_path):
    store = MachineStore(str(tmp_path / "m.db"))
    store.add(Machine(None, "M1", "demo", "x"))
    st = Storage(str(tmp_path / "h.db"))
    yield store, st
    st.close()
    store.close()


def _produce(st, start, end, cycle, every=10, count0=1000.0, bad_every=None):
    """Grava leituras a cada `every` s com o contador subindo 1 a cada `cycle` s."""
    t, count, bad = start, count0, 5.0
    while t <= end:
        n = count0 + int((t - start) // cycle)
        if bad_every and n != count and int(n - count0) % bad_every == 0:
            bad += 1
        count = n
        st.add_samples(t, {"ProductionCount": float(count), "BadProduction": bad})
        t += every
    return count


def test_oee_completo(env):
    store, st = env
    mold = store.add_mold(Mold(None, "A", "", 1, std_cycle=10.0))
    store.mount_mold(1, mold.id, now=0)
    # 1 h lendo; ciclo real 12 s (padrão 10 s); parada não planejada de 600 s e planejada de 600 s
    _produce(st, 0, 3600, 12)
    st.start_stop(1000, "falha", ended=1600)
    st.start_stop(2000, "intervalo", ended=2600)
    r = oee.compute(st, store, 1, 0, 3600, now=4000)
    assert r["monitored_seconds"] == 3600
    assert r["planned_seconds"] == 3000 and r["run_seconds"] == 2400
    assert r["availability"] == pytest.approx(0.8)
    assert r["performance"] == pytest.approx(r["cycles"] * 10 / 2400, rel=1e-3)
    assert r["quality"] == 1.0  # refugo não subiu
    assert r["oee"] == pytest.approx(0.8 * min(r["performance"], 1) * 1.0, rel=1e-3)


def test_sem_ciclo_padrao_nao_tem_desempenho_nem_oee(env):
    store, st = env
    _produce(st, 0, 1800, 12)  # sem molde montado
    r = oee.compute(st, store, 1, 0, 1800, now=2000)
    assert r["availability"] == 1.0 and r["performance"] is None and r["oee"] is None
    assert any("ciclo padrão" in w for w in r["warnings"])


def test_lacuna_sem_leitura_fica_fora(env):
    store, st = env
    _produce(st, 0, 600, 12)
    _produce(st, 3000, 3600, 12, count0=1050)  # 40 min sem leitura no meio
    r = oee.compute(st, store, 1, 0, 3600, now=4000)
    assert r["monitored_seconds"] == 1200


def test_sem_comunicacao_sai_do_tempo_planejado(env):
    store, st = env
    _produce(st, 0, 3600, 12)
    st.start_stop(0, "sem_comunicacao", ended=600)
    r = oee.compute(st, store, 1, 0, 3600, now=4000)
    assert r["planned_seconds"] == 3000 and r["availability"] == 1.0
    assert any("sem comunicação" in w for w in r["warnings"])


def test_qualidade_com_refugo(env):
    store, st = env
    _produce(st, 0, 3600, 10, bad_every=10)  # 1 a cada 10 é refugo
    r = oee.compute(st, store, 1, 0, 3600, now=4000)
    assert r["quality"] == pytest.approx(0.9, abs=0.02)


def test_turnos():
    assert oee.parse_shifts("06:00-14:00, 14:00-22:00; 22:00-06:00") == [(360, 840), (840, 1320), (1320, 360)]
    for bad in ("6-14", "25:00-02:00", "08:00-08:00"):
        with pytest.raises(ValueError):
            oee.parse_shifts(bad)
    sh = oee.parse_shifts("06:00-14:00, 14:00-22:00, 22:00-06:00")
    night = datetime(2026, 11, 30, 2, 30).timestamp()
    s, e, label = oee.current_shift(sh, night)
    assert label == "22:00–06:00" and datetime.fromtimestamp(s).day == 29 and datetime.fromtimestamp(e).hour == 6
    assert oee.current_shift(oee.parse_shifts("08:00-17:00"), datetime(2026, 11, 30, 20).timestamp()) is None


def test_turno_invalido_no_cadastro(env):
    store, _ = env
    with pytest.raises(ValueError):
        store.update(1, {"shifts": "8h às 17h"})
    assert store.update(1, {"shifts": " 06:00-14:00 ; 14:00-22:00 "}).shifts == "06:00-14:00, 14:00-22:00"


def test_motivos_planejados_padrao(env):
    store, _ = env
    assert store.planned_reason_codes() == {"intervalo", "manutencao", "desligada"}
    store.update_reason("troca_molde", planned=True)
    assert "troca_molde" in store.planned_reason_codes()


def test_ciclo_padrao_no_molde(env):
    store, _ = env
    with pytest.raises(ValueError):
        store.add_mold(Mold(None, "X", "", 2, std_cycle=0))
    m = store.add_mold(Mold(None, "B", "", 2, std_cycle=12))
    store.mount_mold(1, m.id, now=10)
    store.update_mold(m.id, {"std_cycle": 11.5}, now=20)  # muda o padrão: novo trecho no histórico
    assert [h["std_cycle"] for h in store.mold_history(1)] == [11.5, 12.0]


def test_pecas_usam_as_cavidades_de_cada_trecho(env):
    store, st = env
    a = store.add_mold(Mold(None, "A", "", 2, std_cycle=12.0))
    b = store.add_mold(Mold(None, "B", "", 16, std_cycle=12.0))
    store.mount_mold(1, a.id, now=0)
    store.mount_mold(1, b.id, now=1800)
    _produce(st, 0, 3600, 12)
    r = oee.compute(st, store, 1, 0, 3600, now=4000)
    c1 = oee.increase(st, "ProductionCount", 0, 1800)
    c2 = oee.increase(st, "ProductionCount", 1800, 3600)
    assert r["pieces"] == round(c1 * 2 + c2 * 16)
