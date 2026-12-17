"""Rotas da conta mãe: clientes, usuários e registros (auditoria). E trocar a própria senha."""
from __future__ import annotations

import time

import pytest

from app import main
from app.modules import ALL as ALL_MODULES
from app.machines import Machine, MachineStore
from app.manager import Fleet
from app.sources import SimulatedSource
from tests.conftest import SENHA_TESTE, HttpsClient, login_user


@pytest.fixture
def adm(tmp_path, monkeypatch, accounts):
    """Frota de teste com 2 máquinas: uma do cliente ABC e uma em preparação."""
    from types import SimpleNamespace

    cfg = SimpleNamespace(
        machines_dir=str(tmp_path / "machines"), poll_seconds=1, full_poll_seconds=60,
        retention_days=7, vnc_control_timeout=300, ads_local_net_id="")
    store = MachineStore(str(tmp_path / "m.db"))
    abc = accounts.add_client("ABC")
    m1 = store.add(Machine(None, "Injetora 1", "demo", "10.0.0.1", client_id=abc.id)).id
    m2 = store.add(Machine(None, "Injetora 2", "demo", "10.0.0.2")).id
    fleet = Fleet(store, cfg, source_factory=lambda m: SimulatedSource(seed=2))
    monkeypatch.setattr(main.app.state, "fleet", fleet, raising=False)
    return SimpleNamespace(abc=abc.id, m1=m1, m2=m2, store=store)


def test_so_mae_administra(adm, client_as):
    tec, cli = client_as("tecnico"), client_as("cliente", adm.abc)
    for c in (tec, cli):
        assert c.post("/api/clients", json={"name": "Novo"}).status_code == 403
        assert c.put(f"/api/clients/{adm.abc}", json={"name": "X"}).status_code == 403
        assert c.get("/api/users").status_code == 403
        assert c.post("/api/users", json={"username": "z", "name": "Z", "role": "tecnico",
                                          "password": "senha-forte-1"}).status_code == 403
        assert c.put("/api/users/1", json={"name": "X"}).status_code == 403
        assert c.post("/api/users/1/password", json={"password": "senha-forte-1"}).status_code == 403
        assert c.get("/api/audit").status_code == 403
    # o técnico vê a lista de clientes (filtro da lista de máquinas); o cliente não
    r = tec.get("/api/clients")
    assert r.status_code == 200
    assert {"id": adm.abc, "name": "ABC", "active": True, "machines": 1, "modules": list(ALL_MODULES),
            "brand": {"primary": None, "menu": None, "logo_v": None}} in r.json()
    assert cli.get("/api/clients").status_code == 403


def test_mae_cria_e_renomeia_cliente(adm, client_as, accounts):
    mae = client_as("mae")
    r = mae.post("/api/clients", json={"name": "  Plásticos XYZ "})
    assert r.status_code == 201 and r.json()["name"] == "Plásticos XYZ" and r.json()["machines"] == 0
    cid = r.json()["id"]
    assert mae.post("/api/clients", json={"name": "plásticos xyz"}).status_code == 422  # repetido
    assert mae.post("/api/clients", json={"name": "  "}).status_code == 422
    r = mae.put(f"/api/clients/{cid}", json={"name": "XYZ Plásticos"})
    assert r.status_code == 200 and r.json()["name"] == "XYZ Plásticos"
    assert mae.put("/api/clients/999", json={"name": "Nada"}).status_code == 404
    acoes = [a for a in accounts.audit() if a["action"] == "cadastro"]
    assert any("XYZ Plásticos" in a["detail"] for a in acoes)


def test_nao_cria_mae_pela_api(adm, client_as):
    mae = client_as("mae")
    r = mae.post("/api/users", json={"username": "outra", "name": "Outra", "role": "mae",
                                     "password": "senha-bem-forte-123"})
    assert r.status_code == 422
    assert r.json()["detail"] == "A conta mãe só é criada pelo comando do servidor."
    # nem promovendo alguém
    tec_id = mae.post("/api/users", json={"username": "tec", "name": "Téc", "role": "tecnico",
                                          "password": "senha-forte-1"}).json()["id"]
    r = mae.put(f"/api/users/{tec_id}", json={"role": "mae"})
    assert r.status_code == 422


