"""API do CH Pulse (monitor de injetoras): REST + WebSocket, e serve o frontend compilado."""
from __future__ import annotations

import asyncio
import contextvars
import logging
import re
import shutil
import tempfile
import time
from datetime import datetime, timedelta
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import admin_api, api_v1, auth, authz, branding, mailer, notify_api
from . import oee as oee_calc
from . import charts, reports
from . import compare as compare_calc
from . import library as lib
from .modules import MODULO_BLOQUEADO
from .assistant import Assistant, AssistantError, Tool, build_configs
from .knowledge import KnowledgeBase
from .library import FAMILIAS, Library, familia_da_maquina
from .tts import TTSError, stream as tts_stream, synthesize
from .auvo import AuvoClient
from .services_kb import ServicesBase
from .auvo_store import COLUMNS as AUVO_COLUMNS, AuvoStore, AuvoSync
from .accounts import AccountStore, User, migrate_machine_clients
from .collector import Collector, to_number
from .config import settings
from .machines import CONNECTION_FIELDS, Machine, MachineStore, seed_from_settings
from .molds import Mold
from .param_names import param_help, param_label
from .orders import RUNNING, Order
from .peripherals import DEFAULT_PORT as PERI_DEFAULT_PORT, KINDS as PERI_KINDS, SHINI, Peripheral
from .manager import SUPPORT_ENDED, Fleet, MachineRuntime, ScreenLimit, ScreenUnavailable
from .vnc_hub import WebSocketTransport
from .notify_alarms import AlarmNotifier
from .tags import ADS_ZONES, ALARM_PREFIX, BARREL_ZONES, KPI_META, PIECE_TAG, alarm_label

log = logging.getLogger(__name__)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")

NAO_ENCONTRADA = "Máquina não encontrada"
SO_MAE = "Só a conta mãe pode fazer isso."
SO_EQUIPE = "Só a conta mãe e os técnicos podem fazer isso."
CLIENTE_NAO_ENCONTRADO = "Cliente não encontrado."
WS_RECHECK_SECONDS = 5.0  # WebSocket de dados confere de novo se o usuário ainda vê a máquina
SEM_COLETA = "A coleta desta máquina não abriu. Veja o registro do servidor."
WS_NAO_ENCONTRADA = 4404
WS_TENTE_DEPOIS = 1013  # "try again later": limite de telas da Beckhoff


def build_fleet() -> Fleet:
    store = MachineStore(settings.config_db_path)
    seed_from_settings(store, settings, settings.machines_dir)
    accounts = AccountStore(settings.config_db_path)
    migrate_machine_clients(store, accounts)
    return Fleet(store, settings, accounts)


def build_auvo() -> AuvoSync | None:
    """Integração com o Auvo só liga com AUVO_API_KEY e AUVO_API_TOKEN no .env."""
    if not (settings.auvo_api_key and settings.auvo_api_token):
        return None
    client = AuvoClient(settings.auvo_api_key, settings.auvo_api_token, settings.auvo_base_url)
    Path(settings.auvo_db_path).parent.mkdir(parents=True, exist_ok=True)
    return AuvoSync(client, AuvoStore(settings.auvo_db_path), backfill_days=settings.auvo_backfill_days)


async def _auvo_loop(sync: AuvoSync) -> None:
    while True:
        await asyncio.to_thread(sync.run)
        await asyncio.sleep(max(5, settings.auvo_sync_minutes) * 60)


def _client_name(fleet: Fleet, client_id: int | None) -> str:
    if fleet.accounts is None or client_id is None:
        return ""
    c = fleet.accounts.get_client(client_id)
    return c.name if c else ""


@asynccontextmanager
async def lifespan(app: FastAPI):
    injected = getattr(app.state, "fleet", None)
    fleet = injected or build_fleet()
    app.state.fleet = fleet
    accounts = getattr(app.state, "accounts", None) or fleet.accounts
    if accounts is None:
        raise RuntimeError("Sem banco de contas: o login não tem como funcionar.")
    fleet.accounts = accounts
    accounts.session_idle = settings.session_idle_hours * 3600
    accounts.session_max = settings.session_max_hours * 3600
    app.state.accounts = accounts
    app.state.auth = auth.AuthState()
    if not hasattr(app.state, "auvo"):
        app.state.auvo = build_auvo()
    auvo_task = (asyncio.create_task(_auvo_loop(app.state.auvo))
                 if app.state.auvo and settings.auvo_sync_minutes > 0 else None)
    notifier = AlarmNotifier(fleet, accounts,
                             lambda msg: (getattr(app.state, "mail_send", None) or mailer.smtp_send)(msg))
    fleet.on_alarms = notifier.on_alarms
    notifier.start()
    await fleet.start()
    sweeper = asyncio.create_task(auth.sweeper(accounts, app.state.auth.sockets))
    try:
        yield
    finally:
        if auvo_task:
            auvo_task.cancel()
        sweeper.cancel()
        await asyncio.gather(sweeper, return_exceptions=True)
        await notifier.stop()  # antes da frota: o texto diz se o alarme ainda está ligado
        await fleet.stop()
        if injected is None:  # quem injetou (testes) fecha o que é seu
            fleet.store.close()
            accounts.close()


app = FastAPI(title="CH Pulse", lifespan=lifespan,
              docs_url=None, redoc_url=None, openapi_url=None)  # sem docs públicas
app.add_middleware(auth.AuthMiddleware)
app.include_router(auth.router)
app.include_router(admin_api.router)
app.include_router(notify_api.router)
app.include_router(api_v1.v1)
app.include_router(api_v1.admin)


def _fleet() -> Fleet:
    return app.state.fleet


def _visible(user: User, m: Machine) -> bool:
    return authz.can_view(user, m)


def _machine_view(user: User, m: Machine, *, as_client: bool = False) -> dict:
    fleet = _fleet()
    return authz.machine_view(user, m, fleet.status_of(m.id), _client_name(fleet, m.client_id),
                              as_client=as_client)


def _need(user: User, *keys: str) -> None:
    """Módulo por cliente: equipe passa sempre; o cliente precisa de um dos módulos liberado."""
    if not set(keys) & set(authz.user_modules(getattr(app.state, "accounts", None), user)):
        raise HTTPException(403, MODULO_BLOQUEADO)


def _require(user: User, *roles: str) -> None:
    if user.role not in roles:
        raise HTTPException(403, SO_MAE if roles == ("mae",) else SO_EQUIPE)


def _audit(request: Request, user: User, m: Machine, detail: str) -> None:
    """Cadastro de máquina na auditoria (com o cliente da máquina, para filtrar por cliente).
    O detalhe nunca leva senha: só nomes de campos."""
    _fleet().accounts.log("cadastro", user, machine_id=m.id, client_id=m.client_id,
                          ip=auth._ip(request), detail=detail)


def _machine_or_404(user: User, id: int) -> Machine:
    """A máquina, se existir e o usuário puder vê-la; senão 404 (nunca 403: não revela que existe)."""
    m = _fleet().store.get(id)
    if m is None or not _visible(user, m):
        raise HTTPException(404, NAO_ENCONTRADA)
    return m


def _rt(user: User, id: int) -> MachineRuntime:
    m = _machine_or_404(user, id)
    rt = _fleet().runtime(m.id)
    if rt is None or rt.collector is None:
        raise HTTPException(503, SEM_COLETA)
    return rt


def _c(user: User, id: int) -> Collector:
    return _rt(user, id).collector


# ---- maquinas -------------------------------------------------------------
@app.exception_handler(RequestValidationError)
async def _validation_error(_request, exc: RequestValidationError):
    """422 sem eco do corpo enviado: ele pode conter as senhas VNC."""
    errors = [{"loc": list(e.get("loc", ())), "msg": e.get("msg", ""), "type": e.get("type", "")}
              for e in exc.errors()]
    return JSONResponse({"detail": errors}, status_code=422)


class MachineIn(BaseModel):
    name: str
    kind: str
    host: str
    client_id: int | None = None
    opcua_port: int = 4840
    namespace: int | None = None
    ams_net_id: str = ""
    ads_port: int = 801
    vnc_enabled: bool | None = None
    vnc_port: int = 5900
    vnc_view_password: str = ""
    vnc_control_password: str = ""
    notes: str = ""


class MachineUpdate(BaseModel):
    """PUT parcial: so o que o cliente enviou muda."""
    name: str | None = None
    kind: str | None = None
    host: str | None = None
    client_id: int | None = None
    opcua_port: int | None = None
    namespace: int | None = None
    ams_net_id: str | None = None
    ads_port: int | None = None
    vnc_enabled: bool | None = None
    vnc_port: int | None = None
    vnc_view_password: str | None = None
    vnc_control_password: str | None = None
    notes: str | None = None
    clear_vnc_view_password: bool = False
    clear_vnc_control_password: bool = False


# ---- imagem de cada máquina (cards da lista) ------------------------------------
IMAGE_TYPES = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}
IMAGE_MAGIC = {"png": b"\x89PNG\r\n\x1a\n", "jpg": b"\xff\xd8\xff", "webp": b"RIFF"}
MAX_IMAGE_BYTES = 5 * 1024 * 1024


def _images_dir() -> Path:
    return Path(getattr(_fleet().settings, "imagens_dir", "") or "data/imagens")


def _image_file(id: int) -> Path | None:
    folder = _images_dir()
    for ext in IMAGE_MAGIC:
        f = folder / f"maquina-{id}.{ext}"
        if f.is_file():
            return f
    return None


def _image_version(id: int) -> int | None:
    f = _image_file(id)
    return int(f.stat().st_mtime) if f else None


def _remove_image(id: int) -> None:
    folder = _images_dir()
    for ext in IMAGE_MAGIC:
        (folder / f"maquina-{id}.{ext}").unlink(missing_ok=True)


@app.get("/api/machines/{id}/image")
def machine_image(id: int, user: User = Depends(auth.current_user)):
    """Quem vê a máquina vê a imagem (cliente: só as do próprio cliente)."""
    _machine_or_404(user, id)
    f = _image_file(id)
    if f is None:
        raise HTTPException(404, "Máquina sem imagem")
    return FileResponse(f, headers={"Cache-Control": "private, max-age=86400"})


@app.put("/api/machines/{id}/image")
async def set_machine_image(id: int, request: Request, user: User = Depends(auth.current_user)):
    """Corpo = a imagem (PNG, JPG ou WebP, até 5 MB). Só a conta mãe."""
    m = _machine_or_404(user, id)
    _require(user, "mae")
    data = await request.body()
    ext = IMAGE_TYPES.get(request.headers.get("content-type", "").split(";")[0].strip().lower())
    if ext is None or not data.startswith(IMAGE_MAGIC[ext]) or (ext == "webp" and data[8:12] != b"WEBP"):
        raise HTTPException(422, "Envie uma imagem PNG, JPG ou WebP.")
    if len(data) > MAX_IMAGE_BYTES:
        raise HTTPException(413, "Imagem grande demais (máximo 5 MB).")
    folder = _images_dir()
    folder.mkdir(parents=True, exist_ok=True)
    _remove_image(id)
    (folder / f"maquina-{id}.{ext}").write_bytes(data)
    _audit(request, user, m, f"trocou a imagem da máquina {m.name}")
    return {"image_v": _image_version(id)}


@app.delete("/api/machines/{id}/image", status_code=204)
def delete_machine_image(id: int, request: Request, user: User = Depends(auth.current_user)):
    m = _machine_or_404(user, id)
    _require(user, "mae")
    _remove_image(id)
    _audit(request, user, m, f"apagou a imagem da máquina {m.name}")
    return Response(status_code=204)


# ---- paradas: cada máquina tem as suas; motivos numa lista só, cuidada pela equipe ----------
class StopUpdate(BaseModel):
    reason: str | None = None  # None = sem motivo
    note: str | None = Field(None, max_length=2000)  # o que aconteceu (texto livre)


class ReasonIn(BaseModel):
    label: str = Field(max_length=80)


class ReasonUpdate(BaseModel):
    label: str | None = Field(None, max_length=80)
    active: bool | None = None
    planned: bool | None = None


@app.get("/api/machines/{id}/stops")
def stops(id: int, hours: float = Query(24, ge=1, le=24 * 31), user: User = Depends(auth.current_user)):
    """Paradas da máquina no período, com o tempo parado somado por motivo."""
    _need(user, 'paradas')
    c = _c(user, id)
    now = time.time()
    since = now - hours * 3600
    labels = _fleet().store.reason_labels()
    rows = c.storage.stops(since)
    by_reason: dict[str, dict] = {}
    for r in rows:
        end = r["ended"] or now
        r["duration"] = max(0.0, end - r["started"])  # duração total da parada
        r["in_period"] = max(0.0, end - max(r["started"], since))  # parte dentro do período
        r["open"] = r["ended"] is None
        r["reason_label"] = labels.get(r["reason"] or "", r["reason"]) if r["reason"] else None
        key = r["reason"] or ""
        agg = by_reason.setdefault(key, {"reason": r["reason"], "label": r["reason_label"] or "Sem motivo",
                                         "seconds": 0.0, "count": 0})
        agg["seconds"] += r["in_period"]
        agg["count"] += 1
    summary = sorted(by_reason.values(), key=lambda a: -a["seconds"])
    return {
        "since": since,
        "stops": rows,
        "summary": summary,
        "total_seconds": sum(a["seconds"] for a in summary),
        "unclassified": sum(1 for r in rows if not r["reason"]),
    }


@app.put("/api/machines/{id}/stops/{sid}")
def classify_stop(id: int, sid: int, body: StopUpdate, request: Request, user: User = Depends(auth.current_user)):
    """Motivo da parada: equipe e o cliente da máquina. Fica nos registros."""
    _need(user, 'paradas')
    m = _machine_or_404(user, id)
    c = _c(user, id)
    reason = body.reason or None
    note = None if body.note is None else body.note.strip()[:500]
    known = _fleet().store.reason_labels()
    if reason is None and note:
        reason = "outro"  # escreveu o que aconteceu sem escolher motivo: fica como Outro
    if reason is not None and reason not in known:
        raise HTTPException(422, "Motivo desconhecido.")
    try:
        r = c.storage.classify_stop(sid, reason, note)
    except KeyError:
        raise HTTPException(404, "Parada não encontrada.")
    r["reason_label"] = known.get(r["reason"] or "") if r["reason"] else None
    quando = time.strftime("%d/%m %H:%M", time.localtime(r["started"]))
    detail = f"parada de {quando} na máquina {m.name}: {r['reason_label'] or 'sem motivo'}"
    if r.get("note"):
        detail += f" ({r['note'][:120]})"
    _fleet().accounts.log("parada_classificada", user, machine_id=m.id, client_id=m.client_id,
                          ip=auth._ip(request), detail=detail)
    return r


@app.get("/api/stop-reasons")
def stop_reasons(user: User = Depends(auth.current_user)):
    _need(user, 'paradas')
    return {"reasons": _fleet().store.list_reasons()}


def _reason_audit(request: Request, user: User, detail: str) -> None:
    _fleet().accounts.log("cadastro", user, ip=auth._ip(request), detail=detail)


@app.post("/api/stop-reasons", status_code=201)
def add_stop_reason(body: ReasonIn, request: Request, user: User = Depends(auth.current_user)):
    _require(user, "mae", "tecnico")
    try:
        r = _fleet().store.add_reason(body.label)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    _reason_audit(request, user, f"criou o motivo de parada {r['label']}")
    return r


@app.put("/api/stop-reasons/{code}")
def update_stop_reason(code: str, body: ReasonUpdate, request: Request, user: User = Depends(auth.current_user)):
    _require(user, "mae", "tecnico")
    try:
        r = _fleet().store.update_reason(code, body.label, body.active, body.planned)
    except KeyError:
        raise HTTPException(404, "Motivo não encontrado.")
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    campos = ", ".join(k for k, v in body.model_dump().items() if v is not None) or "nada"
    _reason_audit(request, user, f"alterou o motivo de parada {r['label']} ({campos})")
    return r


