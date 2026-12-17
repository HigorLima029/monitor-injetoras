"""Aparência por cliente: logo e cores que a conta mãe escolhe para o ambiente de cada cliente.

- cores no formato #rrggbb (cor principal = botões e destaques; cor do menu = fundo do menu);
- logo PNG ou JPG pequeno (a tela já reduz antes de enviar); o servidor confere o tipo pelos bytes;
- quem vê o logo: a equipe (todos) e os usuários do próprio cliente; outro cliente não;
- só a conta mãe muda, e fica nos registros.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app import main
from app.accounts import AccountStore
from app.branding import MAX_LOGO_BYTES, normalize_color
from app.machines import Machine, MachineStore
from app.manager import Fleet
from app.sources import SimulatedSource

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
JPG = b"\xff\xd8\xff\xe0" + b"\x00" * 64


@pytest.fixture
def pa(tmp_path, monkeypatch, accounts):
    cfg = SimpleNamespace(
        machines_dir=str(tmp_path / "machines"), poll_seconds=1, full_poll_seconds=60,
        retention_days=7, vnc_control_timeout=300, ads_local_net_id="", imagens_dir=str(tmp_path / "img"))
    store = MachineStore(str(tmp_path / "m.db"))
    abc = accounts.add_client("ABC").id
    xyz = accounts.add_client("XYZ").id
    ma = store.add(Machine(None, "Injetora ABC", "demo", "10.0.0.1", client_id=abc)).id
    fleet = Fleet(store, cfg, source_factory=lambda m: SimulatedSource(seed=2))
    monkeypatch.setattr(main.app.state, "fleet", fleet, raising=False)
    return SimpleNamespace(abc=abc, xyz=xyz, ma=ma)


def test_normaliza_cor():
    assert normalize_color("#FF6A13") == "#ff6a13"
    assert normalize_color("ff6a13") == "#ff6a13"
    assert normalize_color("") is None and normalize_color(None) is None
    for ruim in ("red", "#fff", "#gggggg", "#ff6a13;}", "url(x)"):
        with pytest.raises(ValueError):
            normalize_color(ruim)


def test_cliente_comeca_no_padrao(pa, client_as):
    c = next(c for c in client_as("mae").get("/api/clients").json() if c["id"] == pa.abc)
    assert c["brand"] == {"primary": None, "menu": None, "logo_v": None}


def test_mae_muda_as_cores_e_fica_no_registro(pa, client_as, accounts):
    mae = client_as("mae")
    r = mae.put(f"/api/clients/{pa.abc}/brand", json={"primary": "#1E88E5", "menu": "102030"})
    assert r.status_code == 200
    assert r.json()["brand"]["primary"] == "#1e88e5" and r.json()["brand"]["menu"] == "#102030"
    assert mae.put(f"/api/clients/{pa.abc}/brand", json={"primary": "azul"}).status_code == 422
    # voltar ao padrão
    r = mae.put(f"/api/clients/{pa.abc}/brand", json={"primary": None, "menu": None})
    assert r.json()["brand"]["primary"] is None
    details = [e["detail"] for e in accounts.audit(limit=20)]
    assert any("aparência do cliente ABC" in d and "#1e88e5" in d for d in details), details


def test_so_a_mae_muda_a_aparencia(pa, client_as):
    for role, cid in (("tecnico", None), ("cliente", pa.abc)):
        u = client_as(role, cid)
        assert u.put(f"/api/clients/{pa.abc}/brand", json={"primary": "#123456"}).status_code == 403
        assert u.put(f"/api/clients/{pa.abc}/logo", content=PNG,
                     headers={"Content-Type": "image/png"}).status_code == 403
        assert u.delete(f"/api/clients/{pa.abc}/logo").status_code == 403


def test_logo_envia_ve_e_apaga(pa, client_as, accounts):
    mae = client_as("mae")
    r = mae.put(f"/api/clients/{pa.abc}/logo", content=PNG, headers={"Content-Type": "image/png"})
    assert r.status_code == 200 and r.json()["logo_v"]
    # equipe e o próprio cliente veem; outro cliente não
    for u in (mae, client_as("tecnico"), client_as("cliente", pa.abc)):
        g = u.get(f"/api/clients/{pa.abc}/logo")
        assert g.status_code == 200 and g.content == PNG and g.headers["content-type"] == "image/png"
        assert g.headers["x-content-type-options"] == "nosniff"
    assert client_as("cliente", pa.xyz).get(f"/api/clients/{pa.abc}/logo").status_code == 404
    # JPG troca o PNG
    assert mae.put(f"/api/clients/{pa.abc}/logo", content=JPG,
                   headers={"Content-Type": "image/jpeg"}).status_code == 200
    assert mae.get(f"/api/clients/{pa.abc}/logo").headers["content-type"] == "image/jpeg"
    assert mae.delete(f"/api/clients/{pa.abc}/logo").status_code == 204
    assert mae.get(f"/api/clients/{pa.abc}/logo").status_code == 404
    details = [e["detail"] for e in accounts.audit(limit=20)]
    assert any("logo do cliente ABC" in d for d in details), details


def test_logo_recusa_o_que_nao_e_png_nem_jpg(pa, client_as):
    mae = client_as("mae")
    url = f"/api/clients/{pa.abc}/logo"
    assert mae.put(url, content=b"<svg/>", headers={"Content-Type": "image/svg+xml"}).status_code == 422
    assert mae.put(url, content=b"<html>", headers={"Content-Type": "image/png"}).status_code == 422
    grande = b"\x89PNG\r\n\x1a\n" + b"\x00" * MAX_LOGO_BYTES
    assert mae.put(url, content=grande, headers={"Content-Type": "image/png"}).status_code == 413
    assert mae.put("/api/clients/9999/logo", content=PNG, headers={"Content-Type": "image/png"}).status_code == 404


def test_me_e_info_trazem_a_aparencia(pa, client_as, accounts):
    mae = client_as("mae")
    mae.put(f"/api/clients/{pa.abc}/brand", json={"primary": "#1e88e5"})
    mae.put(f"/api/clients/{pa.abc}/logo", content=PNG, headers={"Content-Type": "image/png"})
    b = client_as("cliente", pa.abc).get("/api/me").json()["brand"]
    assert b["primary"] == "#1e88e5" and b["logo_v"] and b["client_id"] == pa.abc
    assert client_as("tecnico").get("/api/me").json()["brand"] is None  # equipe: padrão Chen Hsong
    info = client_as("tecnico").get(f"/api/machines/{pa.ma}/info").json()
    assert info["client_brand"]["primary"] == "#1e88e5"  # para o "ver como o cliente"


def test_banco_antigo_ganha_a_coluna_de_aparencia(tmp_path):
    import sqlite3
    path = str(tmp_path / "acc.db")
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE clients (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE, "
                "active INTEGER NOT NULL DEFAULT 1, modules TEXT)")
    con.execute("INSERT INTO clients(name) VALUES ('Antigo')")
    con.commit()
    con.close()
    acc = AccountStore(path)
    c = acc.list_clients()[0]
    assert c.primary is None and c.menu is None
    acc.set_brand(c.id, "#112233", None)
    assert acc.get_client(c.id).primary == "#112233"
    acc.close()
