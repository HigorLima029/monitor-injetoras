"""API do Monitor de Injetoras: REST + WebSocket, e serve o frontend compilado."""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timedelta
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import admin_api, auth, authz
from . import oee as oee_calc
from . import reports
from .accounts import AccountStore, User, migrate_machine_clients
from .collector import Collector, to_number
from .config import settings
from .machines import CONNECTION_FIELDS, Machine, MachineStore, seed_from_settings
from .molds import Mold
from .orders import RUNNING, Order
from .manager import SUPPORT_ENDED, Fleet, MachineRuntime, ScreenLimit, ScreenUnavailable
from .vnc_hub import WebSocketTransport
from .tags import ADS_ZONES, ALARM_PREFIX, BARREL_ZONES, KPI_META, PIECE_TAG, alarm_label, humanize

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
    await fleet.start()
    sweeper = asyncio.create_task(auth.sweeper(accounts, app.state.auth.sockets))
    try:
        yield
    finally:
        sweeper.cancel()
        await asyncio.gather(sweeper, return_exceptions=True)
        await fleet.stop()
        if injected is None:  # quem injetou (testes) fecha o que é seu
            fleet.store.close()
            accounts.close()


app = FastAPI(title="Monitor de Injetoras", lifespan=lifespan,
              docs_url=None, redoc_url=None, openapi_url=None)  # sem docs públicas
app.add_middleware(auth.AuthMiddleware)
app.include_router(auth.router)
app.include_router(admin_api.router)


def _fleet() -> Fleet:
    return app.state.fleet


def _visible(user: User, m: Machine) -> bool:
    return authz.can_view(user, m)


def _machine_view(user: User, m: Machine, *, as_client: bool = False) -> dict:
    fleet = _fleet()
    return authz.machine_view(user, m, fleet.status_of(m.id), _client_name(fleet, m.client_id),
                              as_client=as_client)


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
    store = _fleet().store
    if machine_id is not None:
        _machine_or_404(user, machine_id)
    machines = {m.id: m for m in store.list() if _visible(user, m)}
    names = {i: m.name for i, m in machines.items()}
    molds = {x.id: x for x in store.list_molds()}
    return {"orders": [_order_public(o, names, molds) for o in store.list_orders(machine_id) if o.machine_id in machines]}


@app.post("/api/orders", status_code=201)
def add_order(body: OrderIn, request: Request, user: User = Depends(auth.current_user)):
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


@app.get("/api/machines/{id}/export")
def export(id: int, request: Request, kind: str = "completo", format: str = "xlsx",
           hours: float = Query(24, ge=1, le=24 * 31), user: User = Depends(auth.current_user)):
    """Baixa um relatório da máquina: um tipo (CSV/Excel/PDF) ou o completo (Excel/PDF).
    Só dados de produção: nunca endereço, senha ou dado de conexão."""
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
        body = reports.to_pdf(m.name, f"{client} · {period}" if client else period, tables)
    titulo = "completo" if kind == "completo" else reports.KINDS[kind]
    _fleet().accounts.log("relatorio", user, machine_id=m.id, client_id=m.client_id, ip=auth._ip(request),
                          detail=f"baixou o relatório {titulo} da máquina {m.name} ({_FORMAT_NAME[format]}, {period})")
    name = f"relatorio_{_slug(m.name)}_{kind}_{datetime.fromtimestamp(end):%Y%m%d-%H%M}.{format}"
    return Response(body, media_type=_MEDIA[format], headers={"Content-Disposition": f'attachment; filename="{name}"'})


# ---- histórico de parâmetros (só leitura da máquina) ----------------------------------------
class ParamIgnore(BaseModel):
    tag: str = Field(max_length=120)
    ignored: bool = True


def _param_label(tag: str) -> str:
    meta = KPI_META.get(tag)
    return meta["label"] if meta else humanize(tag)


@app.get("/api/machines/{id}/param-changes")
def param_changes(id: int, hours: float = Query(24, ge=1, le=24 * 31), user: User = Depends(auth.current_user)):
    """Alterações de parâmetros da máquina (antes -> depois), mais recentes primeiro."""
    st = _c(user, id).storage
    rows = st.param_changes(time.time() - hours * 3600)
    for r in rows:
        r["label"] = _param_label(r["tag"])
    return {"changes": rows, "ignored": sorted(({"tag": t, "label": _param_label(t)} for t in st.ignored_params()),
                                              key=lambda x: x["label"])}


@app.put("/api/machines/{id}/param-ignore")
def param_ignore(id: int, body: ParamIgnore, request: Request, user: User = Depends(auth.current_user)):
    """Esconde (ou volta a mostrar) uma variável no histórico desta máquina: equipe e o cliente dela.
    Não mexe na máquina: só muda o que o Monitor lista."""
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
                              detail=f"{verb} {_param_label(tag)} na máquina {m.name}")
    return {"tag": tag, "ignored": body.ignored}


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


@app.get("/api/machines/{id}/alarms")
def alarms(id: int, hours: float = Query(24, ge=1, le=24 * 31), user: User = Depends(auth.current_user)):
    c = _c(user, id)
    events = c.storage.alarm_events(time.time() - hours * 3600)
    for e in events:
        e["label"] = alarm_label(e["tag"])
    return {
        "active": [{"tag": t, "label": alarm_label(t)} for t in sorted(c.active_alarms)],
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
    c = _c(user, id)
    needle = q.strip().lower()
    rows = []
    for t in c.tags:
        if needle and needle not in t.lower():
            continue
        value = c.values.get(t)
        rows.append({
            "tag": t,
            "label": alarm_label(t) if t.startswith(ALARM_PREFIX) else KPI_META.get(t, {}).get("label") or humanize(t),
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
        return FileResponse(dist / "index.html")
