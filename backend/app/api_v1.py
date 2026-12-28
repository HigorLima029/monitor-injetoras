"""API pública do CH Pulse (v1): só leitura, por chave de API.

Regra de ouro: a chave nunca enxerga mais do que o cliente dela. Ela pertence a UM cliente,
pode ser limitada a algumas máquinas e a alguns módulos (só os que o cliente tem), e só abre
as rotas /api/v1 (as rotas internas da tela continuam exigindo sessão). As respostas têm campos
escolhidos a dedo: nada de IP, porta, senha, tipo de conexão ou cadastro.

Só a conta mãe gera, lista e revoga chaves.
"""
from __future__ import annotations

import time
from collections import defaultdict, deque

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.openapi.utils import get_openapi
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from . import auth
from .accounts import AccountStore, User
from .modules import LABEL

RATE_PER_MIN = 120          # chamadas por minuto por chave
API_MODULES = ("paradas", "oee", "ordens")  # o que a chave pode ganhar além do básico (máquinas, ao vivo, produção, alarmes)
EXPIRES_CHOICES = (None, 30, 90, 365)        # dias; None = sem prazo
SEM_CHAVE = "Chave de API ausente, inválida, revogada ou vencida."
_hits: dict[int, deque] = defaultdict(deque)

v1 = APIRouter(prefix="/api/v1", tags=["CH Pulse API v1"])
admin = APIRouter()


def _acc(request: Request) -> AccountStore:
    return request.app.state.accounts


# ---- autenticação da API ---------------------------------------------------------
def api_key(request: Request) -> dict:
    """Dependência das rotas v1: `Authorization: Bearer chp_...`. Também aplica o limite por minuto."""
    h = request.headers.get("authorization", "")
    token = h[7:].strip() if h.lower().startswith("bearer ") else ""
    key = _acc(request).check_api_key(token)
    if key is None:
        raise HTTPException(401, SEM_CHAVE, headers={"WWW-Authenticate": "Bearer"})
    now = time.monotonic()
    q = _hits[key["id"]]
    while q and now - q[0] > 60:
        q.popleft()
    if len(q) >= RATE_PER_MIN:
        raise HTTPException(429, f"Limite de {RATE_PER_MIN} chamadas por minuto atingido. Tente de novo em instantes.",
                            headers={"Retry-After": str(max(1, int(60 - (now - q[0])) + 1))})
    q.append(now)
    return key


def key_machines(request: Request, key: dict) -> list:
    """Máquinas que a chave enxerga: do cliente dela e, se a chave limitar, só as escolhidas."""
    allowed = key["machines"]
    out = []
    for m in request.app.state.fleet.store.list():
        if m.client_id != key["client_id"]:
            continue
        if allowed != "all" and m.id not in allowed:
            continue
        out.append(m)
    return out


def key_modules(request: Request, key: dict) -> set[str]:
    """Os módulos da chave que o cliente AINDA tem (tirar o módulo do cliente tira da chave)."""
    c = _acc(request).get_client(key["client_id"])
    return set(key["modules"]) & set(c.modules if c else ())


# ---- rotas v1 ----------------------------------------------------------------------
class MachineOut(BaseModel):
    id: int
    name: str
    online: bool | None = Field(description="Se o CH Pulse está recebendo dados da máquina agora")
    state: str | None = Field(description="Estado da máquina (ex.: produzindo, parada, alarme)")
    active_alarms: int = Field(description="Alarmes ativos agora")


class MachinesOut(BaseModel):
    machines: list[MachineOut]


@v1.get("/machines", response_model=MachinesOut, summary="Máquinas que a chave enxerga")
def list_machines(request: Request, key: dict = Depends(api_key)):
    fleet = request.app.state.fleet
    out = []
    for m in key_machines(request, key):
        st = fleet.status_of(m.id)
        out.append(MachineOut(id=m.id, name=m.name, online=st.get("online"), state=st.get("state"),
                              active_alarms=int(st.get("active_alarms") or 0)))
    return MachinesOut(machines=out)


