"""Modo demo: conta mãe própria, com senha e 2º fator aleatórios impressos só no terminal."""
from __future__ import annotations

import time

from app.accounts import AccountStore
from app.demo_seed import seed_demo_account
from app.security import totp_code


def test_demo_cria_mae_com_senha_e_codigo_aleatorios():
    store = AccountStore(":memory:")
    got = seed_demo_account(store)
    assert got is not None
    password, secret = got
    u = store.get_by_username("demo")
    assert u.role == "mae" and u.has_totp and store.totp_secret(u.id) == secret
    assert len(password) >= 12 and store.check_password("demo", password) is not None
    assert len(totp_code(secret, time.time())) == 6
    # outra demo, outra senha
    other = AccountStore(":memory:")
    assert seed_demo_account(other)[0] != password


def test_demo_nao_cria_segunda_mae():
    store = AccountStore(":memory:")
    store.add_user("higor", "Higor", "mae", "senha-da-mae-123", totp_secret="JBSWY3DPEHPK3PXP")
    assert seed_demo_account(store) is None
    assert store.get_by_username("demo") is None


def test_acesso_da_demo_continua_o_mesmo_entre_execucoes(tmp_path):
    """A demo apaga o banco a cada subida; a senha e o 2º fator ficam num arquivo em data/."""
    import os
    from app.accounts import AccountStore
    from app.demo_seed import seed_demo_account
    f = tmp_path / "demo_acesso.json"
    first = seed_demo_account(AccountStore(str(tmp_path / "a.db")), f)
    s2 = AccountStore(str(tmp_path / "b.db"))
    assert seed_demo_account(s2, f) == first
    u = s2.check_password("demo", first[0])
    assert u is not None and s2.totp_secret(u.id) == first[1]
    if os.name == "posix":
        assert f.stat().st_mode & 0o777 == 0o600  # só o dono lê
    f.write_text("estragado")
    novo = seed_demo_account(AccountStore(str(tmp_path / "c.db")), f)
    assert novo and novo != first and seed_demo_account(AccountStore(str(tmp_path / "d.db")), f) == novo
