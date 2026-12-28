"""API pública (v1), passo 1: chaves de API (só a conta mãe gera) e a lista de máquinas.
O que importa aqui é o isolamento: a chave nunca enxerga mais do que o cliente dela."""
import time
from types import SimpleNamespace

import pytest

from app import main
from app.machines import Machine, MachineStore
from tests.conftest import HttpsClient

PUBLIC_MACHINE_FIELDS = {"id", "name", "online", "state", "active_alarms"}


@pytest.fixture
def v1(tmp_path, monkeypatch, accounts, client_as):
    from app.manager import Fleet
    from app.sources import SimulatedSource
    cfg = SimpleNamespace(machines_dir=str(tmp_path / "machines"), poll_seconds=1, full_poll_seconds=60,
                          retention_days=7, vnc_control_timeout=300, ads_local_net_id="")
    store = MachineStore(str(tmp_path / "m.db"))
    abc = accounts.add_client("ABC", modules=("oee", "paradas")).id
    xyz = accounts.add_client("XYZ", modules=("oee",)).id
    a1 = store.add(Machine(None, "ABC 1", "demo", "10.0.0.1", client_id=abc, vnc_view_password="segredo")).id
    a2 = store.add(Machine(None, "ABC 2", "demo", "10.0.0.2", client_id=abc)).id
    x1 = store.add(Machine(None, "XYZ 1", "demo", "10.0.0.3", client_id=xyz)).id
    prep = store.add(Machine(None, "Em preparação", "demo", "10.0.0.4")).id
    fleet = Fleet(store, cfg, source_factory=lambda m: SimulatedSource(seed=2))
    monkeypatch.setattr(main.app.state, "fleet", fleet, raising=False)
    from app import api_v1
    api_v1._hits.clear()
    mae = client_as("mae")
    return SimpleNamespace(mae=mae, abc=abc, xyz=xyz, a1=a1, a2=a2, x1=x1, prep=prep, accounts=accounts,
                           client_as=client_as)


def _key(v1, **body):
    body = {"name": "ERP do cliente", "client_id": v1.abc, "machines": "all", "modules": [], **body}
    r = v1.mae.post("/api/api-keys", json=body)
    assert r.status_code == 201, r.text
    return r.json()


@pytest.fixture
def raw(v1):
    """Cliente HTTP sem sessão (só a chave), no mesmo app já ligado."""
    c = HttpsClient()
    c.portal = v1.mae.portal
    return c


def test_chave_ve_so_as_maquinas_do_cliente_e_sem_dados_de_conexao(v1, raw):
    k = _key(v1)
    assert k["key"].startswith("chp_") and len(k["key"]) > 40
    r = raw.get("/api/v1/machines", headers={"Authorization": f"Bearer {k['key']}"})
    assert r.status_code == 200
    ms = r.json()["machines"]
    assert sorted(m["name"] for m in ms) == ["ABC 1", "ABC 2"]
    for m in ms:
        assert set(m) == PUBLIC_MACHINE_FIELDS  # nada de IP, porta, senha, tipo de conexão
    assert "10.0.0" not in r.text and "segredo" not in r.text


def test_chave_so_com_algumas_maquinas(v1, raw):
    k = _key(v1, machines=[v1.a2])
    ms = raw.get("/api/v1/machines", headers={"Authorization": f"Bearer {k['key']}"}).json()["machines"]
    assert [m["name"] for m in ms] == ["ABC 2"]


def test_maquina_de_outro_cliente_ou_sem_cliente_nao_entra_na_chave(v1):
    for bad in ([v1.x1], [v1.prep], [v1.a1, v1.x1]):
        r = v1.mae.post("/api/api-keys", json={"name": "x", "client_id": v1.abc, "machines": bad, "modules": []})
        assert r.status_code == 422


def test_modulo_que_o_cliente_nao_tem_nao_entra_na_chave(v1):
    r = v1.mae.post("/api/api-keys", json={"name": "x", "client_id": v1.xyz, "machines": "all", "modules": ["paradas"]})
    assert r.status_code == 422


