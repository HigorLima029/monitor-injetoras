"""Moldes: cadastro, troca de molde com histórico e peças = ciclos x cavidades."""
import time

import pytest

from app.collector import Collector
from app.machines import Machine, MachineStore
from app.molds import Mold
from app.storage import Storage



@pytest.fixture
def store(tmp_path):
    s = MachineStore(str(tmp_path / "m.db"))
    s.add(Machine(None, "Inovance", "inovance", "192.168.10.118"))
    s.add(Machine(None, "JM208", "em63", "10.86.20.253"))
    yield s
    s.close()


def test_cadastro_de_molde_valida(store):
    m = store.add_mold(Mold(None, " 9000001 ", "Copinho", 16))
    assert (m.code, m.cavities, m.active_cavities) == ("9000001", 16, 16)  # ativas = todas
    with pytest.raises(ValueError):
        store.add_mold(Mold(None, "9000001", "repetido", 2))
    with pytest.raises(ValueError):
        store.add_mold(Mold(None, "X", "", 4, active_cavities=5))
    with pytest.raises(ValueError):
        store.add_mold(Mold(None, "Y", "", 0))
    with pytest.raises(ValueError):
        store.add_mold(Mold(None, "  ", "", 2))


def test_mudar_cavidades_mantem_todas_ativas(store):
    m = store.add_mold(Mold(None, "A", "", 8))
    assert store.update_mold(m.id, {"cavities": 16}).active_cavities == 16
    m2 = store.add_mold(Mold(None, "B", "", 8, active_cavities=7))
    assert store.update_mold(m2.id, {"cavities": 16}).active_cavities == 7  # tampada continua


def test_troca_de_molde_registra_historico(store):
    a = store.add_mold(Mold(None, "A", "Molde A", 2))
    b = store.add_mold(Mold(None, "B", "Molde B", 16))
    assert store.active_cavities(1) == 1  # sem molde: 1 peça por ciclo
    store.mount_mold(1, a.id, now=100)
    store.mount_mold(1, a.id, now=150)  # mesmo molde: não cria registro
    store.mount_mold(1, b.id, now=200)
    assert store.active_cavities(1) == 16
    hist = store.mold_history(1)
    assert [(h["mold_code"], h["mounted_at"], h["removed_at"]) for h in hist] == [
        ("B", 200, None), ("A", 100, 200)]
    store.mount_mold(1, None, now=300)  # retira o molde
    assert store.mounted_mold(1) is None and store.active_cavities(1) == 1
    assert store.mold_history(1)[0]["removed_at"] == 300


def test_molde_nao_pode_estar_em_duas_maquinas_nem_ser_apagado_montado(store):
    a = store.add_mold(Mold(None, "A", "", 2))
    store.mount_mold(1, a.id)
    with pytest.raises(ValueError):
        store.mount_mold(2, a.id)
    with pytest.raises(ValueError):
        store.delete_mold(a.id)
    store.mount_mold(1, None)
    store.delete_mold(a.id)
    assert store.get_mold(a.id) is None


def test_tampar_cavidade_do_molde_montado_abre_novo_registro(store):
    a = store.add_mold(Mold(None, "A", "", 16))
    store.mount_mold(1, a.id, now=100)
    store.update_mold(a.id, {"active_cavities": 15}, now=500)
    assert store.active_cavities(1) == 15
    hist = store.mold_history(1)
    assert [(h["active_cavities"], h["mounted_at"], h["removed_at"]) for h in hist] == [
        (15, 500, None), (16, 100, 500)]


def test_historico_continua_depois_de_editar_o_molde(store):
    a = store.add_mold(Mold(None, "A", "Antigo", 4))
    store.mount_mold(1, a.id, now=100)
    store.mount_mold(1, None, now=200)
    store.update_mold(a.id, {"name": "Novo"})
    assert store.mold_history(1)[0]["mold_name"] == "Antigo"  # foto de quando montou


class _Src:
    pass


def _collector(tmp_path, cav):
    storage = Storage(str(tmp_path / "h.db"))
    return Collector(_Src(), storage, cavities=lambda: cav["n"]), storage


def test_pecas_somam_ciclos_vezes_cavidades_do_momento(tmp_path):
    cav = {"n": 2}
    c, storage = _collector(tmp_path, cav)
    t = time.time()
    c._apply(t, {"ProductionCount": 1000.0})  # primeira leitura: não soma nada
    c._apply(t + 1, {"ProductionCount": 1010.0})  # +10 ciclos x 2
    cav["n"] = 16  # troca de molde
    c._apply(t + 2, {"ProductionCount": 1015.0})  # +5 ciclos x 16
    assert c.piece_count == 10 * 2 + 5 * 16
    assert c.values["PieceCount"] == 100
    c._apply(t + 3, {"ProductionCount": 0.0})  # contador zerado: não soma
    c._apply(t + 4, {"ProductionCount": 50000.0})  # salto falso vindo de 0: não soma
    c._apply(t + 5, {"ProductionCount": 50001.0})
    assert c.piece_count == 100 + 16
    per = storage.increments("PieceCount", t - 10, 3600, raw=True)
    assert sum(v for _, v in per) == 116