# ---- OEE por máquina; turnos e parada mínima: equipe e o cliente da máquina ajustam ------------
def _oee_window(m: Machine, period: str, now: float) -> tuple[float, float, str]:
    midnight = datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    if period == "atual":
        shifts = oee_calc.parse_shifts(m.shifts) if m.shifts else []
        cur = oee_calc.current_shift(shifts, now) if shifts else None
        if cur:
            return cur[0], cur[1], f"Turno {cur[2]}"
        if shifts:  # tem turnos mas agora está fora deles: mostra o dia
            return midnight, now, "Hoje (fora dos turnos)"
        return midnight, now, "Hoje"
    if period == "hoje":
        return midnight, now, "Hoje"
    hours = {"8h": 8, "24h": 24}.get(period)
    if hours is None:
        raise HTTPException(422, "Período inválido (use atual, hoje, 8h ou 24h).")
    return now - hours * 3600, now, f"Últimas {hours} h"


@app.get("/api/machines/{id}/oee")
def oee(id: int, period: str = "atual", user: User = Depends(auth.current_user)):
    """OEE da máquina: disponibilidade x desempenho x qualidade."""
    _need(user, 'oee')
    m = _machine_or_404(user, id)
    c = _c(user, id)
    now = time.time()
    start, end, label = _oee_window(m, period, now)
    r = oee_calc.compute(c.storage, _fleet().store, m.id, start, end, now)
    r["label"] = label
    return r


@app.get("/api/machines/{id}/oee/daily")
def oee_daily(id: int, days: int = Query(7, ge=1, le=31), user: User = Depends(auth.current_user)):
    """OEE por dia (ou por turno, se a máquina tem turnos), mais recente primeiro."""
    _need(user, 'oee')
    m = _machine_or_404(user, id)
    c = _c(user, id)
    now = time.time()
    shifts = oee_calc.parse_shifts(m.shifts) if m.shifts else []
    today = datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0)
    rows = []
    for d in range(days):
        day = today - timedelta(days=d)
        windows = ([(day + timedelta(minutes=a), day + timedelta(minutes=b if b > a else b + 1440),
                     f"{a // 60:02d}:{a % 60:02d}–{b // 60:02d}:{b % 60:02d}") for a, b in shifts]
                   or [(day, day + timedelta(days=1), "Dia inteiro")])
        for ws, we, lab in windows:
            if ws.timestamp() >= now:
                continue
            r = oee_calc.compute(c.storage, _fleet().store, m.id, ws.timestamp(), we.timestamp(), now)
            if r["monitored_seconds"] < 60:
                continue  # o Monitor não leu essa máquina no período
            r["day"] = day.strftime("%d/%m")
            r["label"] = lab
            rows.append(r)
    return {"rows": sorted(rows, key=lambda r: -r["start"]), "shifts": m.shifts}


class OeeSettings(BaseModel):
    stop_min_seconds: int | None = None
    shifts: str | None = Field(None, max_length=200)


def _oee_settings(m: Machine) -> dict:
    return {"stop_min_seconds": m.stop_min_seconds, "shifts": m.shifts}


@app.get("/api/machines/{id}/oee-settings")
def get_oee_settings(id: int, user: User = Depends(auth.current_user)):
    _need(user, 'oee')
    return _oee_settings(_machine_or_404(user, id))


@app.put("/api/machines/{id}/oee-settings")
def put_oee_settings(id: int, body: OeeSettings, request: Request, user: User = Depends(auth.current_user)):
    """Turnos e tempo mínimo de parada da máquina: equipe e o cliente dela. Vale na hora
    (o coletor lê o tempo mínimo do cadastro a cada leitura)."""
    before = _machine_or_404(user, id)
    changes = body.model_dump(exclude_none=True)
    try:
        m = _fleet().store.update(id, changes) if changes else before
    except KeyError:
        raise HTTPException(404, NAO_ENCONTRADA)
    except ValueError as exc:
        raise HTTPException(422, str(exc)[:1].upper() + str(exc)[1:] + ".")
    parts = []
    if m.shifts != before.shifts:
        parts.append(f"turnos {m.shifts or 'dia inteiro'}")
    if m.stop_min_seconds != before.stop_min_seconds:
        s = m.stop_min_seconds
        parts.append(f"parada mínima {s // 60} min" if s % 60 == 0 else f"parada mínima {s} s")
    if parts:
        _fleet().accounts.log("cadastro", user, machine_id=m.id, client_id=m.client_id, ip=auth._ip(request),
                              detail=f"ajustou o OEE da máquina {m.name}: {'; '.join(parts)}")
    return _oee_settings(m)


# ---- ordens de produção: equipe e o cliente da máquina criam e mexem ----------------------
class OrderIn(BaseModel):
    code: str = Field(max_length=60)
    product: str = Field("", max_length=120)
    planned: int
    machine_id: int
    mold_id: int | None = None
    due: float | None = None
    notes: str = Field("", max_length=500)


class OrderUpdate(BaseModel):
    code: str | None = Field(None, max_length=60)
    product: str | None = Field(None, max_length=120)
    planned: int | None = None
    machine_id: int | None = None
    mold_id: int | None = None
    due: float | None = None
    notes: str | None = Field(None, max_length=500)


class OrderMove(BaseModel):
    direction: int  # -1 sobe, +1 desce


ORDEM_NAO_ENCONTRADA = "Ordem não encontrada."
_ORDER_ACTIONS = {"start": "iniciou a", "pause": "pausou a", "resume": "retomou a", "finish": "concluiu a",
                  "move": "mudou a posição na fila da"}


def _msg(exc: Exception) -> str:
    t = str(exc)
    return (t[:1].upper() + t[1:] + ("" if t.endswith(".") else ".")) if t else "Erro."


def _order_public(o: Order, names: dict, molds: dict) -> dict:
    d = o.public()
    d["machine_name"] = names.get(o.machine_id)
    m = molds.get(o.mold_id)
    d["mold"] = {"code": m.code, "name": m.name, "active_cavities": m.active_cavities} if m else None
    d["rate_per_hour"] = d["eta_seconds"] = None
    rt = _fleet().runtime(o.machine_id) if o.status == RUNNING else None
    if rt is not None and rt.collector is not None:  # ritmo pela produção da última hora
        now = time.time()
        rate = sum(v for _, v in _pieces_per_bucket(rt.collector.storage, now - 3600, 3600))
        if rate > 0:
            d["rate_per_hour"] = round(rate)
            if d["remaining"]:
                d["eta_seconds"] = round(d["remaining"] / rate * 3600)
    return d


def _order_reply(o: Order) -> dict:
    store = _fleet().store
    return _order_public(o, {m.id: m.name for m in store.list()}, {x.id: x for x in store.list_molds()})


def _order_or_404(user: User, id: int) -> tuple[Order, Machine]:
    o = _fleet().store.get_order(id)
    m = _fleet().store.get(o.machine_id) if o else None
    if o is None or m is None or not _visible(user, m):
        raise HTTPException(404, ORDEM_NAO_ENCONTRADA)
    return o, m


def _order_refs(user: User, machine_id: int | None, mold_id: int | None) -> None:
    """Máquina e molde citados no corpo: o que o usuário não vê é 'não encontrado' (422)."""
    store = _fleet().store
    if machine_id is not None:
        m = store.get(machine_id)
        if m is None or not _visible(user, m):
            raise HTTPException(422, "Máquina não encontrada.")
    if mold_id is not None:
        mold = store.get_mold(mold_id)
        if mold is None or not _mold_visible(user, mold):
            raise HTTPException(422, MOLDE_NAO_ENCONTRADO)


def _order_audit(request: Request, user: User, action: str, m: Machine, detail: str) -> None:
    _fleet().accounts.log(action, user, machine_id=m.id, client_id=m.client_id, ip=auth._ip(request), detail=detail)


@app.get("/api/orders")
def list_orders(machine_id: int | None = None, user: User = Depends(auth.current_user)):
    """Equipe: todas. Cliente: só as das máquinas dele."""
    _need(user, 'ordens')
    store = _fleet().store
    if machine_id is not None:
        _machine_or_404(user, machine_id)
    machines = {m.id: m for m in store.list() if _visible(user, m)}
    names = {i: m.name for i, m in machines.items()}
    molds = {x.id: x for x in store.list_molds()}
    return {"orders": [_order_public(o, names, molds) for o in store.list_orders(machine_id) if o.machine_id in machines]}


@app.post("/api/orders", status_code=201)
def add_order(body: OrderIn, request: Request, user: User = Depends(auth.current_user)):
    _need(user, 'ordens')
    _order_refs(user, body.machine_id, body.mold_id)
    try:
        o = _fleet().store.add_order(Order(None, **body.model_dump()))
    except ValueError as exc:
        raise HTTPException(422, _msg(exc))
    m = _fleet().store.get(o.machine_id)
    _order_audit(request, user, "cadastro", m, f"criou a ordem {o.code} ({o.planned} peças) na máquina {m.name}")
    return _order_reply(o)


@app.put("/api/orders/{id}")
def update_order(id: int, body: OrderUpdate, request: Request, user: User = Depends(auth.current_user)):
    _need(user, 'ordens')
    _order_or_404(user, id)
    changes = body.model_dump(exclude_unset=True)
    for k in ("code", "planned", "machine_id"):
        if k in changes and changes[k] is None:
            raise HTTPException(422, f"{k} não pode ficar vazio")
    _order_refs(user, changes.get("machine_id"), changes.get("mold_id"))
    try:
        o = _fleet().store.update_order(id, changes)
    except ValueError as exc:
        raise HTTPException(422, _msg(exc))
    m = _fleet().store.get(o.machine_id)
    _order_audit(request, user, "cadastro", m, f"alterou a ordem {o.code} ({', '.join(sorted(changes)) or 'nada'})")
    return _order_reply(o)


@app.delete("/api/orders/{id}", status_code=204)
def delete_order(id: int, request: Request, user: User = Depends(auth.current_user)):
    _need(user, 'ordens')
    o, m = _order_or_404(user, id)
    try:
        _fleet().store.delete_order(id)
    except ValueError as exc:
        raise HTTPException(409, _msg(exc))
    _order_audit(request, user, "cadastro", m, f"apagou a ordem {o.code} da máquina {m.name}")
    return Response(status_code=204)


@app.post("/api/orders/{id}/{action}")
def order_action(id: int, action: str, request: Request, body: OrderMove | None = None,
                 user: User = Depends(auth.current_user)):
    _need(user, 'ordens')
    _, m = _order_or_404(user, id)
    store = _fleet().store
    ops = {"start": store.start_order, "pause": store.pause_order, "resume": store.resume_order,
           "finish": store.finish_order}
    try:
        if action == "move":
            if body is None:
                raise HTTPException(422, "Informe a direção.")
            o = store.move_order(id, body.direction)
        elif action in ops:
            o = ops[action](id)
        else:
            raise HTTPException(404, "Ação desconhecida.")
    except ValueError as exc:
        raise HTTPException(409, _msg(exc))
    _order_audit(request, user, "ordem", m, f"{_ORDER_ACTIONS[action]} ordem {o.code} na máquina {m.name}")
    return _order_reply(o)


# ---- exportar relatórios (por máquina) -----------------------------------------------------
_MEDIA = {"csv": "text/csv; charset=utf-8",
          "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
          "pdf": "application/pdf"}
_FORMAT_NAME = {"csv": "CSV", "xlsx": "Excel", "pdf": "PDF"}
_FULL = ["resumo", "oee", "producao", "motivos", "paradas", "ordens", "parametros", "alarmes"]


def _slug(text: str) -> str:
    import re
    import unicodedata
    t = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", t).strip("-") or "maquina"


def _client_report_brand(client_id: int | None) -> tuple[bytes | None, str | None, bool]:
    """Logo e cor do cliente para o PDF: (logo, cor principal, tem aparência própria?).
    O relatório é da máquina do cliente, então leva a cara dele quem quer que baixe."""
    acc = getattr(app.state, "accounts", None)
    c = acc.get_client(client_id) if acc is not None and client_id is not None else None
    if c is None:
        return None, None, False
    f = branding.logo_file(branding.folder(app), c.id)
    logo = f.read_bytes() if f else None
    return logo, c.primary, bool(logo or c.primary or c.menu)


def _dashboard(user: User, m: Machine, hours: float) -> dict:
    mods = set(authz.user_modules(getattr(app.state, "accounts", None), user))
    end = time.time()
    return reports.dashboard(_c(user, m.id).storage, _fleet().store, m, end - hours * 3600, end, _pieces_per_bucket,
                             with_oee="oee" in mods, with_stops="paradas" in mods)


@app.get("/api/machines/{id}/dashboard")
def dashboard(id: int, hours: float = Query(24, ge=1, le=24 * 31), user: User = Depends(auth.current_user)):
    """Relatório de dashboard da máquina (página Relatórios e Senhora Chen)."""
    _need(user, 'relatorios', 'chen')
    return _dashboard(user, _machine_or_404(user, id), hours)


def _chart(user: User, m: Machine, names: list[str], hours: float, compare: bool) -> dict:
    c = _c(user, m.id)
    cat = charts.catalog(_zones(m, c), set(c.tags) or None)
    picked = charts.resolve(names, cat)  # ChartError se não der
    out = charts.build(c.storage, _fleet().store, m.id, picked, hours, compare)
    out["machine"] = m.name
    return out


@app.get("/api/machines/{id}/chart")
def chart(id: int, vars: str = Query(..., description="variáveis separadas por vírgula"),
          hours: float = Query(8, ge=1, le=24 * 7), compare: bool = False,
          user: User = Depends(auth.current_user)):
    """Gráfico livre (Senhora Chen): variáveis pelo nome, período e comparação com o período anterior."""
    _need(user, 'relatorios', 'chen')
    m = _machine_or_404(user, id)
    try:
        return _chart(user, m, [v for v in vars.split(",") if v.strip()], hours, compare)
    except charts.ChartError as e:
        raise HTTPException(400, str(e))


@app.get("/api/machines/{id}/export")
def export(id: int, request: Request, kind: str = "completo", format: str = "xlsx",
           hours: float = Query(24, ge=1, le=24 * 31), user: User = Depends(auth.current_user)):
    """Baixa um relatório da máquina: um tipo (CSV/Excel/PDF) ou o completo (Excel/PDF).
    Só dados de produção: nunca endereço, senha ou dado de conexão."""
    _need(user, 'relatorios')
    m = _machine_or_404(user, id)
    c = _c(user, id)
    if format not in _MEDIA:
        raise HTTPException(422, "Formato inválido (use csv, xlsx ou pdf).")
    kinds = _FULL if kind == "completo" else [kind]
    if any(k not in reports.KINDS for k in kinds):
        raise HTTPException(404, "Relatório desconhecido.")
    if kind == "completo" and format == "csv":
        raise HTTPException(422, "O relatório completo sai em Excel ou PDF; para CSV escolha um relatório.")
    end = time.time()
    start = end - hours * 3600
    client = _client_name(_fleet(), m.client_id)
    tables = [reports.build(k, c.storage, _fleet().store, m, start, end, _pieces_per_bucket, client_name=client)
              for k in kinds]
    period = f"{reports._dt(start)} a {reports._dt(end)}"
    if format == "csv":
        body = reports.to_csv(tables[0])
    elif format == "xlsx":
        body = reports.to_xlsx(tables)
    else:
        logo, accent, custom = _client_report_brand(m.client_id)
        body = reports.to_pdf(m.name, f"{client} · {period}" if client else period, tables,
                              logo=logo, accent=accent, powered_by=custom)
    titulo = "completo" if kind == "completo" else reports.KINDS[kind]
    _fleet().accounts.log("relatorio", user, machine_id=m.id, client_id=m.client_id, ip=auth._ip(request),
                          detail=f"baixou o relatório {titulo} da máquina {m.name} ({_FORMAT_NAME[format]}, {period})")
    name = f"relatorio_{_slug(m.name)}_{kind}_{datetime.fromtimestamp(end):%Y%m%d-%H%M}.{format}"
    return Response(body, media_type=_MEDIA[format], headers={"Content-Disposition": f'attachment; filename="{name}"'})