def test_cria_usuarios_com_as_regras(adm, client_as, accounts):
    mae = client_as("mae")
    r = mae.post("/api/users", json={"username": "Maria", "name": "Maria", "role": "cliente",
                                     "password": "senha-forte-1", "client_id": adm.abc})
    assert r.status_code == 201
    u = r.json()
    assert u["username"] == "maria" and u["role"] == "cliente" and u["client_id"] == adm.abc
    assert u["client_name"] == "ABC"
    # cliente sem cliente, técnico com cliente, senha curta, login repetido
    for body in ({"username": "a1", "name": "A", "role": "cliente", "password": "senha-forte-1"},
                 {"username": "a2", "name": "A", "role": "tecnico", "password": "senha-forte-1",
                  "client_id": adm.abc},
                 {"username": "a3", "name": "A", "role": "tecnico", "password": "curta"},
                 {"username": "maria", "name": "A", "role": "tecnico", "password": "senha-forte-1"},
                 {"username": "a4", "name": "A", "role": "cliente", "password": "senha-forte-1",
                  "client_id": 999}):
        assert mae.post("/api/users", json=body).status_code == 422, body
    # a nova conta entra
    c = HttpsClient()
    c.portal = mae.portal
    login_user(c, accounts, "maria", "senha-forte-1")
    assert c.get("/api/me").json()["client_id"] == adm.abc


def test_resposta_sem_hash(adm, client_as, accounts):
    mae = client_as("mae")
    mae.post("/api/users", json={"username": "tec", "name": "Téc", "role": "tecnico",
                                 "password": "senha-secreta-99"})
    r = mae.get("/api/users")
    assert r.status_code == 200
    for u in r.json():
        assert set(u) == {"id", "username", "name", "role", "client_id", "client_name", "active",
                          "has_totp"}
    assert "senha-secreta-99" not in r.text and "scrypt" not in r.text
    mae_u = accounts.get_by_username("mae1")
    assert accounts.totp_secret(mae_u.id) not in r.text


def test_desativar_usuario_derruba_sessao(adm, client_as, accounts):
    mae = client_as("mae")
    tec = client_as("tecnico")
    uid = tec.get("/api/me").json()["id"]
    r = mae.put(f"/api/users/{uid}", json={"active": False})
    assert r.status_code == 200 and r.json()["active"] is False
    assert tec.get("/api/me").status_code == 401
    # a conta mãe não pode ser desativada
    mae_id = mae.get("/api/me").json()["id"]
    r = mae.put(f"/api/users/{mae_id}", json={"active": False})
    assert r.status_code == 403 and "conta mãe" in r.json()["detail"]
    assert mae.put("/api/users/999", json={"name": "X"}).status_code == 404


def test_mudar_cliente_do_usuario(adm, client_as, accounts):
    mae = client_as("mae")
    xyz = accounts.add_client("XYZ").id
    cli = client_as("cliente", adm.abc)
    uid = cli.get("/api/me").json()["id"]
    assert [m["id"] for m in cli.get("/api/machines").json()["machines"]] == [adm.m1]
    r = mae.put(f"/api/users/{uid}", json={"client_id": xyz})
    assert r.status_code == 200 and r.json()["client_name"] == "XYZ"
    assert cli.get("/api/machines").json()["machines"] == []  # o cliente agora é outro: não vê mais a máquina


