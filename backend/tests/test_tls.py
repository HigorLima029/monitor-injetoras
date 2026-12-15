"""scripts/gerar_certificado.sh: certificado próprio para o HTTPS do Monitor."""
from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "gerar_certificado.sh"


def _run(tmp_path, *args):
    env = {**os.environ, "TLS_DIR": str(tmp_path / "tls")}
    return subprocess.run(["bash", str(SCRIPT), *args], env=env, capture_output=True, text=True, timeout=60)


def test_gera_certificado_com_os_ips_e_chave_protegida(tmp_path):
    r = _run(tmp_path, "10.210.0.50", "192.168.0.10")
    assert r.returncode == 0, r.stderr
    cert, key = tmp_path / "tls" / "cert.pem", tmp_path / "tls" / "key.pem"
    assert cert.exists() and key.exists()
    assert stat.S_IMODE(key.stat().st_mode) == 0o600
    text = subprocess.run(["openssl", "x509", "-in", str(cert), "-noout", "-text"],
                          capture_output=True, text=True).stdout
    for name in ("DNS:localhost", "IP Address:127.0.0.1", "IP Address:10.210.0.50",
                 "IP Address:192.168.0.10"):
        assert name in text
    assert "CN = monitor-injetoras" in text or "CN=monitor-injetoras" in text
    assert "PRIVATE KEY" not in r.stdout + r.stderr  # a chave nunca vai para a tela


def test_nao_sobrescreve_sem_forcar(tmp_path):
    assert _run(tmp_path).returncode == 0
    before = (tmp_path / "tls" / "cert.pem").read_bytes()
    r = _run(tmp_path, "10.0.0.9")
    assert r.returncode != 0 and "--forcar" in (r.stdout + r.stderr)
    assert (tmp_path / "tls" / "cert.pem").read_bytes() == before
    assert _run(tmp_path, "--forcar", "10.0.0.9").returncode == 0
    assert (tmp_path / "tls" / "cert.pem").read_bytes() != before


def test_recusa_ip_invalido(tmp_path):
    r = _run(tmp_path, "10.0.0.1;rm -rf /")
    assert r.returncode != 0 and not (tmp_path / "tls" / "cert.pem").exists()