# ---- histórico de parâmetros (só leitura da máquina) ----------------------------------------
class ParamIgnore(BaseModel):
    tag: str = Field(max_length=120)
    ignored: bool = True


@app.get("/api/machines/{id}/param-changes")
def param_changes(id: int, hours: float = Query(24, ge=1, le=24 * 31), user: User = Depends(auth.current_user)):
    """Alterações de parâmetros da máquina (antes -> depois), mais recentes primeiro."""
    _need(user, 'parametros')
    st = _c(user, id).storage
    rows = st.param_changes(time.time() - hours * 3600)
    for r in rows:
        r["label"] = param_label(r["tag"])
        r["help"] = param_help(r["tag"])
    return {"changes": rows, "ignored": sorted(({"tag": t, "label": param_label(t)} for t in st.ignored_params()),
                                              key=lambda x: x["label"])}


@app.put("/api/machines/{id}/param-ignore")
def param_ignore(id: int, body: ParamIgnore, request: Request, user: User = Depends(auth.current_user)):
    """Esconde (ou volta a mostrar) uma variável no histórico desta máquina: equipe e o cliente dela.
    Não mexe na máquina: só muda o que o Monitor lista."""
    _need(user, 'parametros')
    m = _machine_or_404(user, id)
    st = _c(user, id).storage
    tag = body.tag.strip()
    if not tag:
        raise HTTPException(422, "Informe a variável.")
    was = tag in st.ignored_params()
    st.set_param_ignored(tag, body.ignored)
    if was != body.ignored:
        verb = "parou de acompanhar" if body.ignored else "voltou a acompanhar"
        _fleet().accounts.log("cadastro", user, machine_id=m.id, client_id=m.client_id, ip=auth._ip(request),
                              detail=f"{verb} {param_label(tag)} na máquina {m.name}")
    return {"tag": tag, "ignored": body.ignored}


# ---- Senhora Chen (assistente) ---------------------------------------------------------------
# Todos usam. Cada pergunta é de UM usuário sobre UMA máquina (ou nenhuma): as ferramentas chamam as
# mesmas rotas da tela com esse usuário, então o cliente só enxerga o que já enxerga na tela.
# As ferramentas só LEEM dados; nada vai para a máquina.
_ASK: contextvars.ContextVar[tuple[User, Machine | None] | None] = contextvars.ContextVar("ask", default=None)
SEM_MAQUINA_ESCOLHIDA = ("nenhuma máquina escolhida: peça para a pessoa escolher a máquina na tela da "
                         "Senhora Chen e perguntar de novo")


class _NoMachine(Exception):
    pass


def _ask_ctx() -> tuple[User, Machine]:
    ctx = _ASK.get()
    if ctx is None or ctx[1] is None:
        raise _NoMachine
    return ctx[0], ctx[1]


def _machine_tool(fn):
    """Ferramenta que precisa de máquina: sem máquina escolhida, devolve o aviso em vez de falhar."""
    def wrapper(**kw):
        try:
            return fn(**kw)
        except _NoMachine:
            return {"erro": SEM_MAQUINA_ESCOLHIDA}
    wrapper.__name__ = fn.__name__
    return wrapper


def _hm(ts: float | None) -> str | None:
    return None if ts is None else datetime.fromtimestamp(ts).strftime("%d/%m %H:%M")


def _rnd(v, n: int = 1):
    return round(v, n) if isinstance(v, (int, float)) and not isinstance(v, bool) else v


def _hours_arg(h, default: float, maximum: float = 24 * 7) -> float:
    try:
        h = float(h)
    except (TypeError, ValueError):
        return default
    return min(max(h, 1.0), maximum)


@_machine_tool
def _tool_estado_atual() -> dict:
    user, m = _ask_ctx()
    c = _c(user, m.id)
    st, vals = c.status(), c.values
    kpis = {}
    for tag, meta in KPI_META.items():
        v = vals.get(tag)
        if v is not None and meta["group"] != "temperatura":
            kpis[meta["label"]] = f"{_rnd(v, 2)} {meta['unit']}".strip()
    zonas = [{"zona": z[0], "atual_C": _rnd(vals.get(z[1])), "programado_C": _rnd(vals.get(z[2]))}
             for z in _zones(m, c) if vals.get(z[1]) is not None]
    store = _fleet().store
    mold = store.mounted_mold(m.id)
    running = [o for o in store.list_orders(m.id) if o.status == RUNNING]
    return {
        "maquina": m.name, "tipo": m.kind, "comunicando": st["connected"], "estado": st["state"],
        "ultima_leitura": _hm(st["last_ok"]),
        "alarmes_ativos": [alarm_label(t) for t in st["active_alarms"]],
        "indicadores": kpis, "temperaturas_canhao": zonas,
        "molde": ({"codigo": mold.get("mold_code"), "cavidades_ativas": mold.get("active_cavities")}
                  if mold and mold.get("mold_id") is not None else None),
        "ordem_em_andamento": ({"ordem": running[0].code, "produto": running[0].product,
                                "planejado": running[0].planned, "produzido": int(running[0].produced)}
                               if running else None),
    }


@_machine_tool
def _tool_producao(horas: float = 8) -> dict:
    user, m = _ask_ctx()
    h = _hours_arg(horas, 8)
    r = production(m.id, hours=h, user=user)
    por_hora = [{"inicio": _hm(b), "pecas": int(v)} for b, v in r["per_bucket"]][-48:]
    return {"periodo_h": h, "pecas_produzidas": int(r["produced"]), "pecas_ruins": int(r["bad"]),
            "ciclo_medio_s": _rnd(r["avg_cycle"], 2), "intervalo_min": r["bucket_seconds"] // 60,
            "por_intervalo": por_hora}


@_machine_tool
def _tool_paradas(horas: float = 24) -> dict:
    user, m = _ask_ctx()
    h = _hours_arg(horas, 24)
    r = stops(m.id, hours=h, user=user)
    return {
        "periodo_h": h, "paradas": len(r["stops"]), "tempo_parado_min": _rnd(r["total_seconds"] / 60),
        "sem_motivo": r["unclassified"],
        "por_motivo": [{"motivo": a["label"], "minutos": _rnd(a["seconds"] / 60), "vezes": a["count"]}
                       for a in r["summary"][:8]],
        "ultimas": [{"inicio": _hm(x["started"]), "minutos": _rnd(x["duration"] / 60),
                     "motivo": x["reason_label"] or "sem motivo", "em_andamento": x["open"]}
                    for x in r["stops"][:6]],
    }


@_machine_tool
def _tool_oee(periodo: str = "atual") -> dict:
    user, m = _ask_ctx()
    p = periodo if periodo in ("atual", "hoje", "8h", "24h") else "atual"
    r = oee(m.id, period=p, user=user)
    pct = lambda v: None if v is None else round(v * 100, 1)  # noqa: E731
    return {"periodo": r["label"], "oee_pct": pct(r["oee"]), "disponibilidade_pct": pct(r["availability"]),
            "desempenho_pct": pct(r["performance"]), "qualidade_pct": pct(r["quality"]),
            "produzindo_min": round(r["run_seconds"] / 60), "parada_nao_planejada_min": round(r["unplanned_stop_seconds"] / 60),
            "parada_planejada_min": round(r["planned_stop_seconds"] / 60), "sem_comunicacao_min": round(r["no_comm_seconds"] / 60),
            "ciclos": r["cycles"], "pecas": r["pieces"], "pecas_ruins": r["bad"], "avisos": r["warnings"]}


@_machine_tool
def _tool_ordens() -> dict:
    user, m = _ask_ctx()
    out = []
    for o in list_orders(machine_id=m.id, user=user)["orders"]:
        if o["status"] == "concluida":
            continue
        eta = o.get("eta_seconds")
        out.append({"ordem": o["code"], "produto": o.get("product"), "status": o["status"],
                    "planejado": o["planned"], "produzido": o["produced"], "faltam": o["remaining"],
                    "progresso_pct": o["progress"], "ritmo_pecas_h": o.get("rate_per_hour"),
                    "previsao_termino_h": None if eta is None else round(eta / 3600, 1)})
    return {"ordens_abertas": out[:10]}


@_machine_tool
def _tool_alarmes(horas: float = 24) -> dict:
    user, m = _ask_ctx()
    h = _hours_arg(horas, 24)
    r = alarms(m.id, hours=h, user=user)
    count: dict[str, int] = {}
    for e in r["events"]:
        count[e["label"]] = count.get(e["label"], 0) + 1
    return {"periodo_h": h, "comunicando": r["online"],
            "ativos_agora": [a["label"] for a in r["active"]] if r["online"] else "não dá para saber: sem comunicação",
            "ocorrencias": len(r["events"]),
            "mais_frequentes": [{"alarme": k, "vezes": v} for k, v in sorted(count.items(), key=lambda x: -x[1])[:8]],
            "ultimos": [{"alarme": e["label"], "inicio": _hm(e.get("started") or e.get("ts")),
                         "fim": _hm(e.get("ended"))} for e in r["events"][:8]]}


@_machine_tool
def _tool_parametros(horas: float = 24) -> dict:
    user, m = _ask_ctx()
    h = _hours_arg(horas, 24)
    rows = param_changes(m.id, hours=h, user=user)["changes"]
    return {"periodo_h": h, "alteracoes": len(rows),
            "ultimas": [{"quando": _hm(x.get("ts")), "parametro": x.get("label"), "nome_no_painel": x.get("tag"), "antes": _rnd(x.get("old")),
                         "depois": _rnd(x.get("new"))} for x in rows[:15]]}


@_machine_tool
def _tool_perifericos() -> dict:
    user, m = _ask_ctx()
    live_ = peripherals_live(m.id, as_="cliente", user=user)["peripherals"]  # sem dados de conexão
    ev = peripheral_events(m.id, hours=24, user=user)["events"]
    return {
        "perifericos": [{"nome": p["name"], "tipo": p["kind_label"], "estado": p["estado"], "situacao": p["state"],
                         "comunicando": p["connected"], "alarmes_ativos": p["active_events"]} for p in live_],
        "eventos_24h": [{"periferico": e["peripheral_name"], "evento": e["label"], "inicio": _hm(e["started"]),
                         "fim": _hm(e["ended"])} for e in ev[:10]],
    }


def _period_arg(periodo, default: str = "7d") -> str:
    p = str(periodo or default).lower().replace(" ", "")
    p = {"dia": "hoje", "24": "24h", "7": "7d", "semana": "7d", "30": "30d", "mes": "30d", "mês": "30d"}.get(p, p)
    return p if p in compare_calc.PERIODS else default


def _tool_comparar(periodo: str = "7d") -> dict:
    """Só as máquinas que quem perguntou enxerga (cliente: as dele)."""
    ctx = _ASK.get()
    p = _period_arg(periodo)
    fleet = _fleet()
    visible = [m for m in fleet.store.list() if ctx is not None and _visible(ctx[0], m)]
    return compare_calc.ranking_summary(compare_calc.compare(
        fleet, p, machines=visible, client_of=lambda m: _client_name(fleet, m.client_id)))


def _tool_mostrar_fabrica(periodo: str = "24h") -> dict:
    """Dashboard da fábrica na conversa: produção ao longo do tempo e paradas por motivo, somando as
    máquinas que quem perguntou enxerga. A tela desenha; aqui vai o resumo para ela comentar."""
    ctx = _ASK.get()
    if ctx is None:
        return {"erro": "sem usuário na conversa"}
    user = ctx[0]
    if "comparar" not in set(authz.user_modules(getattr(app.state, "accounts", None), user)):
        return {"erro": "o dashboard da fábrica faz parte do módulo Comparar, que não está liberado para este cliente"}
    p = _period_arg(periodo, "24h")
    fleet = _fleet()
    visible = [m for m in fleet.store.list() if _visible(user, m)]
    prod = compare_calc.production_timeline(fleet, p, visible)
    stops = compare_calc.stops_by_reason(fleet, p, visible)
    names = {m["id"]: m["name"] for m in stops["machines"]}
    panels = _PANELS.get()
    spec = {"tipo": "fabrica", "periodo": p}
    if panels is not None and spec not in panels:
        panels.append(spec)
    best = max(prod["buckets"], key=lambda b: sum(b["pieces"].values()), default=None)
    fmt_t = (lambda t: datetime.fromtimestamp(t).strftime("%d/%m")) if prod["bucket"] == "dia" else _hm
    return {
        "aviso": "o dashboard da fábrica já foi mostrado na conversa: comente o que chama atenção, sem listar tudo",
        "periodo": compare_calc.PERIODS[p],
        "pecas": sum(m["pieces"] for m in prod["machines"]),
        "producao_por_maquina": [{"maquina": m["name"], "pecas": m["pieces"]} for m in prod["machines"]],
        f"{prod['bucket']}_que_mais_produziu": best and {"inicio": fmt_t(best["t"]), "pecas": sum(best["pieces"].values())},
        "maiores_motivos_de_parada": [
            {"motivo": r["label"], "minutos": r["minutes"], "vezes": r["count"], "planejada": r["planned"],
             "maquina_que_mais_parou": names.get(int(max(r["by_machine"], key=r["by_machine"].get)), "")}
            for r in stops["reasons"][:5]],
        "minutos_sem_comunicacao": stops["no_comm_minutes"],
    }


_KB: dict[str, KnowledgeBase] = {}


def _kb() -> KnowledgeBase:
    folder = getattr(_fleet().settings, "conhecimento_dir", "")
    if folder not in _KB:
        _KB[folder] = KnowledgeBase(folder)
    return _KB[folder]


_KIND_DESC = {"em63": "painel B&R por OPC-UA (EUROMAP)", "chy": "controlador CHY da Chen Hsong", "chy_painel": "painel CHY lido direto (OPC-UA do painel)",
              "ads": "painel Beckhoff (ADS)", "inovance": "controlador Inovance", "demo": "dados simulados"}


def _machine_desc(m: Machine | None, user: User) -> str:
    quem = ("um usuário do cliente (só enxerga as máquinas desse cliente)" if user.role == "cliente"
            else "alguém da equipe Chen Hsong")
    if m is None:
        return f"{SEM_MAQUINA_ESCOLHIDA}. Quem pergunta: {quem}"
    kind = _KIND_DESC.get(m.kind, m.kind)
    painel = FAMILIAS[familia_da_maquina(m)]
    return (f"{m.name} (painel {painel}; conexão: {kind}; confirme modelo e controlador com o usuário). "
            f"Quem pergunta: {quem}")


def _tool_manual(busca: str = "", familia: str = "") -> dict:
    kb = _kb()
    if not kb.documents:
        return {"erro": "a base de manuais não está instalada no servidor (pasta CONHECIMENTO_DIR vazia)"}
    achados = kb.search(str(busca)[:300], str(familia)[:60])
    if not achados:
        return {"resultado": "nada encontrado nos manuais para essa busca", "documentos": kb.documents}
    return {"trechos": achados}


# De quais serviços do Auvo veio a resposta (a IA não recebe isto; só a tela da equipe).
_SERVICE_HITS: contextvars.ContextVar[list | None] = contextvars.ContextVar("service_hits", default=None)


