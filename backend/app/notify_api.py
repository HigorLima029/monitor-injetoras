"""Notificações por e-mail: preferências do próprio usuário e e-mail de teste."""
from __future__ import annotations

import time

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from . import auth, mailer
from .accounts import AccountStore, User

router = APIRouter()
TEST_INTERVAL = 30.0  # segundos entre dois e-mails de teste da mesma pessoa
_last_test: dict[int, float] = {}


def _acc(request: Request) -> AccountStore:
    return request.app.state.accounts


class NotifyIn(BaseModel):
    email: str = Field("", max_length=400)
    prefs: dict = Field(default_factory=dict)


def _out(email: str, prefs: dict) -> dict:
    return {"email": email, "prefs": prefs, "smtp_ready": mailer.configured()}


@router.get("/api/me/notifications")
def my_notifications(request: Request, user: User = Depends(auth.current_user)):
    return _out(*_acc(request).get_notify(user.id))


@router.put("/api/me/notifications")
def save_my_notifications(body: NotifyIn, request: Request, user: User = Depends(auth.current_user)):
    try:
        email = mailer.normalize_email(body.email)
        saved = _acc(request).set_notify(user.id, email, body.prefs)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    _acc(request).log("notificacoes", user, ip=auth._ip(request), detail=f"e-mail: {email or '(nenhum)'}")
    return _out(*saved)


def _send(request: Request, msg) -> None:
    fake = getattr(request.app.state, "mail_send", None)
    (fake or mailer.smtp_send)(msg)


@router.post("/api/me/notifications/test")
async def send_test(request: Request, user: User = Depends(auth.current_user)):
    acc = _acc(request)
    email, _ = acc.get_notify(user.id)
    if not email:
        raise HTTPException(400, "Salve um e-mail antes de mandar o teste.")
    if not mailer.configured():
        raise HTTPException(503, "O envio de e-mail não está configurado no servidor (SMTP_HOST, SMTP_USER e "
                                 "SMTP_PASSWORD no .env).")
    now = time.monotonic()
    if now - _last_test.get(user.id, -TEST_INTERVAL) < TEST_INTERVAL:
        raise HTTPException(429, "Espere alguns segundos antes de mandar outro teste.")
    _last_test[user.id] = now
    msg = mailer.build(
        email, "Monitor de Injetoras: e-mail de teste",
        f"Olá, {user.name}!\n\nEste é um e-mail de teste do Monitor de Injetoras. Se ele chegou, os alertas e "
        "relatórios por e-mail vão chegar aqui também.\n\nO Monitor só lê os dados das máquinas; nunca altera nada.")
    try:
        await run_in_threadpool(_send, request, msg)
    except mailer.MailError as exc:
        acc.log("email_teste", user, ip=auth._ip(request), detail=f"falhou para {email}: {exc}")
        raise HTTPException(502, str(exc))
    acc.log("email_teste", user, ip=auth._ip(request), detail=f"enviado para {email}")
    return {"to": email}
