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
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.openapi.utils import get_openapi
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, BeforeValidator, Field

from . import auth
from .accounts import AccountStore, User
from .modules import LABEL

RATE_PER_MIN = 120          # chamadas por minuto por chave
API_MODULES = ("paradas", "oee", "ordens")  # o que a chave pode ganhar além do básico (máquinas, ao vivo, produção, alarmes)
EXPIRES_CHOICES = (None, 30, 90, 365)        # dias; None = sem prazo
SEM_CABECALHO = "Envie a chave no cabeçalho, com a palavra Bearer: Authorization: Bearer chp_..."
SEM_CHAVE = "Chave inválida, revogada ou vencida."
_hits: dict[int, deque] = defaultdict(deque)

v1 = APIRouter(prefix="/api/v1", tags=["CH Pulse API v1"])
admin = APIRouter()


def _iso(ts):
    """Unix (como o sistema guarda) -> data com o fuso do servidor, sem fração de segundo."""
    return datetime.fromtimestamp(int(ts)).astimezone() if isinstance(ts, (int, float)) else ts


Data = Annotated[datetime, BeforeValidator(_iso)]  # sai como 2026-12-21T00:00:00-03:00


def _acc(request: Request) -> AccountStore:
    return request.app.state.accounts


# ---- autenticação da API ---------------------------------------------------------
def api_key(request: Request) -> dict:
    """Dependência das rotas v1: `Authorization: Bearer chp_...`. Também aplica o limite por minuto."""
    h = request.headers.get("authorization", "")
    token = h[7:].strip() if h.lower().startswith("bearer ") else ""
    if not token:
        raise HTTPException(401, SEM_CABECALHO, headers={"WWW-Authenticate": "Bearer"})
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
    active_alarms: int | None = Field(description="Alarmes ativos agora; null se a máquina está offline")


class MachinesOut(BaseModel):
    machines: list[MachineOut]


def _alarms_now(st: dict) -> int | None:
    """Offline não se sabe: o coletor guarda os alarmes da última leitura até a máquina voltar."""
    return int(st.get("active_alarms") or 0) if st.get("online") else None


@v1.get("/machines", response_model=MachinesOut, summary="Máquinas que a chave enxerga")
def list_machines(request: Request, key: dict = Depends(api_key)):
    fleet = request.app.state.fleet
    out = []
    for m in key_machines(request, key):
        st = fleet.status_of(m.id)
        out.append(MachineOut(id=m.id, name=m.name, online=st.get("online"), state=st.get("state"),
                              active_alarms=_alarms_now(st)))
    return MachinesOut(machines=out)


# ---- dados de uma máquina -----------------------------------------------------------
HOURS_MAX = 24 * 7  # o histórico completo guarda 7 dias


def _machine(request: Request, key: dict, id: int):
    """A máquina, se a chave enxerga; senão 404 (nunca 403: não revela que existe)."""
    for m in key_machines(request, key):
        if m.id == id:
            return m
    raise HTTPException(404, "Máquina não encontrada.")


def _need(request: Request, key: dict, module: str) -> None:
    if module not in key_modules(request, key):
        raise HTTPException(403, f"Esta chave não tem acesso a {LABEL.get(module, module)}.")


def _collector(request: Request, m):
    rt = request.app.state.fleet.runtime(m.id)
    if rt is None or rt.collector is None:
        raise HTTPException(503, "Dados da máquina indisponíveis no momento.")
    return rt.collector


def _round(v, n=1):
    return None if v is None else round(float(v), n)


class Temperature(BaseModel):
    zone: str
    actual_c: float | None
    setpoint_c: float | None


class LiveOut(MachineOut):
    cycle_time_s: float | None = Field(description="Último tempo de ciclo, em segundos")
    counter: float | None = Field(description="Contador de ciclos da máquina")
    temperatures: list[Temperature]


