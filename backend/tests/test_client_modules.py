"""Módulos por cliente: a conta mãe escolhe o que cada cliente pode usar.

Base sempre liberada (Visão geral, Temperaturas, Produção, Alarmes). O resto é ligado por
cliente; desligado, o servidor recusa (403) para os usuários daquele cliente, mesmo digitando o
endereço. Conta mãe e técnico sempre veem tudo. Cliente novo criado pela tela começa só com a base;
os que já existiam ficam com tudo ligado.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app import main
from app.accounts import AccountStore
from app.machines import Machine, MachineStore
from app.manager import Fleet
from app.modules import ALL, MODULES, MODULO_BLOQUEADO
from app.sources import SimulatedSource


@pytest.fixture
def pa(tmp_path, monkeypatch, accounts):
    cfg = SimpleNamespace(
        machines_dir=str(tmp_path / "machines"), poll_seconds=1, full_poll_seconds=60,
        retention_days=7, vnc_control_timeout=300, ads_local_net_id="", imagens_dir=str(tmp_path / "img"))
    store = MachineStore(str(tmp_path / "m.db"))
    abc = accounts.add_client("ABC").id
    ma = store.add(Machine(None, "Injetora ABC", "demo", "10.0.0.1", client_id=abc)).id
    fleet = Fleet(store, cfg, source_factory=lambda m: SimulatedSource(seed=2))
    monkeypatch.setattr(main.app.state, "fleet", fleet, raising=False)
    return SimpleNamespace(abc=abc, ma=ma, fleet=fleet)


def _urls(mid):
    """Um endereço de leitura de cada módulo."""
    return {
        "paradas": f"/api/machines/{mid}/stops",
        "oee": f"/api/machines/{mid}/oee",
        "parametros": f"/api/machines/{mid}/param-changes",
        "relatorios": f"/api/machines/{mid}/export?hours=1",
        "variaveis": f"/api/machines/{mid}/tags",
        "chen": "/api/assistant/status",
        "biblioteca": "/api/biblioteca",
        "tela": f"/api/machines/{mid}/vnc/status",
        "perifericos": f"/api/machines/{mid}/peripherals/live",
        "moldes": "/api/molds",
        "ordens": "/api/orders",
        "fabrica": "/api/factory",
        "comparar": "/api/compare",
    }


def test_lista_de_modulos_cobre_todos_os_enderecos():
    assert set(ALL) == set(_urls(1))
    assert all(m["label"] for m in MODULES)


def test_cliente_antigo_tem_tudo_e_novo_pela_tela_so_a_base(pa, client_as, accounts):
    assert set(accounts.get_client(pa.abc).modules) == set(ALL)
    mae = client_as("mae")
    novo = mae.post("/api/clients", json={"name": "Barueri"}).json()
    assert novo["modules"] == []
    assert accounts.get_client(novo["id"]).modules == ()


def test_modulo_desligado_e_recusado_para_o_cliente(pa, client_as, accounts):
    cli = client_as("cliente", pa.abc)
    urls = _urls(pa.ma)
    for key, url in urls.items():
        assert cli.get(url).status_code != 403, key  # tudo ligado: nada recusado por módulo
    accounts.update_client(pa.abc, modules=[])
    for key, url in urls.items():
        r = cli.get(url)
        assert r.status_code == 403 and r.json()["detail"] == MODULO_BLOQUEADO, key
    # a base continua
    for url in (f"/api/machines/{pa.ma}/info", f"/api/machines/{pa.ma}/production",
                f"/api/machines/{pa.ma}/alarms", f"/api/machines/{pa.ma}/history?tags=TempZ1Now&hours=1"):
        assert cli.get(url).status_code == 200, url


def test_ligar_um_modulo_libera_so_ele(pa, client_as, accounts):
    cli = client_as("cliente", pa.abc)
    accounts.update_client(pa.abc, modules=["oee"])
    urls = _urls(pa.ma)
    assert cli.get(urls["oee"]).status_code == 200
    assert cli.get(urls["paradas"]).status_code == 403


def test_equipe_ve_tudo_mesmo_com_modulo_desligado(pa, client_as, accounts):
    accounts.update_client(pa.abc, modules=[])
    for role in ("mae", "tecnico"):
        u = client_as(role)
        for key, url in _urls(pa.ma).items():
            assert u.get(url).status_code != 403, (role, key)


def test_me_e_info_trazem_os_modulos(pa, client_as, accounts):
    accounts.update_client(pa.abc, modules=["oee", "chen"])
    cli = client_as("cliente", pa.abc)
    assert set(cli.get("/api/me").json()["modules"]) == {"oee", "chen"}
    assert set(client_as("tecnico").get("/api/me").json()["modules"]) == set(ALL)
    info = client_as("tecnico").get(f"/api/machines/{pa.ma}/info").json()
    assert set(info["client_modules"]) == {"oee", "chen"}  # para o "ver como o cliente"


def test_so_a_mae_muda_os_modulos_e_fica_no_registro(pa, client_as, accounts):
    tec = client_as("tecnico")
    assert tec.put(f"/api/clients/{pa.abc}", json={"modules": []}).status_code == 403
    mae = client_as("mae")
    assert mae.put(f"/api/clients/{pa.abc}", json={"modules": ["nao_existe"]}).status_code == 422
    r = mae.put(f"/api/clients/{pa.abc}", json={"modules": ["oee", "chen"]})
    assert r.status_code == 200 and set(r.json()["modules"]) == {"oee", "chen"}
    details = [e["detail"] for e in accounts.audit(limit=20)]
    assert any("módulos do cliente ABC" in d and "desligou" in d for d in details), details


def test_banco_antigo_ganha_a_coluna_com_tudo_ligado(tmp_path):
    import sqlite3
    path = str(tmp_path / "acc.db")
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE clients (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE, "
                "active INTEGER NOT NULL DEFAULT 1)")
    con.execute("INSERT INTO clients(name) VALUES ('Antigo')")
    con.commit()
    con.close()
    acc = AccountStore(path)
    assert set(acc.list_clients()[0].modules) == set(ALL)
    acc.close()