def test_sem_chave_chave_errada_revogada_ou_vencida(v1, raw):
    assert raw.get("/api/v1/machines").status_code == 401
    assert raw.get("/api/v1/machines", headers={"Authorization": "Bearer chp_inventada"}).status_code == 401
    k = _key(v1)
    h = {"Authorization": f"Bearer {k['key']}"}
    assert raw.get("/api/v1/machines", headers=h).status_code == 200
    assert v1.mae.delete(f"/api/api-keys/{k['id']}").status_code == 204
    assert raw.get("/api/v1/machines", headers=h).status_code == 401
    old = _key(v1, expires_days=30)
    v1.accounts._conn.execute("UPDATE api_keys SET expires=? WHERE id=?", (time.time() - 1, old["id"]))
    assert raw.get("/api/v1/machines", headers={"Authorization": f"Bearer {old['key']}"}).status_code == 401


def test_chave_nao_abre_as_rotas_internas(v1, raw):
    k = _key(v1)
    h = {"Authorization": f"Bearer {k['key']}"}
    for path in ("/api/machines", "/api/me", "/api/clients", "/api/audit", f"/api/machines/{v1.a1}/live"):
        assert raw.get(path, headers=h).status_code == 401, path


def test_so_a_conta_mae_gera_lista_e_revoga(v1):
    k = _key(v1)
    for role in ("tecnico", "cliente"):
        c = v1.client_as(role, v1.abc if role == "cliente" else None)
        assert c.post("/api/api-keys", json={"name": "x", "client_id": v1.abc, "machines": "all", "modules": []}).status_code == 403
        assert c.get("/api/api-keys").status_code == 403
        assert c.delete(f"/api/api-keys/{k['id']}").status_code == 403


def test_lista_nao_mostra_a_chave_inteira(v1):
    k = _key(v1)
    rows = v1.mae.get("/api/api-keys").json()["keys"]
    assert len(rows) == 1 and k["key"] not in str(rows)
    assert rows[0]["prefix"] == k["key"][:12] and rows[0]["client_name"] == "ABC" and rows[0]["last_used"] is None
    assert any(a["action"] == "api_chave" for a in v1.accounts.audit(limit=20))


def test_ultimo_uso_e_registro(v1, raw):
    k = _key(v1)
    raw.get("/api/v1/machines", headers={"Authorization": f"Bearer {k['key']}"})
    assert v1.mae.get("/api/api-keys").json()["keys"][0]["last_used"] is not None


def test_limite_de_chamadas(v1, raw, monkeypatch):
    from app import api_v1
    monkeypatch.setattr(api_v1, "RATE_PER_MIN", 3)
    h = {"Authorization": f"Bearer {_key(v1)['key']}"}
    codes = [raw.get("/api/v1/machines", headers=h).status_code for _ in range(4)]
    assert codes == [200, 200, 200, 429]


def test_documentacao_so_com_as_rotas_v1(v1, raw):
    spec = raw.get("/api/v1/openapi.json").json()
    assert spec["info"]["title"] == "CH Pulse API"
    assert spec["paths"] and all(p.startswith("/api/v1/") for p in spec["paths"])
    assert raw.get("/api/v1/docs").status_code == 200


def test_toda_rota_v1_exige_a_chave():
    """Rota nova em /api/v1 sem a dependência da chave ficaria aberta (o middleware de sessão não
    cobre /api/v1): este teste pega isso."""
    from app import api_v1
    for r in api_v1.v1.routes:
        deps = [d.call for d in r.dependant.dependencies]
        assert api_v1.api_key in deps, r.path
    for r in main.app.routes:
        path = getattr(r, "path", "")
        if path.startswith("/api/v1/") and path not in ("/api/v1/openapi.json", "/api/v1/docs"):
            assert r in api_v1.v1.routes, path


def test_sessao_do_navegador_nao_abre_a_v1(v1):
    assert v1.mae.get("/api/v1/machines").status_code == 401  # só chave, nunca cookie


def test_mensagem_ajuda_quem_errou_o_cabecalho(v1, raw):
    """Sem "Bearer" (ou sem cabeçalho) diz como mandar; chave que não vale continua genérica."""
    k = _key(v1)["key"]
    for h in ({}, {"Authorization": k}, {"Autorization": f"Bearer {k}"}):
        r = raw.get("/api/v1/machines", headers=h)
        assert r.status_code == 401 and "Authorization: Bearer chp_" in r.json()["detail"]
    r = raw.get("/api/v1/machines", headers={"Authorization": "Bearer chp_inventada"})
    assert r.status_code == 401 and r.json()["detail"] == "Chave inválida, revogada ou vencida."
