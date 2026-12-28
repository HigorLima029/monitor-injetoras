"""Envio de e-mail (SMTP) para as notificações do Monitor.

Configuração no .env (nunca no código): SMTP_HOST, SMTP_PORT (587 = STARTTLS, 465 = SSL),
SMTP_USER, SMTP_PASSWORD e SMTP_FROM (padrão: o SMTP_USER). Os testes trocam o envio por um
falso em `app.state.mail_send`.
"""
from __future__ import annotations

import logging
import re
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr, make_msgid

from .config import settings

log = logging.getLogger("email")

EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(\.[A-Za-z0-9\-]+)+$")
FROM_NAME = "Monitor de Injetoras"


class MailError(Exception):
    """Erro que pode ser mostrado ao usuário (sem senha nem detalhes do servidor)."""


def normalize_email(value: str) -> str:
    """E-mail em minúsculas e validado (uma linha só: nada de cabeçalho escondido)."""
    v = (value or "").strip().lower()
    if v and (len(v) > 254 or not EMAIL_RE.match(v)):
        raise ValueError("E-mail inválido.")
    return v


def configured() -> bool:
    return bool(settings.smtp_host and settings.smtp_user and settings.smtp_password)


def build(to: str, subject: str, text: str, html: str | None = None,
          attachments: list[tuple[str, bytes, str]] = ()) -> EmailMessage:
    msg = EmailMessage()
    sender = settings.smtp_from or settings.smtp_user
    msg["From"] = formataddr((FROM_NAME, sender))
    msg["To"] = to
    msg["Subject"] = subject
    msg["Message-ID"] = make_msgid(domain=sender.split("@")[-1] if "@" in sender else None)
    msg.set_content(text)
    if html:
        msg.add_alternative(html, subtype="html")
    for name, data, mime in attachments:
        main_t, _, sub = mime.partition("/")
        msg.add_attachment(data, maintype=main_t, subtype=sub or "octet-stream", filename=name)
    return msg


def smtp_send(msg: EmailMessage) -> None:
    """Envio real. Erros viram MailError com uma frase curta; o detalhe vai só para o log."""
    host, port = settings.smtp_host, settings.smtp_port
    ctx = ssl.create_default_context()
    try:
        if port == 465:
            with smtplib.SMTP_SSL(host, port, context=ctx, timeout=20) as s:
                s.login(settings.smtp_user, settings.smtp_password)
                s.send_message(msg)
        else:
            with smtplib.SMTP(host, port, timeout=20) as s:
                s.starttls(context=ctx)
                s.login(settings.smtp_user, settings.smtp_password)
                s.send_message(msg)
    except smtplib.SMTPAuthenticationError as exc:
        log.warning("SMTP recusou o login: %s", exc)
        raise MailError("O servidor de e-mail recusou o usuário ou a senha (SMTP_USER / SMTP_PASSWORD).")
    except (smtplib.SMTPException, OSError) as exc:
        log.warning("falha ao enviar e-mail: %s: %s", type(exc).__name__, exc)
        raise MailError(f"Não consegui enviar o e-mail ({type(exc).__name__}). Detalhes no log do Monitor.")