@v1.get("/machines/{id}/live", response_model=LiveOut, summary="Dados ao vivo da máquina")
def machine_live(id: int, request: Request, key: dict = Depends(api_key)):
    from . import main as core
    m = _machine(request, key, id)
    c = _collector(request, m)
    st = request.app.state.fleet.status_of(m.id)
    online = bool(st.get("online"))  # offline: null em vez da última leitura (que pode ser de dias atrás)
    val = lambda t: core.to_number(c.values.get(t)) if t and online else None
    temps = [Temperature(zone=z[0], actual_c=_round(val(z[1])), setpoint_c=_round(val(z[2])))
             for z in core._zones(m, c)] if online else []
    return LiveOut(id=m.id, name=m.name, online=st.get("online"), state=st.get("state"),
                   active_alarms=_alarms_now(st), cycle_time_s=_round(val("CycleMonitor"), 2),
                   counter=val("ProductionCount"), temperatures=temps)


class Bucket(BaseModel):
    start: Data = Field(description="Início do intervalo")
    pieces: int


class ProductionOut(BaseModel):
    hours: float
    bucket: str = Field(description="hour (até 48 h) ou day (dia local)")
    pieces: int
    buckets: list[Bucket]


@v1.get("/machines/{id}/production", response_model=ProductionOut, summary="Peças produzidas por hora ou por dia")
def machine_production(id: int, request: Request, hours: float = Query(24, ge=1, le=HOURS_MAX),
                       key: dict = Depends(api_key)):
    from . import compare as compare_calc
    m = _machine(request, key, id)
    c = _collector(request, m)
    end = time.time()
    start = end - hours * 3600
    per_hour = compare_calc._pieces_by_hour(c.storage, request.app.state.fleet.store, m.id, start, end)
    daily = hours > 48
    out: dict[float, float] = {}
    h = start // 3600 * 3600
    while h < end:  # intervalos vazios também (eixo do tempo contínuo)
        k = datetime.fromtimestamp(max(h, start)).replace(hour=0, minute=0, second=0, microsecond=0).timestamp() \
            if daily else h
        out[k] = out.get(k, 0) + per_hour.get(h, 0)
        h += 3600
    buckets = [Bucket(start=k, pieces=round(v)) for k, v in sorted(out.items())]
    return ProductionOut(hours=hours, bucket="day" if daily else "hour", pieces=sum(b.pieces for b in buckets),
                         buckets=buckets)


class AlarmEvent(BaseModel):
    alarm: str
    start: Data
    end: Data | None = Field(description="null = ainda aberto na última leitura da máquina")
    minutes: float | None = Field(description="Duração; null enquanto o alarme está aberto")


class AlarmsOut(BaseModel):
    active: list[str] | None = Field(description="Alarmes ativos agora; null se a máquina está offline")
    events: list[AlarmEvent]


@v1.get("/machines/{id}/alarms", response_model=AlarmsOut, summary="Alarmes ativos e histórico")
def machine_alarms(id: int, request: Request, hours: float = Query(24, ge=1, le=HOURS_MAX),
                   key: dict = Depends(api_key)):
    from .tags import alarm_label
    m = _machine(request, key, id)
    c = _collector(request, m)
    now = time.time()
    events = [AlarmEvent(alarm=alarm_label(e["tag"]), start=e["started"], end=e["ended"],
                         minutes=_round((e["ended"] - e["started"]) / 60) if e["ended"] else None)
              for e in c.storage.alarm_events(now - hours * 3600)]
    online = bool(request.app.state.fleet.status_of(m.id).get("online"))
    return AlarmsOut(active=[alarm_label(t) for t in sorted(c.active_alarms)] if online else None, events=events)


class Stop(BaseModel):
    start: Data
    end: Data | None
    minutes: float
    reason: str
    planned: bool


class StopsOut(BaseModel):
    stops: list[Stop]