def _services() -> ServicesBase | None:
    sync = getattr(app.state, "auvo", None)
    if sync is None:
        return None
    kb = getattr(app.state, "services_kb", None)
    if kb is None or kb.store is not sync.store:
        kb = app.state.services_kb = ServicesBase(sync.store)
    return kb


def _tool_servicos(busca: str = "") -> dict:
    """Casos parecidos já resolvidos. O texto sai sem nome de cliente, pessoa, data ou link."""
    ctx = _ASK.get()
    kb = _services()
    achados = kb.search(str(busca)[:300]) if kb is not None and ctx is not None else []
    if not achados:
        return {"resultado": "nenhum caso parecido registrado"}
    hits = _SERVICE_HITS.get()
    if hits is not None:
        hits += [h["origem"] for h in achados if h["origem"] not in hits]
    equipe = ctx[0].role in ("mae", "tecnico")
    frase = "Em casos parecidos, resolveu: ..." if equipe else "Costuma resolver: ..."
    aviso = ("Use só os casos com o MESMO sintoma da pergunta; ignore os outros, sem comentar. Se houver, junto com o "
             f'manual, escreva uma linha "{frase}" dizendo o que foi achado e o que foi feito (peça, ajuste, medida), '
             "sem inventar nada além do caso. Caso parecido não prova a causa: apresente como possibilidade.")
    if not equipe:
        aviso += (" Responda só com o conhecimento técnico: não diga que veio de um serviço, chamado, relato ou de "
                  "outro cliente. Se perguntarem a fonte, diga que é a experiência da assistência técnica da Chen Hsong.")
    return {"aviso": aviso, "casos": [{k: h[k] for k in ("pedido", "servico", "pendencia") if h[k]} for h in achados]}


_LIBS: dict[str, Library] = {}
# Trechos de manuais/vídeos que a Senhora Chen consultou nesta pergunta (viram botões na tela).
_LIB_HITS: contextvars.ContextVar[list | None] = contextvars.ContextVar("lib_hits", default=None)


def _lib() -> Library:
    folder = getattr(_fleet().settings, "biblioteca_dir", "") or "data/biblioteca"
    if folder not in _LIBS:
        _LIBS[folder] = Library(folder)
    return _LIBS[folder]


def _lib_families() -> list[str]:
    ctx = _ASK.get()
    m = ctx[1] if ctx else None
    return [familia_da_maquina(m), "geral"] if m is not None else list(FAMILIAS)


def _tool_biblioteca(busca: str = "") -> dict:
    fams = _lib_families()
    achados = _lib().search(str(busca)[:300], fams)
    hits = _LIB_HITS.get()
    if hits is not None:
        hits += achados
    achados = [{k: v for k, v in h.items() if k != "minutos_do_trecho"} for h in achados]
    painel = FAMILIAS[fams[0]] if len(fams) == 2 else "todos os painéis"
    if not achados:
        cat = _lib().catalog(fams)
        return {"resultado": f"nada encontrado nos manuais e vídeos ({painel}) para essa busca",
                "material_cadastrado": cat or "nenhum manual ou vídeo cadastrado para este painel"}
    return {"painel": painel, "trechos": achados}


def _lib_has_text() -> bool:
    return any(i.get("transcricao") or i.get("texto_paginas") for i in _lib().items(_lib_families()))


_MINUTO = re.compile(r"\b(\d{1,2}:\d{2})\b")


def _sources(reply: str, hits: list[dict]) -> list[dict]:
    """Vídeos/manuais citados na resposta (pelo título), um por arquivo, no minuto que ela citou."""
    text = lib._fold(reply)
    cited_minutes = _MINUTO.findall(reply)
    chosen: dict[tuple, dict] = {}
    for h in hits:
        if lib._fold(h["titulo"]) not in text:
            continue
        key = (h["familia"], h["id"])
        minutes = h.get("minutos_do_trecho") or {}
        said = next((m for m in cited_minutes if m in minutes), None)
        if said:
            h = {**h, "minuto": said, "segundos": minutes[said]}
        if key not in chosen or (said and not chosen[key]["_m"]):
            chosen[key] = {**h, "_m": bool(said)}
    keep = ("familia", "id", "titulo", "tipo", "minuto", "segundos", "pagina")
    return [{k: h.get(k) for k in keep} for h in chosen.values()][:3]


# Painéis que a Senhora Chen pediu para mostrar nesta resposta (a tela desenha; ela só escolhe).
_PANELS: contextvars.ContextVar[list | None] = contextvars.ContextVar("panels", default=None)


@_machine_tool
def _tool_mostrar_dashboard(horas: float = 24) -> dict:
    user, m = _ask_ctx()
    h = _hours_arg(horas, 24)
    d = _dashboard(user, m, h)
    panels = _PANELS.get()
    if panels is not None and not any(p.get("machine_id") == m.id and p.get("horas") == h for p in panels):
        panels.append({"tipo": "dashboard", "machine_id": m.id, "horas": int(h) if h == int(h) else h})
    fraco = min(d["per_bucket"], key=lambda b: b["pieces"]) if d["per_bucket"] else None
    top = (d["stops_by_reason"] or [None])[0]
    return {
        "aviso": "o dashboard já foi mostrado na conversa: comente só o que chama atenção, sem repetir a tabela",
        "periodo_h": h, "pecas": d["kpis"]["pieces"], "refugo": d["kpis"]["bad"],
        "paradas": d["kpis"]["stops"], "tempo_parado_min": d["kpis"]["stopped_min"],
        "intervalo": d["bucket"], "intervalo_mais_fraco": fraco and {"inicio": fraco["label"], "pecas": fraco["pieces"]},
        "maior_motivo_de_parada": top and {"motivo": top["reason"], "minutos": top["minutes"]},
        "oee": d["oee"],
    }


@_machine_tool
def _tool_mostrar_grafico(variaveis: list | str = (), horas: float = 8, comparar_periodo_anterior: bool = False) -> dict:
    user, m = _ask_ctx()
    h = _hours_arg(horas, 8)
    names = [variaveis] if isinstance(variaveis, str) else list(variaveis or [])
    names = [x for n in names for x in str(n).split(",") if x.strip()] or ["pecas"]  # sem variável: produção
    compare = bool(comparar_periodo_anterior)
    try:
        d = _chart(user, m, names, h, compare)
    except charts.ChartError as e:
        c = _c(user, m.id)
        return {"erro": str(e), "disponiveis": [v.label for v in charts.catalog(_zones(m, c), set(c.tags) or None)]}
    keys = list(dict.fromkeys(s["key"] for s in d["series"]))
    panels = _PANELS.get()
    spec = {"tipo": "grafico", "machine_id": m.id, "horas": int(h) if h == int(h) else h,
            "variaveis": keys, "comparar": compare}
    if panels is not None and spec not in panels:
        panels.append(spec)
    resumo = []
    for s in (x for x in d["series"] if not x["previous"]):
        r = {"variavel": s["label"], "unidade": s["unit"], **charts.summary(s, d["kind"])}
        for k in ("maior_em", "menor_em"):
            if k in r:
                r[k] = _hm(r[k])
        if compare:
            prev = next(x for x in d["series"] if x["previous"] and x["key"] == s["key"])
            ps = charts.summary(prev, d["kind"])
            for k in ("total", "media"):
                if k in ps:
                    r[f"{k}_periodo_anterior"] = ps[k]
        resumo.append(r)
    return {"aviso": "o gráfico já foi mostrado na conversa: comente o que chama atenção, sem listar os pontos",
            "periodo_h": h, "tipo": "barras" if d["kind"] == "bar" else "linha",
            "intervalo_min": (d["bucket_seconds"] or 0) // 60 or None, "series": resumo}


_H = {"type": "object", "properties": {"horas": {"type": "number", "description": "período em horas (1 a 168)"}}}
_NONE = {"type": "object", "properties": {}}
ASSISTANT_TOOLS = [
    Tool("estado_atual", "Situação agora da injetora escolhida: comunicação, estado, alarmes ativos, indicadores do último ciclo, temperaturas, molde e ordem em andamento.", _NONE, _tool_estado_atual),
    Tool("producao", "Peças produzidas, peças ruins e ciclo médio no período, com peças por intervalo (hora).", _H, _tool_producao),
    Tool("paradas", "Paradas no período: tempo parado, quantidade, paradas sem motivo e tempo por motivo.", _H, _tool_paradas),
    Tool("oee", "OEE e suas três partes (disponibilidade, desempenho, qualidade) com os tempos de perda.",
         {"type": "object", "properties": {"periodo": {"type": "string", "enum": ["atual", "hoje", "8h", "24h"],
                                                       "description": "atual = turno atual (ou hoje sem turnos)"}}}, _tool_oee),
    Tool("ordens", "Ordens de produção abertas da máquina: planejado, produzido, faltam, ritmo e previsão de término.", _NONE, _tool_ordens),
    Tool("alarmes", "Alarmes ativos agora e ocorrências no período, com os mais frequentes.", _H, _tool_alarmes),
    Tool("parametros_alterados", "Alterações de parâmetros da máquina no período (antes e depois).", _H, _tool_parametros),
    Tool("comparar_maquinas", "Compara as máquinas que a pessoa enxerga, no mesmo período: peças, refugo, OEE (disponibilidade, desempenho, qualidade), horas produzindo e paradas, maior motivo de parada, ciclo médio x padrão e peças por hora, já com ranking. Use para 'qual rendeu mais/menos', 'compare as máquinas', 'ranking'.",
         {"type": "object", "properties": {
             "periodo": {"type": "string", "enum": ["hoje", "24h", "7d", "30d"], "description": "período (padrão 7d)"}}},
         _tool_comparar),
    Tool("mostrar_dashboard_fabrica", "MOSTRA na conversa o dashboard da FÁBRICA (todas as máquinas que a pessoa enxerga): produção ao longo do período, uma cor por máquina, e paradas por motivo somando as máquinas. Use para 'dashboard da fábrica', 'como foi a fábrica', 'gráfico de todas as máquinas'. Para uma máquina só, use mostrar_dashboard.",
         {"type": "object", "properties": {
             "periodo": {"type": "string", "enum": ["hoje", "24h", "7d", "30d"], "description": "período (padrão 24h)"}}},
         _tool_mostrar_fabrica),
    Tool("manual_chen_hsong", "Busca na base técnica da Chen Hsong: alarmes B&R SmartMold 9 e Inovance ES810, triagem por sintoma e catálogos (DM III, FOCUS SVP/2, JM MK6, MK6 Large, MK6 PRO, MK6.6/BR, JM-PET, SM TP, SPARK AE/EH, SPEED Servo, UPVC). Devolve trechos com documento e página.",
         {"type": "object", "properties": {
             "busca": {"type": "string", "description": "palavras-chave: código e texto do alarme, sintoma, peça ou especificação"},
             "familia": {"type": "string", "description": "família/modelo/controlador, se souber (ex.: JM MK6 PRO, B&R SmartMold 9)"}},
          "required": ["busca"]}, _tool_manual),
    Tool("servicos_anteriores", "Busca em serviços de manutenção já concluídos: o que foi pedido e como foi resolvido em casos parecidos. Use em falha, alarme, defeito ou peça que costuma dar problema.",
         {"type": "object", "properties": {
             "busca": {"type": "string", "description": "sintoma, alarme, peça e modelo, em palavras-chave"}},
          "required": ["busca"]}, _tool_servicos, has_content=lambda: bool(_services())),
    Tool("manuais_e_videos", "Busca nos vídeos de treinamento e manuais cadastrados para o PAINEL desta máquina (CHY, B&R, Beckhoff ou Inovance) e nos gerais: como operar, ajustar, configurar, onde fica cada tela. Devolve trechos com título, minuto do vídeo (ou página do manual).",
         {"type": "object", "properties": {
             "busca": {"type": "string", "description": "o que a pessoa quer saber, em palavras-chave"}},
          "required": ["busca"]}, _tool_biblioteca, has_content=lambda: _lib_has_text()),
    Tool("mostrar_grafico", "MOSTRA na conversa um gráfico das variáveis pedidas, com o histórico real da máquina. "
         "Variáveis pelo nome do dia a dia: 'peças', 'refugo', 'ciclo', 'temperatura do bico', 'zona 3', 'temperaturas' (todas as zonas), "
         "'pressão de injeção', 'colchão', 'dosagem', 'óleo'... Peças/refugo saem em barras; os outros em linha; não misture os dois. "
         "Use comparar_periodo_anterior para 'hoje x ontem' (24 h) ou 'esta semana x a anterior' (168 h). "
         "Se a variável não existir, a resposta traz a lista das disponíveis.",
         {"type": "object", "properties": {
             "variaveis": {"type": "array", "items": {"type": "string"}, "description": "até 4 variáveis"},
             "horas": {"type": "number", "description": "período em horas (1 a 168)"},
             "comparar_periodo_anterior": {"type": "boolean"}},
          "required": ["variaveis"]}, _tool_mostrar_grafico),
    Tool("mostrar_dashboard", "MOSTRA na conversa o dashboard pronto da máquina (números do período, peças por hora, paradas por motivo e OEE). Use quando pedirem dashboard, painel, gráfico ou visão geral da produção.", _H, _tool_mostrar_dashboard),
    Tool("perifericos", "Periféricos ligados à máquina (ex.: alimentador Shini): estado agora e eventos das últimas 24 h.", _NONE, _tool_perifericos),
]


def _assistant() -> Assistant:
    s = _fleet().settings
    cfgs = build_configs(getattr(s, "ia_provider", "groq"), getattr(s, "ia_api_key", ""),
                         getattr(s, "ia_model", ""), getattr(s, "ia_base_url", ""), getattr(s, "ia_keys", None))
    return Assistant(cfgs, ASSISTANT_TOOLS, transport=getattr(app.state, "assistant_transport", None))


class ChatMessage(BaseModel):
    role: str
    content: str


class ChatIn(BaseModel):
    messages: list[ChatMessage]
    machine_id: int | None = None  # None: a única máquina que a pessoa vê, se for uma só


@app.get("/api/assistant/status")
def assistant_status(user: User = Depends(auth.current_user)):
    _need(user, 'chen')
    a = _assistant()
    _, model = a.config.resolved()
    limit = int(getattr(_fleet().settings, "ia_limite_dia_cliente", 0) or 0)
    return {"configured": bool(a.ready), "provider": a.config.provider, "model": model,
            "providers": [c.provider for c in a.ready], "voice": bool(a.stt_ready),
            "knowledge": [d for d in _kb().documents if d != "Introdução"],
            "tts": getattr(_fleet().settings, "ia_tts", ""),
            "tools": [t.name for t in ASSISTANT_TOOLS if user.role in ("mae", "tecnico") or t.name != "servicos_anteriores"],
            "limit_per_day": limit if user.role == "cliente" else 0,
            "used_today": _questions_today(user) if user.role == "cliente" and limit else None}


def _questions_today(user: User) -> int:
    midnight = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    return sum(1 for r in _fleet().accounts.audit(user_id=user.id, since=midnight, limit=10000)
               if r["action"] == "assistente")


@app.post("/api/assistant/chat")
async def assistant_chat(body: ChatIn, request: Request, user: User = Depends(auth.current_user)):
    _need(user, 'chen')
    if body.machine_id is not None:
        m = _machine_or_404(user, body.machine_id)
    else:
        mine = [x for x in _fleet().store.list() if _visible(user, x)]
        m = mine[0] if len(mine) == 1 else None
    limit = int(getattr(_fleet().settings, "ia_limite_dia_cliente", 0) or 0)
    if user.role == "cliente" and limit and _questions_today(user) >= limit:
        raise HTTPException(429, f"Você chegou ao limite de {limit} perguntas por dia para a Senhora Chen. "
                                 "Amanhã libera de novo.")
    hits: list[dict] = []
    panels: list[dict] = []
    services: list[dict] = []
    t_hits, t_ask, t_pan = _LIB_HITS.set(hits), _ASK.set((user, m)), _PANELS.set(panels)
    t_serv = _SERVICE_HITS.set(services)
    try:
        reply = await _assistant().ask([x.model_dump() for x in body.messages[-20:]], _machine_desc(m, user),
                                       _kb().guide())
    except AssistantError as exc:
        raise HTTPException(503, str(exc))
    finally:
        _SERVICE_HITS.reset(t_serv)
        _LIB_HITS.reset(t_hits)
        _ASK.reset(t_ask)
        _PANELS.reset(t_pan)
    _fleet().accounts.log("assistente", user, machine_id=m.id if m else None, client_id=m.client_id if m else None,
                          ip=auth._ip(request),
                          detail=f"perguntou à Senhora Chen ({'máquina ' + m.name if m else 'sem máquina escolhida'})")
    out = {"reply": reply.text, "tools_used": reply.tools_used, "model": reply.model, "provider": reply.provider,
           "fontes": _sources(reply.text, hits), "paineis": panels}
    if user.role not in ("mae", "tecnico"):  # para o cliente, só a resposta: nem sinal dos serviços de outros
        out["tools_used"] = [t for t in reply.tools_used if t != "servicos_anteriores"]
    else:
        out["servicos"] = services[:5]
    return out


class SpeakIn(BaseModel):
    text: str = Field(max_length=6000)


@app.post("/api/assistant/speak")
async def assistant_speak(body: SpeakIn, user: User = Depends(auth.current_user)):
    """Texto -> mp3 com voz natural. 503 = a tela usa a voz do navegador."""
    _need(user, 'chen')
    s = _fleet().settings
    keys = getattr(s, "ia_keys", None) or {}
    try:
        audio, provider = await synthesize(body.text, getattr(s, "ia_tts", ""), getattr(s, "ia_tts_voice", ""),
                                           keys.get("openai", ""),
                                           transport=getattr(app.state, "assistant_transport", None))
    except TTSError as exc:
        raise HTTPException(503, f"Voz natural indisponível ({exc}).")
    return Response(audio, media_type="audio/mpeg", headers={"X-Voz": provider, "Cache-Control": "no-store"})


@app.get("/api/assistant/speak")
async def assistant_speak_stream(t: str = Query("", max_length=6000), user: User = Depends(auth.current_user)):
    """Mesma voz, mas em streaming: o navegador começa a tocar no 1º pedaço (GET para o <audio>)."""
    _need(user, 'chen')
    s = _fleet().settings
    keys = getattr(s, "ia_keys", None) or {}
    try:
        chunks, provider = await tts_stream(t, getattr(s, "ia_tts", ""), getattr(s, "ia_tts_voice", ""),
                                            keys.get("openai", ""),
                                            transport=getattr(app.state, "assistant_transport", None))
    except TTSError as exc:
        raise HTTPException(503, f"Voz natural indisponível ({exc}).")
    return StreamingResponse(chunks, media_type="audio/mpeg", headers={"X-Voz": provider, "Cache-Control": "no-store"})


@app.post("/api/assistant/transcribe")
async def assistant_transcribe(request: Request, user: User = Depends(auth.current_user)):
    """Voz -> texto. Corpo = o áudio gravado no navegador (sem multipart)."""
    _need(user, 'chen')
    audio = await request.body()
    if len(audio) > 10 * 1024 * 1024:
        raise HTTPException(413, "Áudio grande demais.")
    try:
        text = await _assistant().transcribe(audio, request.headers.get("content-type", "audio/webm"))
    except AssistantError as exc:
        raise HTTPException(503, str(exc))
    return {"text": text}


# ---- manuais e vídeos de cada painel ----------------------------------------------------------
# Ver e assistir: todos os logados. Enviar, renomear, legenda, transcrever e apagar: só a equipe.
_LIB_JOBS: dict[tuple[str, str], asyncio.Task] = {}


def _lib_audit(request: Request, user: User, detail: str) -> None:
    _fleet().accounts.log("cadastro", user, ip=auth._ip(request), detail=detail)


def _lib_item_or_404(familia: str, id: str) -> dict:
    if familia not in FAMILIAS:
        raise HTTPException(404, "Painel desconhecido.")
    item = _lib().get(familia, id)
    if item is None:
        raise HTTPException(404, "Arquivo não encontrado na biblioteca.")
    return item


async def _run(*cmd: str) -> tuple[int, bytes, bytes]:
    proc = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    out, err = await proc.communicate()
    return proc.returncode or 0, out, err


def _ffmpeg() -> str | None:
    """ffmpeg do sistema ou o que vem com o pacote imageio-ffmpeg (sem precisar do apt)."""
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:  # pacote ausente ou sem binário para esta plataforma
        return None


_DURATION = re.compile(rb"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")


async def _extract_audio(video: Path) -> tuple[bytes, float | None]:
    """Áudio mono 16 kHz / 32 kbps em mp3: ~240 KB por minuto, cabe no limite de 25 MB do Groq."""
    exe = _ffmpeg()
    if not exe:
        raise AssistantError("O servidor não tem o ffmpeg (precisa dele para tirar o áudio do vídeo). "
                             "Rode de novo o ./run.sh para instalar as dependências.")
    with tempfile.TemporaryDirectory() as tmp:
        dst = Path(tmp) / "audio.mp3"
        code, _, err = await _run(exe, "-hide_banner", "-y", "-i", str(video), "-vn", "-ac", "1",
                                  "-ar", "16000", "-b:a", "32k", str(dst))
        m = _DURATION.search(err)
        duration = round(int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3)), 1) if m else None
        if code != 0 or not dst.is_file():
            log.warning("ffmpeg falhou: %s", err.decode(errors="replace")[-400:])
            raise AssistantError("Não consegui tirar o áudio do vídeo (arquivo sem áudio ou corrompido).")
        return dst.read_bytes(), duration