def test_total_de_pecas_continua_depois_de_reiniciar(tmp_path):
    cav = {"n": 4}
    c, storage = _collector(tmp_path, cav)
    t = time.time()
    c._apply(t, {"ProductionCount": 10.0})
    c._apply(t + 1, {"ProductionCount": 12.0})
    assert c.piece_count == 8
    c2 = Collector(_Src(), storage, cavities=lambda: 4)
    assert c2.piece_count == 8  # não volta a zero (nem dá salto) ao reconectar


def test_producao_por_hora_usa_pecas_e_cai_nos_ciclos_no_historico_antigo(tmp_path):
    from app.main import _pieces_per_bucket

    storage = Storage(str(tmp_path / "p.db"))
    # hora 1: só o contador da máquina (antes dos moldes); hora 2: com PieceCount (x16)
    storage.add_samples(3600 * 1 + 1, {"ProductionCount": 100.0})
    storage.add_samples(3600 * 1 + 9, {"ProductionCount": 110.0})
    storage.add_samples(3600 * 2 + 1, {"ProductionCount": 110.0, "PieceCount": 0.0})
    storage.add_samples(3600 * 2 + 9, {"ProductionCount": 115.0, "PieceCount": 80.0})
    per = dict((b, v) for b, v in _pieces_per_bucket(storage, 0, 3600))
    assert per[3600] == 10 and per[7200] == 80


# ---- um catálogo de moldes por cliente --------------------------------------------
def test_codigo_unico_dentro_de_cada_cliente(store):
    store.add_mold(Mold(None, "M-01", client_id=1))
    store.add_mold(Mold(None, "M-01", client_id=2))  # outro cliente: pode repetir o código
    with pytest.raises(ValueError, match="já existe"):
        store.add_mold(Mold(None, "M-01", client_id=1))
    store.add_mold(Mold(None, "M-01"))  # sem cliente (equipe)
    with pytest.raises(ValueError, match="já existe"):
        store.add_mold(Mold(None, "M-01"))


def test_lista_de_moldes_por_cliente(store):
    store.add_mold(Mold(None, "A", client_id=1))
    store.add_mold(Mold(None, "B", client_id=2))
    store.add_mold(Mold(None, "C"))
    assert [m.code for m in store.list_molds(client_id=1)] == ["A"]
    assert [m.code for m in store.list_molds()] == ["A", "B", "C"]


def test_banco_antigo_ganha_cliente_nos_moldes(tmp_path):
    """Tabela da main (código único no Monitor inteiro): vira código único por cliente; o molde
    montado numa máquina passa para o cliente dela, os outros ficam sem cliente."""
    import sqlite3
    path = str(tmp_path / "old.db")
    con = sqlite3.connect(path)
    con.executescript(
        "CREATE TABLE molds (id INTEGER PRIMARY KEY AUTOINCREMENT, code TEXT NOT NULL UNIQUE, "
        "name TEXT NOT NULL DEFAULT '', cavities INTEGER NOT NULL DEFAULT 1, "
        "active_cavities INTEGER NOT NULL DEFAULT 1, notes TEXT NOT NULL DEFAULT '', std_cycle REAL);"
        "INSERT INTO molds(code, cavities, active_cavities) VALUES ('M-01', 4, 4), ('M-02', 2, 2);")
    con.close()
    st = MachineStore(path)
    mid = st.add(Machine(None, "Inj", "demo", "127.0.0.1", client_id=5)).id
    st.close()
    # montagem feita na main (antes do cliente nos moldes): gravada direto, como estaria no banco
    con = sqlite3.connect(path)
    assert "client_id" in {r[1] for r in con.execute("PRAGMA table_info(molds)")}
    con.execute("INSERT INTO mold_mounts(machine_id, mold_id, mold_code, active_cavities, mounted_at) "
                "SELECT ?, id, code, active_cavities, 1 FROM molds WHERE code='M-01'", (mid,))
    con.commit()
    con.close()
    st = MachineStore(path)
    by_code = {m.code: m for m in st.list_molds()}
    assert by_code["M-01"].client_id == 5 and by_code["M-02"].client_id is None
    assert st.mounted_mold(mid)["mold_code"] == "M-01"  # montagem preservada
    st.add_mold(Mold(None, "M-01", client_id=9))  # código antigo agora repete em outro cliente
    st.close()


def test_molde_so_monta_em_maquina_do_mesmo_cliente(tmp_path):
    st = MachineStore(str(tmp_path / "c.db"))
    m1 = st.add(Machine(None, "Do cliente 1", "demo", "127.0.0.1", client_id=1)).id
    prep = st.add(Machine(None, "Em preparação", "demo", "127.0.0.2")).id
    do1 = st.add_mold(Mold(None, "A", client_id=1)).id
    do2 = st.add_mold(Mold(None, "B", client_id=2)).id
    sem = st.add_mold(Mold(None, "C")).id
    assert st.mount_mold(m1, do1)["mold_code"] == "A"
    for mold in (do2, sem):
        with pytest.raises(ValueError, match="outro cliente"):
            st.mount_mold(m1, mold)
    assert st.mount_mold(prep, sem)["mold_code"] == "C"  # em preparação: molde sem cliente
    with pytest.raises(ValueError, match="outro cliente"):
        st.mount_mold(prep, do2)
    st.close()
