"""Notificações por e-mail, passo 1: cada usuário guarda o e-mail e as preferências e manda um
e-mail de teste. O envio (SMTP) é trocado por um falso nos testes."""
import pytest

from app import main, mailer


@pytest.fixture(autouse=True)
def fleet(tmp_path, monkeypatch):
    """Frota vazia: estes testes só usam contas."""
    from types import SimpleNamespace

    from app.machines import MachineStore
    from app.manager import Fleet
    from app.sources import SimulatedSource
    cfg = SimpleNamespace(machines_dir=str(tmp_path / "machines"), poll_seconds=1, full_poll_seconds=60,
                          retention_days=7, vnc_control_timeout=300, ads_local_net_id="")
    f = Fleet(MachineStore(str(tmp_path / "m.db")), cfg, source_factory=lambda m: SimulatedSource(seed=2))
    monkeypatch.setattr(main.app.state, "fleet", f, raising=False)
    from app import notify_api
    notify_api._last_test.clear()
    return f


@pytest.fixture
def sent(monkeypatch):
    out = []
    monkeypatch.setattr(main.app.state, "mail_send", lambda msg: out.append(msg), raising=False)
    monkeypatch.setattr(mailer, "configured", lambda: True)
    return out


def test_padrao_alarmes_na_hora_e_diario_as_18(client_as, sent):
    c = client_as("cliente")
    d = c.get("/api/me/notifications").json()
    assert d["email"] == "" and d["smtp_ready"] is True
    p = d["prefs"]
    assert p["alarms"] is True and p["daily"] == {"on": True, "hour": 18}
    assert p["weekly"]["on"] is False and p["monthly"]["on"] is False and p["machines"] == "all"


def test_salva_e_manda_o_teste(client_as, sent, accounts):
    c = client_as("tecnico")
    body = {"email": "Higor@Exemplo.com.br", "prefs": {"alarms": False, "daily": {"on": True, "hour": 7},
            "weekly": {"on": True, "weekday": 0, "hour": 8}, "monthly": {"on": False, "hour": 8}, "machines": [3, 5]}}
    r = c.put("/api/me/notifications", json=body)
    assert r.status_code == 200 and r.json()["email"] == "higor@exemplo.com.br"
    assert c.get("/api/me/notifications").json()["prefs"]["daily"]["hour"] == 7
    r = c.post("/api/me/notifications/test")
    assert r.status_code == 200 and r.json()["to"] == "higor@exemplo.com.br"
    assert len(sent) == 1 and sent[0]["To"] == "higor@exemplo.com.br" and "teste" in sent[0]["Subject"].lower()
    assert any(a["action"] == "email_teste" for a in accounts.audit(limit=20))


@pytest.mark.parametrize("email", ["sem-arroba", "a@b", "x@y.com\nBcc: z@w.com", "a" * 300 + "@x.com"])
def test_email_invalido(client_as, sent, email):
    c = client_as("cliente")
    r = c.put("/api/me/notifications", json={"email": email, "prefs": {}})
    assert r.status_code == 422


def test_hora_invalida(client_as, sent):
    c = client_as("cliente")
    r = c.put("/api/me/notifications", json={"email": "a@b.com", "prefs": {"daily": {"on": True, "hour": 25}}})
    assert r.status_code == 422


def test_teste_sem_email_ou_sem_smtp(client_as, sent, monkeypatch):
    c = client_as("cliente")
    assert c.post("/api/me/notifications/test").status_code == 400  # sem e-mail salvo
    c.put("/api/me/notifications", json={"email": "a@b.com", "prefs": {}})
    monkeypatch.setattr(mailer, "configured", lambda: False)
    r = c.post("/api/me/notifications/test")
    assert r.status_code == 503 and "SMTP" in r.json()["detail"]


def test_um_teste_por_vez(client_as, sent):
    c = client_as("cliente")
    c.put("/api/me/notifications", json={"email": "a@b.com", "prefs": {}})
    assert c.post("/api/me/notifications/test").status_code == 200
    assert c.post("/api/me/notifications/test").status_code == 429
    assert len(sent) == 1


def test_cada_um_ve_o_seu(client_as, sent):
    a, b = client_as("cliente"), client_as("cliente")
    a.put("/api/me/notifications", json={"email": "a@b.com", "prefs": {}})
    assert b.get("/api/me/notifications").json()["email"] == ""


def test_smtp_senha_recusada_vira_frase_curta(monkeypatch):
    import smtplib

    class Fake:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def starttls(self, **k): pass
        def login(self, u, p): raise smtplib.SMTPAuthenticationError(535, b"bad credentials")
        def send_message(self, m): raise AssertionError("não devia enviar")

    import dataclasses
    monkeypatch.setattr(smtplib, "SMTP", Fake)
    monkeypatch.setattr(mailer, "settings", dataclasses.replace(mailer.settings, smtp_port=587))
    with pytest.raises(mailer.MailError) as e:
        mailer.smtp_send(mailer.build("a@b.com", "x", "y"))
    assert "SMTP_PASSWORD" in str(e.value) and "bad credentials" not in str(e.value)


def test_monta_o_email_com_anexo(monkeypatch):
    import dataclasses
    monkeypatch.setattr(mailer, "settings", dataclasses.replace(mailer.settings, smtp_user="monitor@exemplo.com",
                                                                smtp_from=""))
    m = mailer.build("a@b.com", "Assunto", "texto", attachments=[("r.pdf", b"%PDF-1", "application/pdf")])
    assert "monitor@exemplo.com" in m["From"] and m["To"] == "a@b.com"
    assert [p.get_filename() for p in m.iter_attachments()] == ["r.pdf"]