async def _process_item(familia: str, id: str) -> None:
    """Vídeo: transcreve com os tempos e traduz para o português. Documento: extrai o texto."""
    library = _lib()
    item = library.get(familia, id)
    if item is None:
        return
    if item["tipo"] == "documento":
        await asyncio.to_thread(library.extract_text, item)
        now = next((i for i in (library.get(f, id) for f in FAMILIAS) if i), None)
        if now and "texto_paginas" not in item and now["familia"] != item["familia"]:
            item = now  # mudou de painel antes de abrir o arquivo: lê no lugar novo
            await asyncio.to_thread(library.extract_text, item)
        text = {"texto_paginas": item["texto_paginas"]} if "texto_paginas" in item else {}
        library.apply(id, status="pronto", **text)
        return
    if library.apply(id, status="transcrevendo", erro="") is None:
        return
    duration = None
    try:
        if not _assistant().video_stt_ready:
            raise AssistantError("Para transcrever vídeos falta a chave do Groq ou da OpenAI no .env.")
        audio, duration = await _extract_audio(library.file_of(item))
        item["duracao"] = duration
        lang, segs = await _assistant().transcribe_segments(audio)
        if lang and lang != "pt" and segs:
            try:
                pt = await _assistant().translate_lines([s["texto"] for s in segs], lang)
                for s, t in zip(segs, pt):
                    s["pt"] = t
            except AssistantError as exc:  # sem tradução a transcrição original ainda serve
                log.warning("tradução da transcrição falhou: %s", exc)
        library.apply(id, transcricao=segs, idioma=lang, duracao=duration, status="pronto", erro="")
    except AssistantError as exc:
        library.apply(id, status="sem_transcricao", erro=str(exc), duracao=duration)
    except Exception:
        log.exception("falha ao processar %s/%s", familia, id)
        library.apply(id, status="sem_transcricao", erro="Erro inesperado ao transcrever. Veja o log do Monitor.")


def _start_processing(familia: str, id: str) -> None:
    key = (familia, id)
    job = _LIB_JOBS.get(key)
    if job and not job.done():
        return
    _LIB_JOBS[key] = asyncio.get_running_loop().create_task(_process_item(familia, id))


@app.get("/api/biblioteca")
async def biblioteca_list(familia: str = Query("", max_length=20), machine_id: int | None = None,
                          user: User = Depends(auth.current_user)):
    """Sem familia: tudo. Com familia: aquele painel + os gerais. machine_id: marca o painel dessa máquina."""
    _need(user, 'biblioteca')
    fams = None
    if familia:
        if familia not in FAMILIAS:
            raise HTTPException(404, "Painel desconhecido.")
        fams = [familia] if familia == "geral" else [familia, "geral"]
    machine = _machine_or_404(user, machine_id) if machine_id is not None else None
    return {"familias": FAMILIAS, "painel_aberto": familia_da_maquina(machine) if machine else None,
            "transcreve": bool(_assistant().video_stt_ready),
            "max_mb": getattr(_fleet().settings, "biblioteca_max_mb", 1024),
            "pode_editar": user.role in ("mae", "tecnico"),
            "itens": [Library.public(i) for i in _resume_pending(_lib().items(fams))]}


def _resume_pending(items: list[dict]) -> list[dict]:
    """Vídeo que ficou na fila (ex.: o Monitor reiniciou no meio da transcrição) volta a ser processado."""
    for i in items:
        job = _LIB_JOBS.get((i["familia"], i["id"]))
        if i.get("status") in ("aguardando", "transcrevendo") and not (job and not job.done()):
            _start_processing(i["familia"], i["id"])
    return items


@app.get("/api/biblioteca/{familia}/{id}")
def biblioteca_item(familia: str, id: str, user: User = Depends(auth.current_user)):
    _need(user, 'biblioteca')
    return Library.public(_lib_item_or_404(familia, id), with_transcript=True)


@app.get("/api/biblioteca/{familia}/{id}/arquivo")
def biblioteca_file(familia: str, id: str, download: bool = False, user: User = Depends(auth.current_user)):
    """Serve o arquivo (com Range: o vídeo pula direto para o minuto). download=1 baixa com o nome original."""
    _need(user, 'biblioteca')
    item = _lib_item_or_404(familia, id)
    path = _lib().file_of(item)
    if not path.is_file():
        raise HTTPException(404, "O arquivo sumiu da pasta da biblioteca.")
    name = item.get("nome_original") or item["arquivo"]
    return FileResponse(path, media_type=lib.media_type(item["arquivo"]),
                        filename=name if download else None,
                        content_disposition_type="attachment" if download else "inline",
                        headers={"Cache-Control": "private, max-age=3600"})


@app.post("/api/biblioteca/{familia}", status_code=201)
async def biblioteca_upload(familia: str, request: Request, nome: str = Query(..., max_length=200),
                            titulo: str = Query("", max_length=120), user: User = Depends(auth.current_user)):
    """Corpo = o arquivo, sem multipart (vídeos grandes vão direto para o disco, em pedaços). Só a equipe."""
    _require(user, "mae", "tecnico")
    if familia not in FAMILIAS:
        raise HTTPException(404, "Painel desconhecido.")
    library = _lib()
    try:
        item = library.new_item(familia, nome, titulo.strip())
    except ValueError:
        raise HTTPException(422, "Tipo de arquivo não aceito. Vídeo: MP4, WebM ou MOV. Documento: PDF, TXT, MD, "
                                 "Word, Excel, PowerPoint, PNG ou JPG.")
    limit = getattr(_fleet().settings, "biblioteca_max_mb", 1024) * 1024 * 1024
    dst = library.file_of(item)
    tmp = dst.with_suffix(dst.suffix + ".parte")
    size, head = 0, b""
    try:
        with tmp.open("wb") as f:
            async for chunk in request.stream():
                if len(head) < 16:
                    head += chunk[:16]
                size += len(chunk)
                if size > limit:
                    raise HTTPException(413, f"Arquivo grande demais (máximo {limit // (1024 * 1024)} MB).")
                f.write(chunk)
        if size == 0:
            raise HTTPException(422, "O arquivo chegou vazio.")
        if not lib.looks_valid(dst.suffix, head):
            raise HTTPException(422, "O conteúdo do arquivo não confere com a extensão. Envie o arquivo original.")
        tmp.replace(dst)
    finally:
        tmp.unlink(missing_ok=True)
    item["tamanho"] = size
    library.save(item)
    _start_processing(familia, item["id"])
    _lib_audit(request, user, f"enviou {'o vídeo' if item['tipo'] == 'video' else 'o documento'} "
                              f"\"{item['titulo']}\" para a biblioteca ({FAMILIAS[familia]})")
    return Library.public(item)


class LibItemUpdate(BaseModel):
    titulo: str | None = None
    familia: str | None = None


@app.patch("/api/biblioteca/{familia}/{id}")
def biblioteca_update(familia: str, id: str, body: LibItemUpdate, request: Request,
                      user: User = Depends(auth.current_user)):
    _require(user, "mae", "tecnico")
    antes = _lib_item_or_404(familia, id).get("titulo")
    """Renomeia ou muda de painel (ex.: vídeo enviado para a CHY que era da B&R)."""
    library = _lib()
    with library.lock:
        item = _lib_item_or_404(familia, id)
        if body.titulo is not None:
            if not body.titulo.strip():
                raise HTTPException(422, "O título não pode ficar vazio.")
            item["titulo"] = body.titulo.strip()[:120]
        if body.familia and body.familia != familia:
            if body.familia not in FAMILIAS:
                raise HTTPException(422, "Painel desconhecido.")
            if item.get("status") == "transcrevendo":
                raise HTTPException(409, "Espere terminar a transcrição para mudar de painel.")
            new_dir = library.dir(body.familia)
            new_dir.mkdir(parents=True, exist_ok=True)
            library.file_of(item).replace(new_dir / item["arquivo"])
            library.dir(familia).joinpath(f"{id}.json").unlink(missing_ok=True)
            item["familia"] = body.familia
        library.save(item)
    _lib_audit(request, user, f"alterou \"{antes}\" na biblioteca (agora \"{item['titulo']}\", "
                              f"{FAMILIAS[item['familia']]})")
    return Library.public(item)


@app.put("/api/biblioteca/{familia}/{id}/transcricao")
async def biblioteca_set_transcript(familia: str, id: str, request: Request,
                                    user: User = Depends(auth.current_user)):
    _require(user, "mae", "tecnico")
    """Legenda pronta (.srt, .vtt ou linhas "1:12 texto"), para quando não houver chave de IA."""
    library = _lib()
    item = _lib_item_or_404(familia, id)
    if item["tipo"] != "video":
        raise HTTPException(422, "Só vídeos têm transcrição.")
    raw = await request.body()
    if len(raw) > 2 * 1024 * 1024:
        raise HTTPException(413, "Legenda grande demais.")
    segs = lib.parse_subtitles(raw.decode("utf-8", errors="replace"))
    if not segs:
        raise HTTPException(422, "Não achei os tempos na legenda. Use .srt, .vtt ou linhas como \"1:12 texto\".")
    item.update(transcricao=segs, idioma="pt", status="pronto", erro="")
    library.save(item)
    return Library.public(item, with_transcript=True)


@app.post("/api/biblioteca/{familia}/{id}/transcrever", status_code=202)
async def biblioteca_retranscribe(familia: str, id: str, user: User = Depends(auth.current_user)):
    _require(user, "mae", "tecnico")
    item = _lib_item_or_404(familia, id)
    if item["tipo"] != "video":
        raise HTTPException(422, "Só vídeos são transcritos.")
    _start_processing(familia, id)
    return {"status": "transcrevendo"}


@app.delete("/api/biblioteca/{familia}/{id}", status_code=204)
def biblioteca_delete(familia: str, id: str, request: Request, user: User = Depends(auth.current_user)):
    _require(user, "mae", "tecnico")
    item = _lib_item_or_404(familia, id)
    _lib().delete(familia, id)
    _lib_audit(request, user, f"apagou \"{item['titulo']}\" da biblioteca ({FAMILIAS[familia]})")
    return Response(status_code=204)