# ---- documentação: só as rotas v1 ---------------------------------------------------
_DESC = ("API somente leitura do CH Pulse. Envie a chave no cabeçalho `Authorization: Bearer chp_...` "
         "(nunca na URL). Cada chave enxerga só as máquinas do cliente dela e só os módulos liberados. "
         f"Limite: {RATE_PER_MIN} chamadas por minuto por chave.")


@admin.get("/api/v1/openapi.json", include_in_schema=False)
def openapi_json():
    spec = get_openapi(title="CH Pulse API", version="1", description=_DESC, routes=v1.routes)
    spec.setdefault("components", {})["securitySchemes"] = {
        "chave": {"type": "http", "scheme": "bearer", "description": "chp_..."}}
    spec["security"] = [{"chave": []}]
    return spec


@admin.get("/api/v1/docs", include_in_schema=False, response_class=HTMLResponse)
def docs():
    return get_swagger_ui_html(openapi_url="/api/v1/openapi.json", title="CH Pulse API",
                               swagger_ui_parameters={"persistAuthorization": False})


# ---- gestão das chaves (só conta mãe) -----------------------------------------------
class KeyIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    client_id: int
    machines: str | list[int] = "all"
    modules: list[str] = Field(default_factory=list)
    expires_days: int | None = None


def _only_mae(user: User) -> None:
    if user.role != "mae":
        raise HTTPException(403, "Só a conta mãe gerencia chaves de API.")


def _key_out(acc: AccountStore, k: dict) -> dict:
    c = acc.get_client(k["client_id"])
    return {**k, "client_name": c.name if c else "?",
            "module_labels": [LABEL.get(m, m) for m in k["modules"]]}


@admin.get("/api/api-keys")
def list_keys(request: Request, user: User = Depends(auth.current_user)):
    _only_mae(user)
    acc = _acc(request)
    return {"keys": [_key_out(acc, k) for k in acc.list_api_keys()], "modules": list(API_MODULES),
            "module_labels": {m: LABEL[m] for m in API_MODULES}, "expires_choices": list(EXPIRES_CHOICES)}


@admin.post("/api/api-keys", status_code=201)
def create_key(body: KeyIn, request: Request, user: User = Depends(auth.current_user)):
    _only_mae(user)
    acc = _acc(request)
    c = acc.get_client(body.client_id)
    if c is None:
        raise HTTPException(422, "Cliente não encontrado.")
    if body.expires_days not in EXPIRES_CHOICES:
        raise HTTPException(422, "Validade deve ser 30, 90 ou 365 dias, ou sem prazo.")
    if body.machines != "all":
        if not isinstance(body.machines, list) or not body.machines:
            raise HTTPException(422, "Escolha ao menos uma máquina, ou todas.")
        own = {m.id for m in request.app.state.fleet.store.list() if m.client_id == c.id}
        if not set(body.machines) <= own:
            raise HTTPException(422, "Só dá para escolher máquinas deste cliente.")
    mods = list(dict.fromkeys(body.modules))
    bad = [m for m in mods if m not in API_MODULES or m not in c.modules]
    if bad:
        raise HTTPException(422, "Módulo não liberado para este cliente: " + ", ".join(LABEL.get(m, m) for m in bad))
    expires = time.time() + body.expires_days * 86400 if body.expires_days else None
    machines = "all" if body.machines == "all" else sorted(set(body.machines))
    key, row = acc.create_api_key(client_id=c.id, name=body.name.strip(), machines=machines, modules=mods,
                                  created_by=user.name, expires=expires)
    acc.log("api_chave", user, client_id=c.id, ip=auth._ip(request),
            detail=f"gerou a chave \"{row['name']}\" ({row['prefix']}…) para {c.name}", highlight=True)
    return {**_key_out(acc, row), "key": key}


@admin.delete("/api/api-keys/{id}", status_code=204)
def revoke_key(id: int, request: Request, user: User = Depends(auth.current_user)):
    _only_mae(user)
    acc = _acc(request)
    k = acc.get_api_key(id)
    if k is None:
        raise HTTPException(404, "Chave não encontrada.")
    if acc.revoke_api_key(id):
        acc.log("api_chave", user, client_id=k["client_id"], ip=auth._ip(request),
                detail=f"revogou a chave \"{k['name']}\" ({k['prefix']}…)", highlight=True)
    return Response(status_code=204)
