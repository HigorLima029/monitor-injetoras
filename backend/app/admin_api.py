"""Rotas da conta mãe: clientes, usuários e registros (auditoria). E trocar a própria senha.

Regras:
- só a conta mãe cadastra e muda clientes e usuários e lê os registros; o técnico só lista os
  clientes (para filtrar as máquinas); o cliente não vê nada disto;
- a conta mãe não é criada nem promovida pela API: só pelo comando do servidor (`app.admin`);
- respostas nunca trazem hash, segredo do 2º fator nem senha; o registro também não;
- toda escrita fica nos registros como `cadastro` (quem, quando e o quê, sem senhas).
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from . import auth, branding
from .modules import ALL as ALL_MODULES, LABEL, MODULES
from .accounts import MAE_PROTEGIDA, ROLES, AccountStore, Client, User
from .config import settings

router = APIRouter()

SO_PELO_COMANDO = "A conta mãe só é criada pelo comando do servidor."
SO_CONTA_MAE = "Só a conta mãe faz isso."


def _acc(request: Request) -> AccountStore:
    return request.app.state.accounts


def _only(user: User, *roles: str) -> None:
    if user.role not in roles:
        raise HTTPException(403, SO_CONTA_MAE if roles == ("mae",) else "Sem permissão.")


def _cadastro(request: Request, user: User, detail: str, client_id: int | None = None) -> None:
    _acc(request).log("cadastro", user, client_id=client_id, ip=auth._ip(request), detail=detail)


def _machine_counts(request: Request) -> dict[int, int]:
    counts: dict[int, int] = {}
    fleet = getattr(request.app.state, "fleet", None)
    if fleet is not None:
        for m in fleet.store.list():
            if m.client_id is not None:
                counts[m.client_id] = counts.get(m.client_id, 0) + 1
    return counts


def _client_out(c: Client, counts: dict[int, int], base=None) -> dict:
    return {"id": c.id, "name": c.name, "active": c.active, "machines": counts.get(c.id, 0),
            "modules": list(c.modules),
            "brand": branding.brand_out(base, c) if base is not None else
            {"primary": c.primary, "menu": c.menu, "logo_v": None}}


def _user_out(acc: AccountStore, u: User) -> dict:
    c = acc.get_client(u.client_id) if u.client_id is not None else None
    return {"id": u.id, "username": u.username, "name": u.name, "role": u.role,
            "client_id": u.client_id, "client_name": c.name if c else "", "active": u.active,
            "has_totp": u.has_totp}


# ---- clientes ------------------------------------------------------------------
class ClientIn(BaseModel):
    name: str = Field(max_length=120)


class ClientUpdate(BaseModel):
    name: str | None = Field(None, max_length=120)
    active: bool | None = None
    modules: list[str] | None = Field(None, max_length=50)


@router.get("/api/clients")
def list_clients(request: Request, user: User = Depends(auth.current_user)):
    _only(user, "mae", "tecnico")
    counts = _machine_counts(request)
    base = branding.folder(request.app)
    return [_client_out(c, counts, base) for c in _acc(request).list_clients()]


@router.post("/api/clients", status_code=201)
def add_client(body: ClientIn, request: Request, user: User = Depends(auth.current_user)):
    _only(user, "mae")
    try:
        c = _acc(request).add_client(body.name.strip(), modules=())  # novo: só a base
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    _cadastro(request, user, f"criou o cliente {c.name}", client_id=c.id)
    return _client_out(c, {})


@router.put("/api/clients/{id}")
def update_client(id: int, body: ClientUpdate, request: Request, user: User = Depends(auth.current_user)):
    _only(user, "mae")
    acc = _acc(request)
    before = acc.get_client(id)
    if before is None:
        raise HTTPException(404, "Cliente não encontrado")
    try:
        c = acc.update_client(id, name=body.name, active=body.active, modules=body.modules)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    changes = []
    if c.name != before.name:
        changes.append(f"renomeou o cliente {before.name} para {c.name}")
    if c.active != before.active:
        changes.append(f"{'reativou' if c.active else 'desativou'} o cliente {c.name}")
    on = [LABEL[k] for k in c.modules if k not in before.modules]
    off = [LABEL[k] for k in before.modules if k not in c.modules]
    if on or off:
        parts = ([f"ligou {', '.join(on)}"] if on else []) + ([f"desligou {', '.join(off)}"] if off else [])
        changes.append(f"módulos do cliente {c.name}: " + "; ".join(parts))
    if changes:
        _cadastro(request, user, "; ".join(changes), client_id=c.id)
    return _client_out(c, _machine_counts(request), branding.folder(request.app))


# ---- aparência do cliente (logo e cores) ----------------------------------------
class BrandIn(BaseModel):
    primary: str | None = Field(None, max_length=20)
    menu: str | None = Field(None, max_length=20)


def _client_or_404(request: Request, id: int) -> Client:
    c = _acc(request).get_client(id)
    if c is None:
        raise HTTPException(404, "Cliente não encontrado")
    return c


@router.put("/api/clients/{id}/brand")
def set_client_brand(id: int, body: BrandIn, request: Request, user: User = Depends(auth.current_user)):
    """Cores do cliente; null volta ao padrão Chen Hsong. Só a conta mãe."""
    _only(user, "mae")
    _client_or_404(request, id)
    try:
        c = _acc(request).set_brand(id, body.primary, body.menu)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    desc = ", ".join(f"{nome} {cor or 'padrão'}" for nome, cor in
                     (("cor principal", c.primary), ("cor do menu", c.menu)))
    _cadastro(request, user, f"aparência do cliente {c.name}: {desc}", client_id=c.id)
    return _client_out(c, _machine_counts(request), branding.folder(request.app))


@router.get("/api/clients/{id}/logo")
def client_logo(id: int, request: Request, user: User = Depends(auth.current_user)):
    """A equipe vê todos; o usuário cliente só o do próprio cliente (os outros: 404)."""
    if user.role == "cliente" and user.client_id != id:
        raise HTTPException(404, "Cliente sem logo")
    f = branding.logo_file(branding.folder(request.app), id)
    if f is None:
        raise HTTPException(404, "Cliente sem logo")
    return FileResponse(f, media_type=branding.LOGO_MEDIA[f.suffix[1:]],
                        headers={"Cache-Control": "private, max-age=86400",
                                 "X-Content-Type-Options": "nosniff"})


@router.put("/api/clients/{id}/logo")
async def set_client_logo(id: int, request: Request, user: User = Depends(auth.current_user)):
    """Corpo = o logo (PNG ou JPG, até 512 KB). Só a conta mãe."""
    _only(user, "mae")
    c = _client_or_404(request, id)
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > branding.MAX_LOGO_BYTES + 16:
            break
    try:
        ext = branding.check_logo(request.headers.get("content-type", ""), bytes(data))
    except OverflowError as exc:
        raise HTTPException(413, str(exc))
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    base = branding.folder(request.app)
    branding.save_logo(base, id, ext, bytes(data))
    _cadastro(request, user, f"logo do cliente {c.name}: enviou um novo", client_id=c.id)
    return {"logo_v": branding.logo_version(base, id)}


@router.delete("/api/clients/{id}/logo", status_code=204)
def delete_client_logo(id: int, request: Request, user: User = Depends(auth.current_user)):
    _only(user, "mae")
    c = _client_or_404(request, id)
    branding.remove_logo(branding.folder(request.app), id)
    _cadastro(request, user, f"logo do cliente {c.name}: removeu (volta o da Chen Hsong)", client_id=c.id)
    return Response(status_code=204)


# ---- usuários ------------------------------------------------------------------
class UserIn(BaseModel):
    username: str = Field(max_length=60)
    name: str = Field(max_length=120)
    role: str
    password: str = Field(max_length=200)
    client_id: int | None = None


class UserUpdate(BaseModel):
    name: str | None = Field(None, max_length=120)
    active: bool | None = None
    client_id: int | None = None
    role: str | None = None


class PasswordIn(BaseModel):
    password: str = Field(max_length=200)


@router.get("/api/users")
def list_users(request: Request, user: User = Depends(auth.current_user)):
    _only(user, "mae")
    acc = _acc(request)
    return [_user_out(acc, u) for u in acc.list_users()]


@router.post("/api/users", status_code=201)
def add_user(body: UserIn, request: Request, user: User = Depends(auth.current_user)):
    _only(user, "mae")
    if body.role == "mae":
        raise HTTPException(422, SO_PELO_COMANDO)
    if body.role not in ROLES:
        raise HTTPException(422, "Perfil inválido.")
    acc = _acc(request)
    try:
        u = acc.add_user(body.username, body.name, body.role, body.password, client_id=body.client_id)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    _cadastro(request, user, f"criou o usuário {u.username} ({u.role})", client_id=u.client_id)
    return _user_out(acc, u)


@router.put("/api/users/{id}")
def update_user(id: int, body: UserUpdate, request: Request, user: User = Depends(auth.current_user)):
    _only(user, "mae")
    if body.role == "mae":
        raise HTTPException(422, SO_PELO_COMANDO)
    if body.role is not None and body.role not in ROLES:
        raise HTTPException(422, "Perfil inválido.")
    acc = _acc(request)
    before = acc.get_user(id)
    if before is None:
        raise HTTPException(404, "Usuário não encontrado")
    try:
        u = acc.update_user(id, name=body.name, active=body.active, client_id=body.client_id,
                            role=body.role)
    except PermissionError:
        raise HTTPException(403, MAE_PROTEGIDA)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    changes = [f"{campo}: {getattr(before, campo)!r} → {getattr(u, campo)!r}"
               for campo in ("name", "active", "client_id", "role")
               if getattr(before, campo) != getattr(u, campo)]
    if changes:
        _cadastro(request, user, f"alterou o usuário {u.username} ({'; '.join(changes)})",
                  client_id=u.client_id)
    return _user_out(acc, u)


@router.post("/api/users/{id}/password", status_code=204)
def reset_password(id: int, body: PasswordIn, request: Request, user: User = Depends(auth.current_user)):
    """A conta mãe redefine a senha de alguém: todas as sessões dessa pessoa caem."""
    _only(user, "mae")
    acc = _acc(request)
    target = acc.get_user(id)
    if target is None:
        raise HTTPException(404, "Usuário não encontrado")
    try:
        acc.set_password(id, body.password)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    acc.delete_user_sessions(id)
    _cadastro(request, user, f"redefiniu a senha de {target.username}", client_id=target.client_id)
    return Response(status_code=204)


# ---- a própria senha -----------------------------------------------------------
class MyPasswordIn(BaseModel):
    current: str = Field(max_length=200)
    new: str = Field(max_length=200)


@router.post("/api/me/password", status_code=204)
def change_my_password(body: MyPasswordIn, request: Request, user: User = Depends(auth.current_user)):
    """Qualquer pessoa troca a própria senha confirmando a atual. Este navegador continua logado
    (sessão nova); as outras sessões caem."""
    acc = _acc(request)
    st = auth.state(request.app)
    ip = auth._ip(request)
    wait = st.limiter.reserve(user.username, ip)
    if wait > 0:
        raise HTTPException(429, f"Muitas tentativas. Tente de novo em {max(1, int(wait + 0.999))} s.")
    if acc.check_password(user.username, body.current) is None:
        acc.log("senha_recusada", user, ip=ip, detail="senha atual incorreta")
        raise HTTPException(403, "Senha atual incorreta.")  # 401 = sem sessão; não desloga
    st.limiter.release(user.username, ip)
    try:
        acc.set_password(user.id, body.new)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    acc.delete_user_sessions(user.id)
    token = acc.create_session(user.id, ip)
    acc.log("senha_trocada", user, client_id=user.client_id, ip=ip)
    resp = Response(status_code=204)
    resp.set_cookie(auth.COOKIE, token, httponly=True, secure=settings.cookie_secure,
                    samesite="strict", path="/")
    return resp


# ---- registros -----------------------------------------------------------------
@router.get("/api/audit")
def audit(request: Request, user_id: int | None = None, client_id: int | None = None,
          machine_id: int | None = None, since: float | None = None, until: float | None = None,
          limit: int = Query(500, ge=1, le=2000), user: User = Depends(auth.current_user)):
    _only(user, "mae")
    return _acc(request).audit(user_id=user_id, client_id=client_id, machine_id=machine_id,
                               since=since, until=until, limit=limit)


@router.get("/api/modules")
def list_modules(user: User = Depends(auth.current_user)):
    """Módulos que a conta mãe pode ligar por cliente (a base é sempre liberada)."""
    _only(user, "mae", "tecnico")
    return list(MODULES)