@v1.get("/machines/{id}/stops", response_model=StopsOut, summary="Paradas com motivo (módulo Paradas)")
def machine_stops(id: int, request: Request, hours: float = Query(24, ge=1, le=HOURS_MAX),
                  key: dict = Depends(api_key)):
    _need(request, key, "paradas")
    m = _machine(request, key, id)
    c = _collector(request, m)
    store = request.app.state.fleet.store
    labels, planned = store.reason_labels(), store.planned_reason_codes()
    now = time.time()
    start = now - hours * 3600
    out = []
    for s in c.storage.stops(start):
        dur = max(0.0, (s["ended"] or now) - max(s["started"], start))
        code = s["reason"] or ""
        out.append(Stop(start=s["started"], end=s["ended"], minutes=round(dur / 60, 1),
                        reason=labels.get(code, code) if code else "Sem motivo", planned=code in planned))
    return StopsOut(stops=out)


class OeeOut(BaseModel):
    hours: float
    oee: float | None = Field(description="Percentual (0 a 100)")
    availability: float | None
    performance: float | None
    quality: float | None
    pieces: int
    bad: int


@v1.get("/machines/{id}/oee", response_model=OeeOut, summary="OEE do período (módulo OEE)")
def machine_oee(id: int, request: Request, hours: float = Query(24, ge=1, le=HOURS_MAX),
                key: dict = Depends(api_key)):
    from . import oee as oee_calc
    _need(request, key, "oee")
    m = _machine(request, key, id)
    c = _collector(request, m)
    now = time.time()
    r = oee_calc.compute(c.storage, request.app.state.fleet.store, m.id, now - hours * 3600, now, now)
    pct = lambda x: None if x is None else round(x * 100, 1)
    return OeeOut(hours=hours, oee=pct(r["oee"]), availability=pct(r["availability"]),
                  performance=pct(r["performance"]), quality=pct(r["quality"]),
                  pieces=round(r["pieces"] or 0), bad=round(r["bad"] or 0))


class OrderOut(BaseModel):
    id: int
    code: str
    product: str
    machine_id: int
    machine_name: str
    planned: int
    produced: float
    status: str
    due: Data | None
    started_at: Data | None
    finished_at: Data | None


class OrdersOut(BaseModel):
    orders: list[OrderOut]


@v1.get("/orders", response_model=OrdersOut, summary="Ordens de produção das máquinas da chave (módulo Ordens)")
def orders(request: Request, key: dict = Depends(api_key)):
    _need(request, key, "ordens")
    store = request.app.state.fleet.store
    names = {m.id: m.name for m in key_machines(request, key)}
    out = []
    for o in store.list_orders():
        if o.machine_id not in names:
            continue
        p = o.public()
        out.append(OrderOut(id=o.id, code=o.code, product=o.product, machine_id=o.machine_id,
                            machine_name=names[o.machine_id], planned=o.planned, produced=p.get("produced", o.produced),
                            status=o.status, due=o.due, started_at=o.started_at, finished_at=o.finished_at))
    return OrdersOut(orders=out)


# ---- documentação: só as rotas v1 ---------------------------------------------------
_DESC = ("API somente leitura do CH Pulse. Envie a chave no cabeçalho `Authorization: Bearer chp_...` "
         "(nunca na URL). Cada chave enxerga só as máquinas do cliente dela e só os módulos liberados. "
         f"Limite: {RATE_PER_MIN} chamadas por minuto por chave.\n\n"
         "Toda chave lê: lista de máquinas, dados ao vivo, produção e alarmes. Paradas, OEE e ordens só "
         "se a chave tiver esses módulos. Máquina fora da chave responde 404; módulo fora da chave, 403. "
         "Com a máquina offline, os dados de agora (alarmes ativos, ciclo, temperaturas) vêm null ou vazios. "
         "Datas em ISO 8601 com fuso (ex.: `2026-12-21T00:00:00-03:00`); períodos de até 7 dias (168 h).\n\n"
         "Exemplo: `curl -H \"Authorization: Bearer chp_...\" https://SEU-SERVIDOR/api/v1/machines`")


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