# ---- Auvo: tarefas dos técnicos (só a equipe: conta mãe e técnico) ----------------------------
_AUVO_OFF = "Integração com o Auvo desligada: coloque AUVO_API_KEY e AUVO_API_TOKEN no .env e reinicie."


def _auvo() -> AuvoSync:
    sync = getattr(app.state, "auvo", None)
    if sync is None:
        raise HTTPException(503, _AUVO_OFF)
    return sync


def _auvo_period(start: str | None, end: str | None) -> tuple[str, str]:
    today = datetime.now().date()
    try:
        e = datetime.strptime(end, "%Y-%m-%d").date() if end else today
        s = datetime.strptime(start, "%Y-%m-%d").date() if start else e - timedelta(days=30)
    except ValueError:
        raise HTTPException(422, "datas no formato aaaa-mm-dd")
    if s > e:
        raise HTTPException(422, "a data inicial é depois da final")
    return s.isoformat(), e.isoformat()


@app.get("/api/auvo/status")
def auvo_status(user: User = Depends(auth.current_user)):
    _require(user, "mae", "tecnico")
    sync = getattr(app.state, "auvo", None)
    if sync is None:
        return {"enabled": False, "message": _AUVO_OFF}
    return sync.status()


@app.post("/api/auvo/sync")
async def auvo_sync(days: int | None = Query(None, ge=1, le=365), user: User = Depends(auth.current_user)):
    _require(user, "mae", "tecnico")
    out = await asyncio.to_thread(_auvo().run, days, 180)
    if not out["ok"]:
        raise HTTPException(409 if "andamento" in out["error"] else 502, f"Falha ao sincronizar com o Auvo: {out['error']}")
    return out


@app.get("/api/auvo/tasks")
def auvo_tasks(start: str | None = None, end: str | None = None, responsible: str = "", customer: str = "",
               task_type: str = "", q: str = "", user: User = Depends(auth.current_user)):
    _require(user, "mae", "tecnico")
    store = _auvo().store
    s, e = _auvo_period(start, end)
    rows = store.query(s, e, responsible, customer, task_type, q.strip())
    return {"start": s, "end": e, "tasks": rows, "options": store.options(s, e)}


def _cell(v: str) -> str:
    """Texto que começa com = + - @ viraria fórmula no Excel: protege com apóstrofo."""
    return "'" + v if v[:1] in ("=", "+", "-", "@") else v


@app.get("/api/auvo/export")
def auvo_export(format: str = "xlsx", start: str | None = None, end: str | None = None, responsible: str = "",
                customer: str = "", task_type: str = "", q: str = "", user: User = Depends(auth.current_user)):
    _require(user, "mae", "tecnico")
    if format not in ("csv", "xlsx"):
        raise HTTPException(422, "formato inválido (use csv ou xlsx)")
    store = _auvo().store
    s, e = _auvo_period(start, end)
    rows = store.query(s, e, responsible, customer, task_type, q.strip(), limit=100000)
    fmt = lambda v: v.replace("T", " ")[:16] if v else ""  # noqa: E731  2026-11-24T07:43:34 -> 2026-11-24 07:43
    data = [[r["task_id"], fmt(r["creation_date"]), fmt(r["task_date"])]
            + [_cell(r[c]) for c in ("task_type", "responsible", "customer", "orientation", "report", "pendency")]
            for r in rows]
    cols = ["Código"] + [AUVO_COLUMNS[c][0] for c in AUVO_COLUMNS]
    table = reports.Table("auvo", cols, data, title="Tarefas Auvo")
    body = reports.to_csv(table) if format == "csv" else reports.to_xlsx([table])
    name = f"tarefas_auvo_{s}_a_{e}.{format}"
    return Response(body, media_type=_MEDIA[format], headers={"Content-Disposition": f'attachment; filename="{name}"'})


# ---- comparar máquinas (cada um compara só as que enxerga) -----------------------------------
@app.get("/api/compare")
def compare_machines(period: str = "7d", client_id: int | None = None, user: User = Depends(auth.current_user)):
    """Peças, refugo, OEE, paradas e ciclo de cada máquina no mesmo período.
    Equipe: todas (ou as de um cliente). Cliente: só as dele."""
    _need(user, 'comparar')
    fleet = _fleet()
    machines = [m for m in fleet.store.list() if _visible(user, m)]
    if client_id is not None and user.role != "cliente":
        machines = [m for m in machines if m.client_id == client_id]
    try:
        return compare_calc.compare(fleet, period, machines=machines,
                                    client_of=lambda m: _client_name(fleet, m.client_id))
    except ValueError as exc:
        raise HTTPException(422, str(exc))


@app.get("/api/compare/production")
def compare_production(period: str = "24h", client_id: int | None = None, user: User = Depends(auth.current_user)):
    """Peças da fábrica ao longo do período, por máquina (gráfico empilhado do Comparar)."""
    _need(user, 'comparar')
    fleet = _fleet()
    machines = [m for m in fleet.store.list() if _visible(user, m)]
    if client_id is not None and user.role != "cliente":
        machines = [m for m in machines if m.client_id == client_id]
    try:
        return compare_calc.production_timeline(fleet, period, machines)
    except ValueError as exc:
        raise HTTPException(422, str(exc))


@app.get("/api/compare/stops")
def compare_stops(period: str = "24h", client_id: int | None = None, user: User = Depends(auth.current_user)):
    """Tempo parado da fábrica por motivo, somando as máquinas (gráfico do Comparar)."""
    _need(user, 'comparar')
    fleet = _fleet()
    machines = [m for m in fleet.store.list() if _visible(user, m)]
    if client_id is not None and user.role != "cliente":
        machines = [m for m in machines if m.client_id == client_id]
    try:
        return compare_calc.stops_by_reason(fleet, period, machines)
    except ValueError as exc:
        raise HTTPException(422, str(exc))


# ---- painel da fábrica (TV): todas as máquinas que a pessoa vê ---------------------------------
def _weighted(rows: list[dict], key: str, weight) -> float | None:
    pairs = [(r[key], weight(r)) for r in rows if r.get(key) is not None and weight(r) > 0]
    total = sum(w for _, w in pairs)
    return sum(v * w for v, w in pairs) / total if total else None


@app.get("/api/factory")
def factory(user: User = Depends(auth.current_user)):
    """Hoje em cada máquina (peças, refugo, OEE, ordem, estado agora), os totais da fábrica e os
    alarmes das últimas 24 h. Cliente: só as máquinas dele."""
    _need(user, 'fabrica')
    fleet = _fleet()
    machines = [m for m in fleet.store.list() if _visible(user, m)]
    data = compare_calc.compare(fleet, "hoje", machines=machines, client_of=lambda m: _client_name(fleet, m.client_id))
    by_id = {m.id: m for m in machines}
    orders = {}
    for o in fleet.store.list_orders():
        if o.machine_id in by_id and o.status in ("andamento", "pausada") and (
                o.machine_id not in orders or o.status == "andamento"):
            orders[o.machine_id] = o
    rows = []
    for r in data["machines"]:
        st = fleet.status_of(r["id"])
        o = orders.get(r["id"])
        m = by_id[r["id"]]
        rows.append({**r, "state": st["state"], "online": st["online"], "image_v": _image_version(m.id),
                     "order": None if o is None else {"code": o.code, "product": o.product, "planned": o.planned,
                                                      "produced": int(o.produced), "status": o.status,
                                                      "progress": o.public()["progress"]}})
    seen = {r["id"] for r in rows}
    for m in machines:  # sem histórico ainda: aparece com o estado, sem números
        if m.id not in seen:
            st = fleet.status_of(m.id)
            rows.append({"id": m.id, "name": m.name, "client": _client_name(fleet, m.client_id), "pieces": 0,
                         "bad": 0, "oee": None, "coverage": 0, "state": st["state"], "online": st["online"],
                         "image_v": _image_version(m.id), "order": None, "mold": None, "avg_cycle": None})
    since = time.time() - 24 * 3600
    alarms = []
    for m in machines:
        rt = fleet.runtime(m.id)
        c = rt.collector if rt is not None else None
        if c is None:
            continue
        for e in c.storage.alarm_events(since, limit=50):
            alarms.append({"machine_id": m.id, "machine_name": m.name, "label": alarm_label(e["tag"]),
                           "started": e["started"], "ended": e["ended"], **_alarm_seen(c, e)})
    alarms.sort(key=lambda a: (a["ended"] is not None, -a["started"]))
    pieces = sum(r["pieces"] for r in rows)
    bad = sum(r["bad"] for r in rows)
    with_data = [r for r in data["machines"] if r["coverage"] > 0]
    availability = _weighted(with_data, "availability", lambda r: r["run_seconds"] + r["unplanned_stop_seconds"])
    performance = _weighted(with_data, "performance", lambda r: r["run_seconds"])
    quality = (pieces - bad) / pieces if pieces else None
    oee_total = (availability * performance * quality
                 if None not in (availability, performance, quality) else None)
    totals = {"pieces": pieces, "bad": bad, "cycles": sum(r.get("cycles", 0) for r in with_data),
              "run_seconds": sum(r["run_seconds"] for r in with_data),
              "unplanned_stop_seconds": sum(r["unplanned_stop_seconds"] for r in with_data),
              "availability": availability, "performance": performance, "quality": quality, "oee": oee_total}
    return {"label": data["label"], "machines": sorted(rows, key=lambda r: r["name"]), "totals": totals,
            "alarms": alarms[:12]}


# ---- periféricos (ex.: alimentador Shini): só leitura ---------------------------------------
# Estado ao vivo e eventos: quem vê a máquina (cliente sem IP, porta, endereço, erro técnico e notas).
# Cadastro (tem IP e porta): equipe vê; só a conta mãe muda (igual ao cadastro da máquina).
_PERI_HIDDEN = ("host", "port", "url", "last_error", "notes")


class PeripheralIn(BaseModel):
    name: str = Field(max_length=80)
    kind: str = SHINI
    host: str = Field(max_length=120)
    port: int | None = None  # None = porta padrão do tipo (Shini: 4841)
    enabled: bool = True
    notes: str = Field("", max_length=500)


class PeripheralUpdate(BaseModel):
    name: str | None = Field(None, max_length=80)
    kind: str | None = None
    host: str | None = Field(None, max_length=120)
    port: int | None = None
    enabled: bool | None = None
    notes: str | None = Field(None, max_length=500)


def _peripheral_or_404(user: User, pid: int) -> tuple[Peripheral, Machine]:
    p = _fleet().store.get_peripheral(pid)
    m = _fleet().store.get(p.machine_id) if p else None
    if p is None or m is None or not _visible(user, m):
        raise HTTPException(404, "Periférico não encontrado.")
    return p, m


def _peri_audit(request: Request, user: User, m: Machine, detail: str) -> None:
    _fleet().accounts.log("cadastro", user, machine_id=m.id, client_id=m.client_id, ip=auth._ip(request),
                          detail=detail)


@app.get("/api/peripheral-kinds")
def peripheral_kinds(user: User = Depends(auth.current_user)):
    return {"kinds": [{"kind": k, "label": label, "default_port": PERI_DEFAULT_PORT.get(k, 4840)}
                      for k, label in PERI_KINDS.items()]}


@app.get("/api/machines/{id}/peripherals")
def list_peripherals(id: int, user: User = Depends(auth.current_user)):
    _machine_or_404(user, id)
    _require(user, "mae", "tecnico")
    return {"peripherals": [p.public() for p in _fleet().store.list_peripherals(id)]}


@app.post("/api/machines/{id}/peripherals", status_code=201)
async def add_peripheral(id: int, body: PeripheralIn, request: Request, user: User = Depends(auth.current_user)):
    m = _machine_or_404(user, id)
    _require(user, "mae")
    data = body.model_dump()
    if data["port"] is None:
        data["port"] = PERI_DEFAULT_PORT.get(data["kind"], 4840)
    try:
        p = _fleet().store.add_peripheral(Peripheral(None, id, **data))
    except KeyError:
        raise HTTPException(404, NAO_ENCONTRADA)
    except ValueError as exc:
        raise HTTPException(422, _msg(exc))
    await _fleet().reload_peripherals(id)
    _peri_audit(request, user, m, f"adicionou o periférico {p.name} na máquina {m.name}")
    return p.public()


@app.put("/api/peripherals/{pid}")
async def update_peripheral(pid: int, body: PeripheralUpdate, request: Request, user: User = Depends(auth.current_user)):
    before, m = _peripheral_or_404(user, pid)
    _require(user, "mae")
    changes = body.model_dump(exclude_unset=True)
    try:
        p = _fleet().store.update_peripheral(pid, changes)
    except ValueError as exc:
        raise HTTPException(422, _msg(exc))
    await _fleet().reload_peripherals(before.machine_id)
    _peri_audit(request, user, m, f"alterou o periférico {p.name} da máquina {m.name}: {', '.join(sorted(changes)) or 'nada'}")
    return p.public()


@app.delete("/api/peripherals/{pid}", status_code=204)
async def delete_peripheral(pid: int, request: Request, user: User = Depends(auth.current_user)):
    p, m = _peripheral_or_404(user, pid)
    _require(user, "mae")
    _fleet().store.delete_peripheral(pid)
    await _fleet().reload_peripherals(p.machine_id)
    _peri_audit(request, user, m, f"removeu o periférico {p.name} da máquina {m.name}")
    return Response(status_code=204)


@app.get("/api/machines/{id}/peripherals/live")
def peripherals_live(id: int, as_: str = Query("", alias="as"), user: User = Depends(auth.current_user)):
    """Periféricos da máquina com o último estado lido (só leitura)."""
    _need(user, 'perifericos')
    _machine_or_404(user, id)
    rows = _fleet().peripherals_live(id)
    if _hide(user, as_):
        rows = [{k: v for k, v in r.items() if k not in _PERI_HIDDEN} for r in rows]
    return {"peripherals": rows}


@app.get("/api/machines/{id}/peripherals/events")
def peripheral_events(id: int, hours: float = Query(24, ge=1, le=24 * 31), user: User = Depends(auth.current_user)):
    _need(user, 'perifericos')
    c = _c(user, id)
    return {"events": c.storage.peripheral_events(time.time() - hours * 3600)}


# ---- moldes: um catálogo por cliente ------------------------------------------------
class MoldIn(BaseModel):
    code: str = Field(max_length=60)
    name: str = Field("", max_length=120)
    cavities: int = 1
    active_cavities: int | None = None
    notes: str = Field("", max_length=500)
    std_cycle: float | None = None
    client_id: int | None = None  # equipe escolhe (None = sem cliente); cliente: sempre o dele


class MoldUpdate(BaseModel):
    code: str | None = Field(None, max_length=60)
    name: str | None = Field(None, max_length=120)
    cavities: int | None = None
    active_cavities: int | None = None
    notes: str | None = Field(None, max_length=500)
    std_cycle: float | None = None
    client_id: int | None = None


class MountIn(BaseModel):
    mold_id: int | None = None  # None = retirar o molde


MOLDE_NAO_ENCONTRADO = "Molde não encontrado."


def _mold_visible(user: User, mold: Mold) -> bool:
    return user.role != "cliente" or (user.client_id is not None and mold.client_id == user.client_id)


def _mold_or_404(user: User, id: int) -> Mold:
    mold = _fleet().store.get_mold(id)
    if mold is None or not _mold_visible(user, mold):
        raise HTTPException(404, MOLDE_NAO_ENCONTRADO)
    return mold


def _mold_view(mold: Mold, mounted: dict) -> dict:
    return {**mold.public(), "client_name": _client_name(_fleet(), mold.client_id),
            "mounted_on": mounted.get(mold.id)}