def test_redefinir_senha_derruba_sessoes(adm, client_as, accounts):
    mae = client_as("mae")
    tec = client_as("tecnico")
    uid = tec.get("/api/me").json()["id"]
    assert mae.post(f"/api/users/{uid}/password", json={"password": "curta"}).status_code == 422
    r = mae.post(f"/api/users/{uid}/password", json={"password": "nova-senha-forte"})
    assert r.status_code == 204
    assert tec.get("/api/me").status_code == 401
    assert accounts.check_password("tecnico2", "nova-senha-forte") is not None
    assert all("nova-senha-forte" not in (a["detail"] or "") for a in accounts.audit())


def test_trocar_a_propria_senha_exige_a_atual(adm, client_as, accounts):
    cli = client_as("cliente", adm.abc)
    outro = HttpsClient()  # o mesmo usuário em outro navegador
    outro.portal = cli.portal
    login_user(outro, accounts, "cliente1")
    r = cli.post("/api/me/password", json={"current": "errada", "new": "nova-senha-forte"})
    # 403, não 401: senha atual errada não é "sessão encerrada" (o navegador não desloga)
    assert r.status_code == 403 and r.json()["detail"] == "Senha atual incorreta."
    assert cli.get("/api/me").status_code == 200
    r = cli.post("/api/me/password", json={"current": SENHA_TESTE, "new": "curta"})
    assert r.status_code == 422
    r = cli.post("/api/me/password", json={"current": SENHA_TESTE, "new": "nova-senha-forte"})
    assert r.status_code == 204
    assert cli.get("/api/me").status_code == 200  # este navegador continua logado
    assert outro.get("/api/me").status_code == 401  # os outros caem
    assert accounts.check_password("cliente1", "nova-senha-forte") is not None
    assert "senha_trocada" in [a["action"] for a in accounts.audit()]


def test_desativar_cliente_bloqueia_os_usuarios(adm, client_as, accounts):
    mae = client_as("mae")
    cli = client_as("cliente", adm.abc)
    assert mae.put(f"/api/clients/{adm.abc}", json={"active": False}).json()["active"] is False
    assert cli.get("/api/me").status_code == 401
    c = HttpsClient()
    c.portal = mae.portal
    r = c.post("/api/login", json={"username": "cliente2", "password": SENHA_TESTE})
    assert r.status_code == 401
    # reativar devolve o acesso sem mexer em cada usuário
    mae.put(f"/api/clients/{adm.abc}", json={"active": True})
    login_user(c, accounts, "cliente2")
    assert c.get("/api/me").status_code == 200


def test_auditoria_filtros(adm, client_as, accounts):
    mae = client_as("mae")
    cli = client_as("cliente", adm.abc)
    tec = client_as("tecnico")
    cli_id = cli.get("/api/me").json()["id"]
    cli.post(f"/api/machines/{adm.m1}/support", json={})
    accounts.log("teste", None, machine_id=adm.m2, detail="em preparação", now=time.time() - 3600)
    todos = mae.get("/api/audit").json()
    assert len(todos) >= 4 and todos[0]["time"] >= todos[-1]["time"]  # mais recentes primeiro
    so_cliente = mae.get("/api/audit", params={"user_id": cli_id}).json()
    assert so_cliente and all(a["user_name"] == "Cliente 2" for a in so_cliente)
    assert {a["action"] for a in mae.get("/api/audit", params={"client_id": adm.abc}).json()} \
        >= {"suporte_autorizado"}
    por_maquina = mae.get("/api/audit", params={"machine_id": adm.m2}).json()
    assert [a["detail"] for a in por_maquina] == ["em preparação"]
    recentes = mae.get("/api/audit", params={"since": time.time() - 600}).json()
    assert "em preparação" not in [a["detail"] for a in recentes]
    antigos = mae.get("/api/audit", params={"until": time.time() - 600}).json()
    assert [a["detail"] for a in antigos] == ["em preparação"]
    assert len(mae.get("/api/audit", params={"limit": 2}).json()) == 2
    assert mae.get("/api/audit", params={"limit": 5000}).status_code == 422
    assert tec.get("/api/audit").status_code == 403
