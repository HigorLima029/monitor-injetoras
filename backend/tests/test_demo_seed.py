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