def _mounted_map(user: User) -> dict:
    """molde -> máquina onde está montado (só máquinas que o usuário vê)."""
    store, out = _fleet().store, {}
    for m in store.list():
        if not _visible(user, m):
            continue
        cur = store.mounted_mold(m.id)
        if cur and cur["mold_id"] is not None:
            out[cur["mold_id"]] = {"machine_id": m.id, "machine_name": m.name}
    return out


def _mold_audit(request: Request, user: User, mold: Mold, detail: str) -> None:
    _fleet().accounts.log("cadastro", user, client_id=mold.client_id, ip=auth._ip(request), detail=detail)


@app.get("/api/molds")
def list_molds(client_id: int | None = None, user: User = Depends(auth.current_user)):
    """Equipe: todos ou um cliente (`client_id=0` = sem cliente). Cliente: só os dele."""
    _need(user, 'moldes', 'ordens')
    store = _fleet().store
    if user.role == "cliente":
        molds = store.list_molds(client_id=user.client_id) if user.client_id is not None else []
    else:
        molds = store.list_molds(client_id=client_id or None)
        if client_id == 0:
            molds = [m for m in molds if m.client_id is None]
    mounted = _mounted_map(user)
    return {"molds": [_mold_view(m, mounted) for m in molds]}


@app.post("/api/molds", status_code=201)
def add_mold(body: MoldIn, request: Request, user: User = Depends(auth.current_user)):
    _need(user, 'moldes')
    data = body.model_dump()
    if user.role == "cliente":
        data["client_id"] = user.client_id
    else:
        _check_client(data["client_id"])
    try:
        mold = _fleet().store.add_mold(Mold(None, **data))
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    _mold_audit(request, user, mold, f"criou o molde {mold.code} ({mold.cavities} cavidades)")
    return _mold_view(mold, {})


@app.put("/api/molds/{id}")
def update_mold(id: int, body: MoldUpdate, request: Request, user: User = Depends(auth.current_user)):
    _need(user, 'moldes')
    cur = _mold_or_404(user, id)
    changes = body.model_dump(exclude_unset=True)
    for k in ("code", "cavities"):
        if k in changes and changes[k] is None:
            raise HTTPException(422, f"{k} não pode ficar vazio")
    store = _fleet().store
    if "client_id" in changes and changes["client_id"] != cur.client_id:
        if user.role == "cliente":
            raise HTTPException(403, "Só a equipe muda o cliente do molde.")
        _check_client(changes["client_id"])
        if store._machines_with_mold(id):
            raise HTTPException(409, "Retire o molde da máquina antes de mudar o cliente dele.")
    elif "client_id" in changes:
        changes.pop("client_id")
    try:
        mold = store.update_mold(id, changes)
    except KeyError:
        raise HTTPException(404, MOLDE_NAO_ENCONTRADO)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    campos = ", ".join(sorted(changes)) or "nada"
    _mold_audit(request, user, mold, f"alterou o molde {mold.code} ({campos})")
    return _mold_view(mold, _mounted_map(user))


@app.delete("/api/molds/{id}", status_code=204)
def delete_mold(id: int, request: Request, user: User = Depends(auth.current_user)):
    _need(user, 'moldes')
    mold = _mold_or_404(user, id)
    try:
        _fleet().store.delete_mold(id)
    except ValueError as exc:
        raise HTTPException(409, str(exc))
    _mold_audit(request, user, mold, f"apagou o molde {mold.code}")
    return Response(status_code=204)


@app.get("/api/machines/{id}/mold")
def machine_mold(id: int, user: User = Depends(auth.current_user)):
    _machine_or_404(user, id)
    store = _fleet().store
    return {"current": store.mounted_mold(id), "history": store.mold_history(id)}


@app.put("/api/machines/{id}/mold")
def mount_mold(id: int, body: MountIn, request: Request, user: User = Depends(auth.current_user)):
    """Troca o molde montado (equipe e o cliente da máquina). Fica no histórico e nos registros."""
    _need(user, 'moldes')
    m = _machine_or_404(user, id)
    store = _fleet().store
    if body.mold_id is not None:
        mold = store.get_mold(body.mold_id)
        if mold is None or not _mold_visible(user, mold):
            raise HTTPException(422, MOLDE_NAO_ENCONTRADO)
    before = store.mounted_mold(id)
    try:
        current = store.mount_mold(id, body.mold_id)
    except ValueError as exc:
        raise HTTPException(422, str(exc)[:1].upper() + str(exc)[1:] + ".")
    if (before or {}).get("mold_id") != (current or {}).get("mold_id"):
        detail = (f"montou o molde {current['mold_code']} na máquina {m.name}" if current
                  else f"retirou o molde {before['mold_code']} da máquina {m.name}")
        _fleet().accounts.log("molde_trocado", user, machine_id=m.id, client_id=m.client_id,
                              ip=auth._ip(request), detail=detail)
    return {"current": current, "history": store.mold_history(id)}


@app.get("/api/machines")
def list_machines(client_id: int | None = None, user: User = Depends(auth.current_user)):
    """`client_id=0` = máquinas em preparação (sem cliente)."""
    out = []
    for m in _fleet().store.list():  # cliente: só as do próprio cliente, mesmo pedindo outro
        if not _visible(user, m):
            continue
        if client_id is not None and (m.client_id or 0) != client_id:
            continue
        out.append({**_machine_view(user, m), "image_v": _image_version(m.id),
                    "mold": _fleet().store.mounted_mold(m.id)})
    return {"machines": out}


@app.post("/api/machines", status_code=201)
async def add_machine(body: MachineIn, request: Request, user: User = Depends(auth.current_user)):
    _require(user, "mae")
    _check_client(body.client_id)
    fleet = _fleet()
    try:
        m = fleet.store.add(Machine(None, **body.model_dump()))
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    _audit(request, user, m, f"criou a máquina {m.name} ({m.kind}, {_client_label(m)})")
    await fleet.add(m.id)
    return m.public()


@app.put("/api/machines/{id}")
async def update_machine(id: int, body: MachineUpdate, request: Request,
                         user: User = Depends(auth.current_user)):
    fleet = _fleet()
    before = _machine_or_404(user, id)
    _require(user, "mae")
    changes = body.model_dump(exclude_unset=True)
    mold_to_move = None
    if "client_id" in changes:
        _check_client(changes["client_id"])
        mold_to_move = _mold_follows_machine(before, changes["client_id"])
    try:
        if mold_to_move is not None:  # molde sem cliente montado: vai junto com a máquina
            fleet.store.update_mold(mold_to_move, {"client_id": changes["client_id"]})
        m = fleet.store.update(id, changes)
    except KeyError:
        raise HTTPException(404, NAO_ENCONTRADA)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    fields = sorted(f for f in _changed_fields(before, m))
    if fields:
        _audit(request, user, m, f"alterou a máquina {m.name} ({_client_label(m)}): {', '.join(fields)}")
    changed = any(getattr(before, f) != getattr(m, f) for f in CONNECTION_FIELDS)
    await fleet.reload(id, connection_changed=changed)
    return m.public()


@app.delete("/api/machines/{id}", status_code=204)
async def delete_machine(id: int, request: Request, user: User = Depends(auth.current_user)):
    fleet = _fleet()
    m = _machine_or_404(user, id)
    _require(user, "mae")
    fleet.store.delete(id)
    _remove_image(id)
    _audit(request, user, m, f"apagou a máquina {m.name} ({_client_label(m)})")
    await fleet.remove(id)
    return Response(status_code=204)


def _mold_follows_machine(m: Machine, new_client: int | None) -> int | None:
    """Ao mudar o cliente da máquina, o molde montado precisa ser do mesmo cliente.
    Molde sem cliente vai junto (devolve o id dele); molde de outro cliente bloqueia."""
    if new_client == m.client_id:
        return None
    cur = _fleet().store.mounted_mold(m.id)
    if not cur or cur["mold_id"] is None:
        return None
    mold = _fleet().store.get_mold(cur["mold_id"])
    if mold is None or mold.client_id == new_client:
        return None
    if mold.client_id is None:
        return mold.id
    raise HTTPException(409, f"Retire o molde {mold.code} da máquina antes de mudar o cliente dela: o molde é de outro cliente.")


def _check_client(client_id: int | None) -> None:
    if client_id is None:
        return
    c = _fleet().accounts.get_client(client_id)
    if c is None or not c.active:
        raise HTTPException(422, CLIENTE_NAO_ENCONTRADO)


def _hide(user: User, as_: str = "") -> bool:
    """Esconder dados de conexão: cliente sempre; equipe com `as=cliente`."""
    return authz.hides_connection(user, as_ == "cliente")


def _client_label(m: Machine) -> str:
    if m.client_id is None:
        return "em preparação"
    return f"cliente {_client_name(_fleet(), m.client_id) or m.client_id}"


def _changed_fields(before: Machine, after: Machine):
    """Nomes dos campos que mudaram (senhas aparecem só pelo nome, nunca pelo valor)."""
    for f in ("name", "kind", "host", "client_id", "opcua_port", "namespace", "ams_net_id",
              "ads_port", "vnc_enabled", "vnc_port", "vnc_view_password", "vnc_control_password",
              "notes"):
        if getattr(before, f) != getattr(after, f):
            yield f


@app.post("/api/machines/{id}/test")
async def test_machine(id: int, user: User = Depends(auth.current_user)):
    m = _machine_or_404(user, id)
    _require(user, *authz.STAFF)
    latency = await _fleet().check(m)
    return {"online": latency is not None, "latency_ms": latency}


def _client_brand(client_id: int | None) -> dict | None:
    """Logo e cores do cliente da máquina (o "ver como o cliente" mostra o ambiente dele)."""
    acc = getattr(app.state, "accounts", None)
    c = acc.get_client(client_id) if acc is not None and client_id is not None else None
    return {"client_id": c.id, **branding.brand_out(branding.folder(app), c)} if c else None


@app.get("/api/machines/{id}/info")
def info(id: int, as_: str = Query("", alias="as"), user: User = Depends(auth.current_user)):
    rt = _rt(user, id)
    m = rt.machine
    as_client = user.role == "cliente" or as_ == "cliente"
    demo = m.kind == "demo"
    vnc = m.effective_vnc_enabled and not demo
    out = {
        "machine_id": m.id,
        "kind": m.kind,
        "client_id": m.client_id,
        "client": _client_name(_fleet(), m.client_id),
        "machine_name": m.name,
        "simulate": demo,
        "poll_seconds": _fleet().settings.poll_seconds,
        "kpi_meta": KPI_META,
        "profile": m.profile,
        "painel": familia_da_maquina(m),  # manuais e vídeos deste painel
        # módulos do cliente desta máquina: o "ver como o cliente" esconde o que ele não tem
        "client_modules": list(authz.client_modules(getattr(app.state, "accounts", None), m.client_id)),
        "client_brand": _client_brand(m.client_id),
        "vnc": vnc,
        "vnc_control": (not as_client) and bool(m.vnc_control_password) and vnc,
        "zones": [{"label": z[0], "actual": z[1], "setpoint": z[2], "min": z[3], "max": z[4]}
                  for z in _zones(m, rt.collector)],
        "machine": _machine_view(user, m, as_client=as_client),
        "support": _support(m),
    }
    if not as_client:
        out["opcua_url"] = f"ads://{m.host}" if m.kind == "ads" else m.opcua_url
    return out


def _zones(m: Machine, c: Collector):
    """CHY: bico + 5 zonas fixas. Beckhoff: 8 zonas, sem bico.
    B&R (Euromap 63): so as zonas ligadas no painel, sem bico."""
    if m.profile == "ads":
        return ADS_ZONES
    if m.profile == "chy_painel":  # ate 8 zonas, sem bico separado: so as programadas
        active = [z for z in ADS_ZONES if (to_number(c.values.get(z[2])) or 0) > 0]
        return active or ADS_ZONES[:5]
    if m.profile != "em63":
        return BARREL_ZONES
    zones = [z for z in BARREL_ZONES if z[0] != "Bico"]
    active = [z for z in zones if c.values.get(z[2]) is not None]
    return active or zones


@app.get("/api/machines/{id}/live")
def live(id: int, as_: str = Query("", alias="as"), user: User = Depends(auth.current_user)):
    return authz.live_payload(_c(user, id).live(), _hide(user, as_))


@app.get("/api/machines/{id}/history")
def history(id: int, tags: str = Query(..., description="tags separadas por vírgula"),
            minutes: float = Query(60, ge=1, le=60 * 24 * 31), user: User = Depends(auth.current_user)):
    c = _c(user, id)
    wanted = [t for t in (s.strip() for s in tags.split(",")) if t][:40]
    since = time.time() - minutes * 60
    return {"since": since, "series": c.storage.history(wanted, since)}


def _pieces_per_bucket(storage, since: float, bucket: float) -> list[list[float]]:
    """Peças por intervalo: usa PieceCount (ciclos x cavidades); onde ainda não há PieceCount
    (histórico de antes do cadastro de moldes), cai no contador da máquina."""
    cycles = storage.increments("ProductionCount", since, bucket)
    pieces = {b: v for b, v in storage.increments(PIECE_TAG, since, bucket, raw=True)}
    if not pieces:
        return cycles
    merged = {b: v for b, v in cycles}
    merged.update(pieces)
    return [[b, merged[b]] for b in sorted(merged)]


@app.get("/api/machines/{id}/production")
def production(id: int, hours: float = Query(8, ge=1, le=24 * 31), user: User = Depends(auth.current_user)):
    c = _c(user, id)
    since = time.time() - hours * 3600
    bucket = 3600 if hours > 2 else 600
    per_bucket = _pieces_per_bucket(c.storage, since, bucket)
    bad_bucket = c.storage.increments("BadProduction", since, bucket)
    cycles = c.storage.history(["CycleMonitor"], since, max_points=200)["CycleMonitor"]
    cycle_vals = [v for _, v in cycles if v]
    return {
        "since": since,
        "bucket_seconds": bucket,
        "per_bucket": per_bucket,
        "bad_per_bucket": bad_bucket,
        "produced": sum(v for _, v in per_bucket),
        "bad": sum(v for _, v in bad_bucket),
        "avg_cycle": (sum(cycle_vals) / len(cycle_vals)) if cycle_vals else None,
    }


def _alarm_seen(c: Collector, e: dict) -> dict:
    """Alarme sem fim numa máquina sem comunicação: não se sabe se continua ligado. `last_seen` é a
    última leitura (None = a máquina está comunicando, ou o alarme já terminou)."""
    lost = e["ended"] is None and not c.online
    return {"last_seen": (c.last_seen or e["started"]) if lost else None}


@app.get("/api/machines/{id}/alarms")
def alarms(id: int, hours: float = Query(24, ge=1, le=24 * 31), user: User = Depends(auth.current_user)):
    c = _c(user, id)
    events = c.storage.alarm_events(time.time() - hours * 3600)
    for e in events:
        e["label"] = alarm_label(e["tag"])
        e.update(_alarm_seen(c, e))
    return {
        "online": c.online,
        "active": [{"tag": t, "label": alarm_label(t)} for t in sorted(c.current_alarms)],
        "monitored": len(c.alarm_tags),
        "events": events,
    }


@app.get("/api/machines/{id}/values")
def values(id: int, tags: str = Query(..., description="tags separadas por vírgula"),
           as_: str = Query("", alias="as"), user: User = Depends(auth.current_user)):
    """Valores atuais de uma lista de tags (usado pelas telas do painel).

    As tags pedidas entram na leitura rápida por 30 s; assim a tela aberta
    atualiza a cada POLL_SECONDS em vez de esperar a leitura completa.
    """
    rt = _rt(user, id)
    c = rt.collector
    rt.touch()  # quem pergunta pelos valores está olhando: leitura rápida
    wanted = [t for t in (s.strip() for s in tags.split(",")) if t][:300]
    c.watch(wanted)
    vals = c.current(wanted)
    return {
        "status": authz.collector_status(c.status(), _hide(user, as_)),
        "values": {t: (v if to_number(v) is not None or v is None else str(v)) for t, v in vals.items()},
    }


