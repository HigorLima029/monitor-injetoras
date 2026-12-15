"""Imagem de cada máquina (cards da lista): quem vê a máquina vê a imagem; só a conta mãe troca."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app import main
from app.machines import Machine, MachineStore
from app.manager import Fleet
from app.sources import SimulatedSource

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


@pytest.fixture
def img(tmp_path, monkeypatch, accounts):
    cfg = SimpleNamespace(
        machines_dir=str(tmp_path / "machines"), poll_seconds=1, full_poll_seconds=60,
        retention_days=7, vnc_control_timeout=300, ads_local_net_id="",
        imagens_dir=str(tmp_path / "imagens"))
    store = MachineStore(str(tmp_path / "m.db"))
    abc = accounts.add_client("ABC").id
    m1 = store.add(Machine(None, "Injetora 1", "demo", "10.0.0.1", client_id=abc)).id
    m2 = store.add(Machine(None, "Injetora 2", "demo", "10.0.0.2")).id
    fleet = Fleet(store, cfg, source_factory=lambda m: SimulatedSource(seed=2))
    monkeypatch.setattr(main.app.state, "fleet", fleet, raising=False)
    return SimpleNamespace(abc=abc, m1=m1, m2=m2, dir=tmp_path / "imagens")


def _put(c, mid, data=PNG, ctype="image/png"):
    return c.put(f"/api/machines/{mid}/image", content=data, headers={"Content-Type": ctype})


def test_mae_envia_e_todos_que_veem_a_maquina_veem_a_imagem(img, client_as):
    mae = client_as("mae")
    r = _put(mae, img.m1)
    assert r.status_code == 200 and r.json()["image_v"]
    lista = {m["id"]: m for m in mae.get("/api/machines").json()["machines"]}
    assert lista[img.m1]["image_v"] and lista[img.m2]["image_v"] is None
    cli = client_as("cliente", img.abc)
    assert cli.get("/api/machines").json()["machines"][0]["image_v"] == lista[img.m1]["image_v"]
    r = cli.get(f"/api/machines/{img.m1}/image")
    assert r.status_code == 200 and r.content == PNG
    assert client_as("tecnico").get(f"/api/machines/{img.m1}/image").status_code == 200


def test_cliente_de_outro_nao_ve_a_imagem(img, client_as):
    _put(client_as("mae"), img.m1)
    outro = client_as("cliente")
    assert outro.get(f"/api/machines/{img.m1}/image").status_code == 404


def test_so_a_mae_troca_ou_apaga(img, client_as):
    for c in (client_as("tecnico"), client_as("cliente", img.abc)):
        assert _put(c, img.m1).status_code == 403
        assert c.delete(f"/api/machines/{img.m1}/image").status_code == 403


def test_tipo_e_tamanho(img, client_as):
    mae = client_as("mae")
    assert _put(mae, img.m1, b"nao sou imagem", "image/png").status_code == 422
    assert _put(mae, img.m1, PNG, "text/plain").status_code == 422
    assert _put(mae, img.m1, b"\x89PNG\r\n\x1a\n" + b"0" * (5 * 1024 * 1024 + 1)).status_code == 413


def test_apagar_imagem_e_apagar_maquina(img, client_as):
    mae = client_as("mae")
    _put(mae, img.m1)
    assert mae.delete(f"/api/machines/{img.m1}/image").status_code == 204
    assert mae.get(f"/api/machines/{img.m1}/image").status_code == 404
    _put(mae, img.m2)
    assert mae.delete(f"/api/machines/{img.m2}").status_code == 204
    assert not any(img.dir.glob(f"maquina-{img.m2}.*"))