@app.get("/api/machines/{id}/tags")
def tags(id: int, q: str = "", limit: int = Query(2000, ge=1, le=5000), user: User = Depends(auth.current_user)):
    _need(user, 'variaveis')
    c = _c(user, id)
    needle = q.strip().lower()
    rows = []
    for t in c.tags:
        label = alarm_label(t) if t.startswith(ALARM_PREFIX) else param_label(t)
        if needle and needle not in t.lower() and needle not in label.lower():
            continue
        value = c.values.get(t)
        rows.append({
            "tag": t,
            "label": label,
            "value": value if (to_number(value) is not None or value is None) else str(value),
            "unit": KPI_META.get(t, {}).get("unit", ""),
        })
        if len(rows) >= limit:
            break
    return {"total": len(c.tags), "rows": rows}


# ---- WebSockets -------------------------------------------------------------
def _ws_runtime(user: User, id: int) -> MachineRuntime | None:
    rt = _fleet().runtime(id)
    if rt is None or rt.closed or not _visible(user, rt.machine):
        return None
    return rt


@app.websocket("/ws/machines/{id}")
async def ws_machine(socket: WebSocket, id: int, as_: str = Query("", alias="as")):
    """Dados ao vivo de uma máquina. Enquanto aberto, a máquina lê no intervalo rápido."""
    user = await auth.ws_user(socket)
    if user is None:
        return
    token = socket.state.session_token
    auth.track(app, token, socket)
    try:
        await _ws_live(socket, user, id, as_ == "cliente")
    finally:
        auth.untrack(app, token, socket)


def _still_sees(user: User, rt: MachineRuntime) -> bool:
    """Confere com o cadastro atual do usuário (cliente pode ter mudado) e da máquina."""
    fresh = _fleet().accounts.get_user(user.id)
    return (fresh is not None and _fleet().runtime(rt.machine.id) is rt and not rt.closed
            and rt.collector is not None and _visible(fresh, rt.machine))


async def _ws_live(socket: WebSocket, user: User, id: int, as_client: bool = False):
    await socket.accept()
    rt = _ws_runtime(user, id)
    if rt is None:
        await socket.close(code=WS_NAO_ENCONTRADA, reason=NAO_ENCONTRADA)
        return
    hide = authz.hides_connection(user, as_client)

    async def send_loop():
        # cada volta assina o coletor atual; mudança de cadastro (version) confere tudo de novo,
        # e a cada WS_RECHECK_SECONDS confere se o usuário ainda vê a máquina
        while _still_sees(user, rt):
            c, seen = rt.collector, rt.version
            q = c.subscribe()
            try:
                await socket.send_json(authz.live_payload(c.live(), hide))
                while rt.version == seen:
                    try:
                        payload = await asyncio.wait_for(q.get(), WS_RECHECK_SECONDS)
                    except asyncio.TimeoutError:
                        if not _still_sees(user, rt):
                            break
                        continue
                    if "_fleet" in payload:
                        continue
                    await socket.send_json(authz.live_payload(payload, hide))
            finally:
                c.unsubscribe(q)
            if rt.version == seen:  # saiu pelo tempo: perdeu a visão
                break
        await socket.close(code=WS_NAO_ENCONTRADA, reason=NAO_ENCONTRADA)

    async def receive_loop():
        # o navegador não manda nada; ler é o que percebe a aba fechada (sem esperar a próxima leitura)
        while True:
            msg = await socket.receive()
            if msg["type"] == "websocket.disconnect":
                return

    rt.enter()
    tasks = [asyncio.create_task(send_loop()), asyncio.create_task(receive_loop())]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for t in tasks:
            t.cancel()
        for t in tasks:
            try:
                await t
            except (WebSocketDisconnect, asyncio.CancelledError, RuntimeError):
                pass
            except Exception:
                logging.getLogger(__name__).exception("falha no WebSocket de dados")
        rt.leave()


@app.websocket("/ws/machines/{id}/vnc")
async def ws_vnc(socket: WebSocket, id: int, sid: str = Query("", max_length=64),
                 as_: str = Query("", alias="as")):
    """Tela ao vivo pelo hub VNC. O papel vem do login: cliente (ou "ver como o cliente") só
    assiste; conta mãe e técnico podem pedir o controle pela rota /vnc/control."""
    user = await auth.ws_user(socket)
    if user is None:
        return
    token = socket.state.session_token
    auth.track(app, token, socket)
    try:
        await _ws_vnc(socket, user, id, sid, as_ == "cliente")
    finally:
        auth.untrack(app, token, socket)


PERFIS = {"mae": "conta mãe", "tecnico": "técnico", "cliente": "cliente"}


def _screen_label(user: User) -> str:
    return f"{user.name} ({PERFIS.get(user.role, user.role)})"


async def _ws_vnc(socket: WebSocket, user: User, machine_id: int, sid: str, as_client: bool):
    offered = socket.headers.get("sec-websocket-protocol", "")
    await socket.accept(subprotocol="binary" if "binary" in offered else None)
    rt = _ws_runtime(user, machine_id)
    if rt is None:
        await socket.close(code=WS_NAO_ENCONTRADA, reason=NAO_ENCONTRADA)
        return
    if "tela" not in authz.user_modules(getattr(app.state, "accounts", None), user):
        await socket.close(code=1008, reason=_close_reason(MODULO_BLOQUEADO))
        return
    fleet = _fleet()
    try:
        hub = await fleet.open_screen(machine_id)  # sob demanda (Beckhoff: sobe a ponte)
    except ScreenLimit as exc:
        await socket.close(code=WS_TENTE_DEPOIS, reason=_close_reason(str(exc)))
        return
    except ScreenUnavailable as exc:
        # Beckhoff sem as ferramentas no servidor: não adianta esperar, diz o que falta
        text = authz.TELA_INDISPONIVEL if _hide(user) else str(exc)
        await socket.close(code=1008, reason=_close_reason(text))
        return
    if hub is None:
        await socket.close(code=1008, reason="Tela ao vivo desligada para esta máquina")
        return
    role = "control" if authz.sees_connection(user) and not as_client else "view"
    peer = socket.client.host if socket.client else "navegador"
    m = rt.machine
    acc = fleet.accounts
    acc.log("tela_abriu", user, machine_id=m.id, client_id=m.client_id, ip=peer,
            detail="visualização" if role == "view" else "pode pedir o controle")
    rt.enter()
    try:
        await hub.serve(WebSocketTransport(socket), sid or f"ws-{id(socket):x}", peer, role,
                        _screen_label(user), owner=user.id)
    except Exception:
        # a sessão nem chegou a funcionar: sem ninguém mais, a tela não segura a vaga
        logging.getLogger(__name__).exception("falha na tela ao vivo de %s", m.name)
        await fleet.screen_failed(machine_id, hub)
    finally:
        rt.leave()
        acc.log("tela_saiu", user, machine_id=m.id, client_id=m.client_id, ip=peer)


def _close_reason(text: str) -> str:
    """O motivo do fechamento do WebSocket cabe em 123 bytes (UTF-8)."""
    raw = text.encode("utf-8")
    return text if len(raw) <= 123 else raw[:120].decode("utf-8", "ignore") + "..."


class VncControl(BaseModel):
    sid: str = Field(max_length=80)
    action: str  # "take" | "release"
    password: str | None = Field(None, max_length=200)
    code: str | None = Field(None, max_length=10)


def _screen_rt(user: User, machine_id: int) -> MachineRuntime:
    """Runtime de máquina com tela ao vivo (aberta ou não); sem tela = 404."""
    rt = _rt(user, machine_id)
    if not _fleet()._wants_screen(rt.machine):
        raise HTTPException(404, "Tela ao vivo desligada")
    return rt


def _my_session(rt: MachineRuntime, user: User, sid: str):
    """Só a própria sessão de tela conta (o sid é um nome; outra pessoa não usa o de alguém)."""
    hub = rt.hub
    s = hub.sessions.get(sid) if hub is not None and sid else None
    return s if s is not None and s.owner == user.id else None


def _closed_screen_status(rt: MachineRuntime) -> dict:
    """Status de uma tela que ninguém abriu (ou que fechou por falta de uso): o hub sobe no WS."""
    m = rt.machine
    out = {"open": False, "panel": {"state": "idle", "mode": "view", "error": None}, "viewers": 0,
           "role": None, "control_available": m.kind == "ads" or bool(m.vnc_control_password),
           "timeout": _fleet().settings.vnc_control_timeout, "controller": None}
    if m.kind == "ads":  # a última ponte que não pôde subir diz o motivo (ex.: o que falta)
        out["bridge"] = dict(rt.last_bridge or {"state": "stopped", "error": None})
    return out


def _support(m: Machine) -> dict:
    """Autorização de suporte da máquina, como o cliente e o técnico a veem."""
    g = _fleet().accounts.active_grant(m.id) if m.client_id is not None else None
    if g is None:
        return {"active": False, "needed": m.client_id is not None}
    return {"active": True, "needed": True, "expires": g.expires, "by_name": g.by_name,
            "on_behalf": g.on_behalf, "reason": g.reason}


@app.get("/api/machines/{id}/vnc/status")
def vnc_status(id: int, sid: str = Query("", max_length=80), as_: str = Query("", alias="as"),
               user: User = Depends(auth.current_user)):
    _need(user, 'tela')
    rt = _screen_rt(user, id)
    hide = _hide(user, as_)
    if rt.hub is None:
        out = _closed_screen_status(rt)
    else:
        mine = _my_session(rt, user, sid)
        out = {"open": True, **rt.hub.status(mine.sid if mine else None)}
        if rt.bridge is not None:  # Beckhoff: estado da ponte CERHost (o que falta, se conectou)
            out["bridge"] = {"state": rt.bridge.state, "error": rt.bridge.error}
    out = authz.vnc_status(out, hide)
    out["support"] = _support(rt.machine)
    return out


@app.post("/api/machines/{id}/vnc/control")
async def vnc_control(id: int, body: VncControl, request: Request, user: User = Depends(auth.current_user)):
    rt = _screen_rt(user, id)
    m = rt.machine
    acc = _fleet().accounts
    if body.action == "take":
        problem = authz.control_problem(user, m, acc.active_grant(m.id) if m.client_id is not None else None)
        if problem:
            raise HTTPException(403, problem)
        mine = _my_session(rt, user, body.sid)
        if mine is None:
            raise HTTPException(409, "A tela ao vivo não está aberta. Recarregue a Tela ao vivo.")
        _confirm_identity(request, acc, user, m, body.password, body.code)
        ok, msg = await rt.hub.take(mine.sid, quiet=True)
        if not ok:
            raise HTTPException(409, msg)
        acc.log("controle_assumido", user, machine_id=m.id, client_id=m.client_id, ip=auth._ip(request))
        return {"ok": True, "message": msg}
    if body.action == "release":
        mine = _my_session(rt, user, body.sid)
        ok = mine is not None and await rt.hub.release(mine, "liberado pelo operador", quiet=True)
        if ok:
            acc.log("controle_liberado", user, machine_id=m.id, client_id=m.client_id, ip=auth._ip(request))
        return {"ok": ok}
    raise HTTPException(400, "acao invalida")


SENHA_OU_CODIGO = "Senha ou código incorretos."


def _confirm_identity(request: Request, acc, user: User, m: Machine, password: str | None,
                      code: str | None) -> None:
    """Cada tomada de controle pede a própria senha (e o código, se tiver 2º fator), com o mesmo
    limite de tentativas do login."""
    st = auth.state(request.app)
    ip = auth._ip(request)
    wait = st.limiter.reserve(user.username, ip)
    if wait > 0:
        raise HTTPException(429, f"Muitas tentativas. Tente de novo em {max(1, int(wait + 0.999))} s.")
    ok = acc.check_password(user.username, password or "") is not None
    if ok and user.has_totp:
        secret = acc.totp_secret(user.id)
        ok = bool(secret) and st.totp.check(user.id, secret, code or "")
    if not ok:
        acc.log("controle_recusado", user, machine_id=m.id, client_id=m.client_id, ip=ip,
                detail="confirmação de identidade falhou")
        raise HTTPException(403, SENHA_OU_CODIGO)  # 401 = sem sessão; senha errada aqui não desloga
    st.limiter.release(user.username, ip)


class SupportIn(BaseModel):
    minutes: int = Field(30, ge=1, le=480)
    on_behalf: bool = False
    reason: str = Field("", max_length=300)


@app.post("/api/machines/{id}/support")
async def grant_support(id: int, body: SupportIn, request: Request, user: User = Depends(auth.current_user)):
    """O cliente autoriza o suporte remoto na máquina dele (padrão 30 min). A conta mãe só pode
    autorizar em nome do cliente, com motivo (fica destacado no registro e visível ao cliente)."""
    _need(user, 'tela')
    m = _machine_or_404(user, id)
    if m.client_id is None:
        raise HTTPException(409, "Máquina em preparação: não precisa de autorização.")
    if user.role == "cliente":
        on_behalf, reason = False, ""
    elif user.role == "mae" and body.on_behalf:
        on_behalf, reason = True, body.reason.strip()
        if not reason:
            raise HTTPException(422, "Informe o motivo para autorizar em nome do cliente.")
    else:
        raise HTTPException(403, "Só o cliente autoriza o suporte. A conta mãe pode autorizar em "
                                 "nome dele, com motivo.")
    acc = _fleet().accounts
    try:
        g = acc.grant_support(m.id, user, minutes=body.minutes, on_behalf=on_behalf, reason=reason)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    if on_behalf:
        acc.log("suporte_autorizado_em_nome", user, machine_id=m.id, client_id=m.client_id,
                ip=auth._ip(request), detail=f"{body.minutes} min; motivo: {reason}", highlight=True)
    else:
        acc.log("suporte_autorizado", user, machine_id=m.id, client_id=m.client_id,
                ip=auth._ip(request), detail=f"{body.minutes} min")
    return {"support": _support(m), "expires": g.expires}


@app.delete("/api/machines/{id}/support")
async def end_support(id: int, request: Request, user: User = Depends(auth.current_user)):
    _need(user, 'tela')
    m = _machine_or_404(user, id)
    if user.role not in ("cliente", "mae"):
        raise HTTPException(403, "Só o cliente (ou a conta mãe) encerra a autorização.")
    acc = _fleet().accounts
    ended = acc.end_support(m.id, user)
    if ended:
        acc.log("suporte_encerrado", user, machine_id=m.id, client_id=m.client_id, ip=auth._ip(request))
    # quem estava no controle volta para visualização na hora (o vigia da frota é a garantia)
    rt = _fleet().runtime(m.id)
    if rt is not None and rt.hub is not None and rt.hub.controller is not None:
        await rt.hub.release(rt.hub.controller, SUPPORT_ENDED)
    return {"ok": ended, "support": _support(m)}


dist = Path(settings.frontend_dist)
if (dist / "index.html").exists():
    app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str):
        if path == "api" or path.startswith("api/"):  # rota de API inexistente não vira a página
            raise HTTPException(404, "Not Found")
        target = (dist / path).resolve()
        if path and target.is_file() and target.is_relative_to(dist.resolve()):
            return FileResponse(target)
        # no-cache: o navegador sempre confere se há build nova (senão mostra a tela antiga
        # depois de um git pull + build). Os /assets têm hash no nome e continuam em cache.
        return FileResponse(dist / "index.html", headers={"Cache-Control": "no-cache"})
