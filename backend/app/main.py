"""API do Monitor de Injetoras: REST + WebSocket, e serve o frontend compilado."""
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

from fastapi import FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .collector import Collector, to_number
from .config import settings
from .machines import CONNECTION_FIELDS, Machine, MachineStore, seed_from_settings
from .manager import MachineManager
from .vnc_hub import VncHub, WebSocketTransport
from .molds import Mold
from . import compare as compare_calc
from . import oee as oee_calc
from . import reports
from .auvo import AuvoClient
from .auvo_store import COLUMNS as AUVO_COLUMNS, AuvoStore, AuvoSync
from .orders import RUNNING, Order
from .assistant import Assistant, AssistantError, Tool, build_configs
from .knowledge import KnowledgeBase
from . import library as lib
from .library import FAMILIAS, Library, familia_da_maquina
from .tts import TTSError, stream as tts_stream, synthesize
from .peripherals import DEFAULT_PORT as PERI_DEFAULT_PORT, KINDS as PERI_KINDS, SHINI, Peripheral
from .tags import ADS_ZONES, ALARM_PREFIX, BARREL_ZONES, KPI_META, PIECE_TAG, alarm_label, humanize

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")

log = logging.getLogger("monitor")

SEM_MAQUINA = "Nenhuma máquina aberta. Cadastre uma em Máquinas."


def build_manager() -> MachineManager:
    store = MachineStore(settings.config_db_path)
    seed_from_settings(store, settings, settings.machines_dir)
    return MachineManager(store, settings)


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


@asynccontextmanager
async def lifespan(app: FastAPI):
    manager = getattr(app.state, "manager", None) or build_manager()
    app.state.manager = manager
    if not hasattr(app.state, "auvo"):
        app.state.auvo = build_auvo()
    auvo_task = asyncio.create_task(_auvo_loop(app.state.auvo)) if app.state.auvo and settings.auvo_sync_minutes > 0 else None
    await manager.start()
    yield
    if auvo_task:
        auvo_task.cancel()
    await manager.stop()
    manager.store.close()


app = FastAPI(title="Monitor de Injetoras", lifespan=lifespan)


def _mgr(app_: FastAPI) -> MachineManager:
    return app_.state.manager


def _c(app_: FastAPI) -> Collector:
    """Coletor da maquina aberta; 503 se nao houver nenhuma."""
    c = _mgr(app_).collector
    if c is None:
        raise HTTPException(503, SEM_MAQUINA)
    return c


def _machine(app_: FastAPI) -> Machine:
    m = _mgr(app_).machine
    if m is None:
        raise HTTPException(503, SEM_MAQUINA)
    return m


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
    client: str = "Chen Hsong"
    opcua_port: int = 4840
    namespace: int | None = None
    ams_net_id: str = ""
    ads_port: int = 801
    vnc_enabled: bool | None = None
    vnc_port: int = 5900
    vnc_view_password: str = ""
    vnc_control_password: str = ""
    notes: str = ""
    stop_min_seconds: int = 120
    shifts: str = ""


class MachineUpdate(BaseModel):
    """PUT parcial: so o que o cliente enviou muda."""
    name: str | None = None
    kind: str | None = None
    host: str | None = None
    client: str | None = None
    opcua_port: int | None = None
    namespace: int | None = None
    ams_net_id: str | None = None
    ads_port: int | None = None
    vnc_enabled: bool | None = None
    vnc_port: int | None = None
    vnc_view_password: str | None = None
    vnc_control_password: str | None = None
    notes: str | None = None
    stop_min_seconds: int | None = None
    shifts: str | None = None
    clear_vnc_view_password: bool = False
    clear_vnc_control_password: bool = False


def _get_or_404(id: int) -> Machine:
    m = _mgr(app).store.get(id)
    if m is None:
        raise HTTPException(404, "Máquina não encontrada")
    return m


# ---- imagem de cada máquina ---------------------------------------------------
IMAGE_TYPES = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}
IMAGE_MAGIC = {"png": b"\x89PNG\r\n\x1a\n", "jpg": b"\xff\xd8\xff", "webp": b"RIFF"}
MAX_IMAGE_BYTES = 5 * 1024 * 1024


def _images_dir() -> Path:
    return Path(getattr(_mgr(app).settings, "imagens_dir", "") or "data/imagens")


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
def machine_image(id: int):
    f = _image_file(id)
    if f is None:
        raise HTTPException(404, "Máquina sem imagem")
    return FileResponse(f, headers={"Cache-Control": "max-age=86400"})


@app.put("/api/machines/{id}/image")
async def set_machine_image(id: int, request: Request):
    """Corpo = a imagem (PNG, JPG ou WebP, até 5 MB)."""
    _get_or_404(id)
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
    return {"image_v": _image_version(id)}


@app.delete("/api/machines/{id}/image", status_code=204)
def delete_machine_image(id: int):
    _get_or_404(id)
    _remove_image(id)
    return Response(status_code=204)


@app.get("/api/machines")
def list_machines():
    mgr = _mgr(app)
    return {
        "active_id": mgr.store.active_id(),
        "machines": [{**m.public(), "status": mgr.status_of(m.id), "mold": mgr.store.mounted_mold(m.id),
                      "image_v": _image_version(m.id),
                      "peripherals": [p.public() for p in mgr.store.list_peripherals(m.id)]}
                     for m in mgr.store.list()],
    }


@app.post("/api/machines", status_code=201)
def add_machine(body: MachineIn):
    try:
        m = _mgr(app).store.add(Machine(None, **body.model_dump()))
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    return m.public()


@app.put("/api/machines/{id}")
async def update_machine(id: int, body: MachineUpdate):
    mgr = _mgr(app)
    before = _get_or_404(id)
    try:
        m = mgr.store.update(id, body.model_dump(exclude_unset=True))
    except KeyError:
        raise HTTPException(404, "Máquina não encontrada")
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    if mgr.machine is not None and mgr.machine.id == id:
        if any(getattr(before, f) != getattr(m, f) for f in CONNECTION_FIELDS):
            await mgr.activate(id)  # aplica as mudancas de conexao na maquina aberta
        else:
            await mgr.refresh(id)  # so nome, cliente ou notas: sem derrubar quem esta vendo
    return m.public()


@app.delete("/api/machines/{id}", status_code=204)
def delete_machine(id: int):
    mgr = _mgr(app)
    _get_or_404(id)
    if (mgr.machine is not None and mgr.machine.id == id) or mgr.store.active_id() == id:
        raise HTTPException(409, "Não dá para apagar a máquina aberta. Abra outra antes.")
    mgr.store.delete(id)
    _remove_image(id)
    return Response(status_code=204)


# ---- periféricos (ex.: alimentador Shini) -----------------------------------
class PeripheralIn(BaseModel):
    name: str
    kind: str = SHINI
    host: str
    port: int | None = None  # None = porta padrão do tipo (Shini: 4841)
    enabled: bool = True
    notes: str = ""


class PeripheralUpdate(BaseModel):
    name: str | None = None
    kind: str | None = None
    host: str | None = None
    port: int | None = None
    enabled: bool | None = None
    notes: str | None = None


def _peripheral_or_404(id: int) -> Peripheral:
    p = _mgr(app).store.get_peripheral(id)
    if p is None:
        raise HTTPException(404, "Periférico não encontrado")
    return p


@app.get("/api/peripheral-kinds")
def peripheral_kinds():
    return {"kinds": [{"kind": k, "label": label, "default_port": PERI_DEFAULT_PORT.get(k, 4840)}
                      for k, label in PERI_KINDS.items()]}


@app.get("/api/machines/{id}/peripherals")
def list_peripherals(id: int):
    _get_or_404(id)
    return {"peripherals": [p.public() for p in _mgr(app).store.list_peripherals(id)]}


@app.post("/api/machines/{id}/peripherals", status_code=201)
async def add_peripheral(id: int, body: PeripheralIn):
    _get_or_404(id)
    data = body.model_dump()
    if data["port"] is None:
        data["port"] = PERI_DEFAULT_PORT.get(data["kind"], 4840)
    try:
        p = _mgr(app).store.add_peripheral(Peripheral(None, id, **data))
    except KeyError:
        raise HTTPException(404, "Máquina não encontrada")
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    await _mgr(app).reload_peripherals(id)
    return p.public()


@app.put("/api/peripherals/{pid}")
async def update_peripheral(pid: int, body: PeripheralUpdate):
    before = _peripheral_or_404(pid)
    try:
        p = _mgr(app).store.update_peripheral(pid, body.model_dump(exclude_unset=True))
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    await _mgr(app).reload_peripherals(before.machine_id)
    return p.public()


@app.delete("/api/peripherals/{pid}", status_code=204)
async def delete_peripheral(pid: int):
    p = _peripheral_or_404(pid)
    _mgr(app).store.delete_peripheral(pid)
    await _mgr(app).reload_peripherals(p.machine_id)
    return Response(status_code=204)


@app.get("/api/peripherals/live")
def peripherals_live():
    """Periféricos da máquina aberta, com o último estado lido (só leitura)."""
    return {"peripherals": _mgr(app).peripherals_live()}


@app.get("/api/peripherals/events")
def peripheral_events(hours: float = Query(24, ge=1, le=24 * 31)):
    c = _c(app)
    return {"events": c.storage.peripheral_events(time.time() - hours * 3600)}



# ---- Senhora Chen (assistente de produtividade, teste) ------------------------
# As ferramentas só LEEM dados da máquina aberta e devolvem resumos pequenos para a IA.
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


def _tool_estado_atual() -> dict:
    c, m, mgr = _c(app), _machine(app), _mgr(app)
    st, vals = c.status(), c.values
    kpis = {}
    for tag, meta in KPI_META.items():
        v = vals.get(tag)
        if v is not None and meta["group"] != "temperatura":
            kpis[meta["label"]] = f"{_rnd(v, 2)} {meta['unit']}".strip()
    zonas = [{"zona": z[0], "atual_C": _rnd(vals.get(z[1])), "programado_C": _rnd(vals.get(z[2]))}
             for z in _zones() if vals.get(z[1]) is not None]
    mold = mgr.store.mounted_mold(m.id)
    running = [o for o in mgr.store.list_orders(m.id) if o.status == RUNNING]
    return {
        "maquina": m.name, "tipo": m.kind, "comunicando": st["connected"], "estado": st["state"],
        "ultima_leitura": _hm(st["last_ok"]),
        "alarmes_ativos": [alarm_label(t) for t in st["active_alarms"]],
        "indicadores": kpis, "temperaturas_canhao": zonas,
        "molde": ({"codigo": mold.get("code"), "cavidades_ativas": mold.get("active_cavities"),
                   "ciclo_padrao_s": mold.get("std_cycle")} if mold else None),
        "ordem_em_andamento": ({"ordem": running[0].code, "produto": running[0].product,
                                "planejado": running[0].planned, "produzido": int(running[0].produced)}
                               if running else None),
    }


def _tool_producao(horas: float = 8) -> dict:
    h = _hours_arg(horas, 8)
    r = production(hours=h)
    por_hora = [{"inicio": _hm(b), "pecas": int(v)} for b, v in r["per_bucket"]][-48:]
    return {"periodo_h": h, "pecas_produzidas": int(r["produced"]), "pecas_ruins": int(r["bad"]),
            "ciclo_medio_s": _rnd(r["avg_cycle"], 2), "intervalo_min": r["bucket_seconds"] // 60,
            "por_intervalo": por_hora}


def _tool_paradas(horas: float = 24) -> dict:
    h = _hours_arg(horas, 24)
    r = stops(hours=h)
    return {
        "periodo_h": h, "paradas": len(r["stops"]), "tempo_parado_min": _rnd(r["total_seconds"] / 60),
        "sem_motivo": r["unclassified"],
        "por_motivo": [{"motivo": a["label"], "minutos": _rnd(a["seconds"] / 60), "vezes": a["count"]}
                       for a in r["summary"][:8]],
        "ultimas": [{"inicio": _hm(x["started"]), "minutos": _rnd(x["duration"] / 60),
                     "motivo": x["reason_label"] or "sem motivo", "em_andamento": x["open"]}
                    for x in r["stops"][:6]],
    }


def _tool_oee(periodo: str = "atual") -> dict:
    p = periodo if periodo in ("atual", "hoje", "8h", "24h") else "atual"
    r = oee(period=p)
    pct = lambda v: None if v is None else round(v * 100, 1)
    return {"periodo": r["label"], "oee_pct": pct(r["oee"]), "disponibilidade_pct": pct(r["availability"]),
            "desempenho_pct": pct(r["performance"]), "qualidade_pct": pct(r["quality"]),
            "produzindo_min": round(r["run_seconds"] / 60), "parada_nao_planejada_min": round(r["unplanned_stop_seconds"] / 60),
            "parada_planejada_min": round(r["planned_stop_seconds"] / 60), "sem_comunicacao_min": round(r["no_comm_seconds"] / 60),
            "ciclos": r["cycles"], "pecas": r["pieces"], "pecas_ruins": r["bad"], "avisos": r["warnings"]}


def _tool_ordens() -> dict:
    m = _machine(app)
    out = []
    for o in list_orders(machine_id=m.id)["orders"]:
        if o["status"] in ("done", "concluida", "finished"):
            continue
        eta = o.get("eta_seconds")
        out.append({"ordem": o["code"], "produto": o.get("product"), "status": o["status"],
                    "planejado": o["planned"], "produzido": o["produced"], "faltam": o["remaining"],
                    "progresso_pct": o["progress"], "ritmo_pecas_h": o.get("rate_per_hour"),
                    "previsao_termino_h": None if eta is None else round(eta / 3600, 1)})
    return {"ordens_abertas": out[:10]}


def _tool_alarmes(horas: float = 24) -> dict:
    h = _hours_arg(horas, 24)
    r = alarms(hours=h)
    count: dict[str, int] = {}
    for e in r["events"]:
        count[e["label"]] = count.get(e["label"], 0) + 1
    return {"periodo_h": h, "ativos_agora": [a["label"] for a in r["active"]],
            "ocorrencias": len(r["events"]),
            "mais_frequentes": [{"alarme": k, "vezes": v} for k, v in sorted(count.items(), key=lambda x: -x[1])[:8]],
            "ultimos": [{"alarme": e["label"], "inicio": _hm(e.get("started") or e.get("ts")),
                         "fim": _hm(e.get("ended"))} for e in r["events"][:8]]}


def _tool_parametros(horas: float = 24) -> dict:
    h = _hours_arg(horas, 24)
    rows = param_changes(hours=h)["changes"]
    return {"periodo_h": h, "alteracoes": len(rows),
            "ultimas": [{"quando": _hm(x.get("ts")), "parametro": x.get("label"), "antes": _rnd(x.get("old")),
                         "depois": _rnd(x.get("new"))} for x in rows[:15]]}


def _tool_perifericos() -> dict:
    live_ = _mgr(app).peripherals_live()
    ev = _c(app).storage.peripheral_events(time.time() - 24 * 3600)
    return {
        "perifericos": [{"nome": p["name"], "tipo": p["kind_label"], "estado": p["estado"], "situacao": p["state"],
                         "comunicando": p["connected"], "alarmes_ativos": p["active_events"]} for p in live_],
        "eventos_24h": [{"periferico": e["peripheral_name"], "evento": e["label"], "inicio": _hm(e["started"]),
                         "fim": _hm(e["ended"])} for e in ev[:10]],
    }


_KB: dict[str, KnowledgeBase] = {}


def _kb() -> KnowledgeBase:
    folder = getattr(_mgr(app).settings, "conhecimento_dir", "")
    if folder not in _KB:
        _KB[folder] = KnowledgeBase(folder)
    return _KB[folder]


_KIND_DESC = {"em63": "painel B&R por OPC-UA (EUROMAP)", "chy": "controlador CHY da Chen Hsong",
              "ads": "painel Beckhoff (ADS)", "inovance": "controlador Inovance", "demo": "dados simulados"}


def _machine_desc(m) -> str:
    kind = _KIND_DESC.get(getattr(m, "kind", ""), getattr(m, "kind", ""))
    painel = FAMILIAS[familia_da_maquina(m)]
    return (f"{m.name} (painel {painel}; conexão: {kind}; confirme modelo e controlador com o usuário)"
            if kind else m.name)


def _tool_comparar(periodo: str = "7d") -> dict:
    p = str(periodo or "7d").lower().replace(" ", "")
    p = {"dia": "hoje", "24": "24h", "7": "7d", "semana": "7d", "30": "30d", "mes": "30d", "mês": "30d"}.get(p, p)
    if p not in compare_calc.PERIODS:
        p = "7d"
    return compare_calc.ranking_summary(compare_calc.compare(_mgr(app), p))


def _tool_manual(busca: str = "", familia: str = "") -> dict:
    kb = _kb()
    if not kb.documents:
        return {"erro": "a base de manuais não está instalada no servidor (pasta CONHECIMENTO_DIR vazia)"}
    achados = kb.search(str(busca)[:300], str(familia)[:60])
    if not achados:
        return {"resultado": "nada encontrado nos manuais para essa busca", "documentos": kb.documents}
    return {"trechos": achados}


_LIBS: dict[str, Library] = {}
# Trechos de manuais/vídeos que a Senhora Chen consultou nesta pergunta (viram botões na tela).
_LIB_HITS: contextvars.ContextVar[list | None] = contextvars.ContextVar("lib_hits", default=None)


def _lib() -> Library:
    folder = getattr(_mgr(app).settings, "biblioteca_dir", "") or "data/biblioteca"
    if folder not in _LIBS:
        _LIBS[folder] = Library(folder)
    return _LIBS[folder]


def _tool_biblioteca(busca: str = "") -> dict:
    fam = familia_da_maquina(_machine(app))
    fams = [fam, "geral"]
    achados = _lib().search(str(busca)[:300], fams)
    hits = _LIB_HITS.get()
    if hits is not None:
        hits += achados
    achados = [{k: v for k, v in h.items() if k != "minutos_do_trecho"} for h in achados]
    if not achados:
        cat = _lib().catalog(fams)
        return {"resultado": f"nada encontrado nos manuais e vídeos do painel {FAMILIAS[fam]} para essa busca",
                "material_cadastrado": cat or "nenhum manual ou vídeo cadastrado para este painel"}
    return {"painel": FAMILIAS[fam], "trechos": achados}


def _lib_has_text() -> bool:
    try:
        fams = [familia_da_maquina(_machine(app)), "geral"]
    except HTTPException:
        return False
    return any(i.get("transcricao") or i.get("texto_paginas") for i in _lib().items(fams))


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


_H = {"type": "object", "properties": {"horas": {"type": "number", "description": "período em horas (1 a 168)"}}}
_NONE = {"type": "object", "properties": {}}
ASSISTANT_TOOLS = [
    Tool("estado_atual", "Situação agora da injetora aberta: comunicação, estado, alarmes ativos, indicadores do último ciclo, temperaturas, molde e ordem em andamento.", _NONE, _tool_estado_atual),
    Tool("producao", "Peças produzidas, peças ruins e ciclo médio no período, com peças por intervalo (hora).", _H, _tool_producao),
    Tool("paradas", "Paradas no período: tempo parado, quantidade, paradas sem motivo e tempo por motivo.", _H, _tool_paradas),
    Tool("oee", "OEE e suas três partes (disponibilidade, desempenho, qualidade) com os tempos de perda.",
         {"type": "object", "properties": {"periodo": {"type": "string", "enum": ["atual", "hoje", "8h", "24h"],
                                                       "description": "atual = turno atual (ou hoje sem turnos)"}}}, _tool_oee),
    Tool("ordens", "Ordens de produção abertas da máquina: planejado, produzido, faltam, ritmo e previsão de término.", _NONE, _tool_ordens),
    Tool("alarmes", "Alarmes ativos agora e ocorrências no período, com os mais frequentes.", _H, _tool_alarmes),
    Tool("parametros_alterados", "Alterações de parâmetros da máquina no período (antes e depois).", _H, _tool_parametros),
    Tool("comparar_maquinas", "Compara TODAS as máquinas no mesmo período: peças, refugo, OEE (disponibilidade, desempenho, qualidade), horas produzindo e paradas, maior motivo de parada, ciclo médio x padrão e peças por hora, já com ranking. Use para 'qual rendeu mais/menos', 'compare as máquinas', 'ranking'.",
         {"type": "object", "properties": {
             "periodo": {"type": "string", "enum": ["hoje", "24h", "7d", "30d"], "description": "período (padrão 7d)"}}},
         _tool_comparar),
    Tool("manual_chen_hsong", "Busca na base técnica da Chen Hsong: alarmes B&R SmartMold 9 e Inovance ES810, triagem por sintoma e catálogos (DM III, FOCUS SVP/2, JM MK6, MK6 Large, MK6 PRO, MK6.6/BR, JM-PET, SM TP, SPARK AE/EH, SPEED Servo, UPVC). Devolve trechos com documento e página.",
         {"type": "object", "properties": {
             "busca": {"type": "string", "description": "palavras-chave: código e texto do alarme, sintoma, peça ou especificação"},
             "familia": {"type": "string", "description": "família/modelo/controlador, se souber (ex.: JM MK6 PRO, B&R SmartMold 9)"}},
          "required": ["busca"]}, _tool_manual),
    Tool("manuais_e_videos", "Busca nos vídeos de treinamento e manuais cadastrados para o PAINEL desta máquina (CHY, B&R, Beckhoff ou Inovance) e nos gerais: como operar, ajustar, configurar, onde fica cada tela. Devolve trechos com título, minuto do vídeo (ou página do manual).",
         {"type": "object", "properties": {
             "busca": {"type": "string", "description": "o que a pessoa quer saber, em palavras-chave"}},
          "required": ["busca"]}, _tool_biblioteca, has_content=lambda: _lib_has_text()),
    Tool("perifericos", "Periféricos ligados à máquina (ex.: alimentador Shini): estado agora e eventos das últimas 24 h.", _NONE, _tool_perifericos),
]


def _assistant() -> Assistant:
    s = _mgr(app).settings
    cfgs = build_configs(getattr(s, "ia_provider", "groq"), getattr(s, "ia_api_key", ""),
                         getattr(s, "ia_model", ""), getattr(s, "ia_base_url", ""), getattr(s, "ia_keys", None))
    return Assistant(cfgs, ASSISTANT_TOOLS, transport=getattr(app.state, "assistant_transport", None))


class ChatMessage(BaseModel):
    role: str
    content: str


class ChatIn(BaseModel):
    messages: list[ChatMessage]


@app.get("/api/assistant/status")
def assistant_status():
    a = _assistant()
    _, model = a.config.resolved()
    return {"configured": bool(a.ready), "provider": a.config.provider, "model": model,
            "providers": [c.provider for c in a.ready], "voice": bool(a.stt_ready),
            "knowledge": [d for d in _kb().documents if d != "Introdução"],
            "tts": getattr(_mgr(app).settings, "ia_tts", ""),
            "tools": [t.name for t in ASSISTANT_TOOLS]}


@app.post("/api/assistant/chat")
async def assistant_chat(body: ChatIn):
    m = _machine(app)
    hits: list[dict] = []
    token = _LIB_HITS.set(hits)
    try:
        reply = await _assistant().ask([x.model_dump() for x in body.messages[-20:]], _machine_desc(m), _kb().guide())
    except AssistantError as exc:
        raise HTTPException(503, str(exc))
    finally:
        _LIB_HITS.reset(token)
    return {"reply": reply.text, "tools_used": reply.tools_used, "model": reply.model, "provider": reply.provider,
            "fontes": _sources(reply.text, hits)}


class SpeakIn(BaseModel):
    text: str


@app.post("/api/assistant/speak")
async def assistant_speak(body: SpeakIn):
    """Texto -> mp3 com voz natural. 503 = a tela usa a voz do navegador."""
    s = _mgr(app).settings
    keys = getattr(s, "ia_keys", None) or {}
    try:
        audio, provider = await synthesize(body.text, getattr(s, "ia_tts", ""), getattr(s, "ia_tts_voice", ""),
                                           keys.get("openai", ""),
                                           transport=getattr(app.state, "assistant_transport", None))
    except TTSError as exc:
        raise HTTPException(503, f"Voz natural indisponível ({exc}).")
    return Response(audio, media_type="audio/mpeg", headers={"X-Voz": provider, "Cache-Control": "no-store"})


@app.get("/api/assistant/speak")
async def assistant_speak_stream(t: str = Query("", max_length=6000)):
    """Mesma voz, mas em streaming: o navegador começa a tocar no 1º pedaço (GET para o <audio>)."""
    s = _mgr(app).settings
    keys = getattr(s, "ia_keys", None) or {}
    try:
        chunks, provider = await tts_stream(t, getattr(s, "ia_tts", ""), getattr(s, "ia_tts_voice", ""),
                                            keys.get("openai", ""),
                                            transport=getattr(app.state, "assistant_transport", None))
    except TTSError as exc:
        raise HTTPException(503, f"Voz natural indisponível ({exc}).")
    return StreamingResponse(chunks, media_type="audio/mpeg", headers={"X-Voz": provider, "Cache-Control": "no-store"})


@app.post("/api/assistant/transcribe")
async def assistant_transcribe(request: Request):
    """Voz -> texto. Corpo = o áudio gravado no navegador (sem multipart)."""
    audio = await request.body()
    try:
        text = await _assistant().transcribe(audio, request.headers.get("content-type", "audio/webm"))
    except AssistantError as exc:
        raise HTTPException(503, str(exc))
    return {"text": text}


# ---- manuais e vídeos de cada painel --------------------------------------
_LIB_JOBS: dict[tuple[str, str], asyncio.Task] = {}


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
        item["status"] = "pronto"
        library.save(item)
        return
    item.update(status="transcrevendo", erro="")
    library.save(item)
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
        current = library.get(familia, id)
        if current is None:  # apagado enquanto transcrevia
            return
        current.update(transcricao=segs, idioma=lang, duracao=duration, status="pronto", erro="")
        library.save(current)
    except AssistantError as exc:
        current = library.get(familia, id)
        if current is not None:
            current.update(status="sem_transcricao", erro=str(exc), duracao=duration)
            library.save(current)
    except Exception:
        log.exception("falha ao processar %s/%s", familia, id)
        current = library.get(familia, id)
        if current is not None:
            current.update(status="sem_transcricao", erro="Erro inesperado ao transcrever. Veja o log do Monitor.")
            library.save(current)


def _start_processing(familia: str, id: str) -> None:
    key = (familia, id)
    job = _LIB_JOBS.get(key)
    if job and not job.done():
        return
    _LIB_JOBS[key] = asyncio.get_running_loop().create_task(_process_item(familia, id))


@app.get("/api/biblioteca")
async def biblioteca_list(familia: str = Query("", max_length=20)):
    """Sem familia: tudo. Com familia: aquele painel + os gerais."""
    fams = None
    if familia:
        if familia not in FAMILIAS:
            raise HTTPException(404, "Painel desconhecido.")
        fams = [familia] if familia == "geral" else [familia, "geral"]
    mgr = _mgr(app)
    active = mgr.store.get(mgr.store.active_id()) if mgr.store.active_id() is not None else None
    return {"familias": FAMILIAS, "painel_aberto": familia_da_maquina(active) if active else None,
            "transcreve": bool(_assistant().video_stt_ready), "max_mb": getattr(mgr.settings, "biblioteca_max_mb", 1024),
            "itens": [Library.public(i) for i in _resume_pending(_lib().items(fams))]}


def _resume_pending(items: list[dict]) -> list[dict]:
    """Vídeo que ficou na fila (ex.: o Monitor reiniciou no meio da transcrição) volta a ser processado."""
    for i in items:
        job = _LIB_JOBS.get((i["familia"], i["id"]))
        if i.get("status") in ("aguardando", "transcrevendo") and not (job and not job.done()):
            _start_processing(i["familia"], i["id"])
    return items


@app.get("/api/biblioteca/{familia}/{id}")
def biblioteca_item(familia: str, id: str):
    return Library.public(_lib_item_or_404(familia, id), with_transcript=True)


@app.get("/api/biblioteca/{familia}/{id}/arquivo")
def biblioteca_file(familia: str, id: str, download: bool = False):
    """Serve o arquivo (com Range: o vídeo pula direto para o minuto). download=1 baixa com o nome original."""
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
                            titulo: str = Query("", max_length=120)):
    """Corpo = o arquivo, sem multipart (vídeos grandes vão direto para o disco, em pedaços)."""
    if familia not in FAMILIAS:
        raise HTTPException(404, "Painel desconhecido.")
    library = _lib()
    try:
        item = library.new_item(familia, nome, titulo.strip())
    except ValueError:
        raise HTTPException(422, "Tipo de arquivo não aceito. Vídeo: MP4, WebM ou MOV. Documento: PDF, TXT, MD, "
                                 "Word, Excel, PowerPoint, PNG ou JPG.")
    limit = getattr(_mgr(app).settings, "biblioteca_max_mb", 1024) * 1024 * 1024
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
    return Library.public(item)


class LibItemUpdate(BaseModel):
    titulo: str | None = None
    familia: str | None = None


@app.patch("/api/biblioteca/{familia}/{id}")
def biblioteca_update(familia: str, id: str, body: LibItemUpdate):
    """Renomeia ou muda de painel (ex.: vídeo enviado para a CHY que era da B&R)."""
    library = _lib()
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
    return Library.public(item)


@app.put("/api/biblioteca/{familia}/{id}/transcricao")
async def biblioteca_set_transcript(familia: str, id: str, request: Request):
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
async def biblioteca_retranscribe(familia: str, id: str):
    item = _lib_item_or_404(familia, id)
    if item["tipo"] != "video":
        raise HTTPException(422, "Só vídeos são transcritos.")
    _start_processing(familia, id)
    return {"status": "transcrevendo"}


@app.delete("/api/biblioteca/{familia}/{id}", status_code=204)
def biblioteca_delete(familia: str, id: str):
    _lib_item_or_404(familia, id)
    _lib().delete(familia, id)
    return Response(status_code=204)

# ---- moldes ------------------------------------------------------------
class MoldIn(BaseModel):
    code: str
    name: str = ""
    cavities: int = 1
    active_cavities: int | None = None
    notes: str = ""
    std_cycle: float | None = None


class MoldUpdate(BaseModel):
    code: str | None = None
    name: str | None = None
    cavities: int | None = None
    active_cavities: int | None = None
    notes: str | None = None
    std_cycle: float | None = None


class MountIn(BaseModel):
    mold_id: int | None = None  # None = retirar o molde


@app.get("/api/molds")
def list_molds():
    store = _mgr(app).store
    mounted = {}
    for m in store.list():
        cur = store.mounted_mold(m.id)
        if cur and cur["mold_id"] is not None:
            mounted[cur["mold_id"]] = {"machine_id": m.id, "machine_name": m.name}
    return {"molds": [{**x.public(), "mounted_on": mounted.get(x.id)} for x in store.list_molds()]}


@app.post("/api/molds", status_code=201)
def add_mold(body: MoldIn):
    try:
        return _mgr(app).store.add_mold(Mold(None, **body.model_dump())).public()
    except ValueError as exc:
        raise HTTPException(422, str(exc))


@app.put("/api/molds/{id}")
def update_mold(id: int, body: MoldUpdate):
    changes = body.model_dump(exclude_unset=True)
    for k in ("code", "cavities"):
        if k in changes and changes[k] is None:
            raise HTTPException(422, f"{k} não pode ficar vazio")
    try:
        return _mgr(app).store.update_mold(id, changes).public()
    except KeyError:
        raise HTTPException(404, "Molde não encontrado")
    except ValueError as exc:
        raise HTTPException(422, str(exc))


@app.delete("/api/molds/{id}", status_code=204)
def delete_mold(id: int):
    store = _mgr(app).store
    if store.get_mold(id) is None:
        raise HTTPException(404, "Molde não encontrado")
    try:
        store.delete_mold(id)
    except ValueError as exc:
        raise HTTPException(409, str(exc))
    return Response(status_code=204)


@app.get("/api/machines/{id}/mold")
def machine_mold(id: int):
    _get_or_404(id)
    store = _mgr(app).store
    return {"current": store.mounted_mold(id), "history": store.mold_history(id)}


@app.put("/api/machines/{id}/mold")
def mount_mold(id: int, body: MountIn):
    _get_or_404(id)
    store = _mgr(app).store
    try:
        current = store.mount_mold(id, body.mold_id)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    return {"current": current, "history": store.mold_history(id)}


@app.post("/api/machines/{id}/activate")
async def activate_machine(id: int):
    _get_or_404(id)
    try:
        m = await _mgr(app).activate(id)
    except KeyError:
        raise HTTPException(404, "Máquina não encontrada")
    return m.public()


@app.post("/api/machines/{id}/test")
async def test_machine(id: int):
    m = _get_or_404(id)
    latency = await _mgr(app).check(m)
    return {"online": latency is not None, "latency_ms": latency}


@app.get("/api/info")
def info():
    m = _machine(app)
    mgr = _mgr(app)
    demo = m.kind == "demo"
    vnc = m.effective_vnc_enabled and not demo
    return {
        "machine_id": m.id,
        "kind": m.kind,
        "client": m.client,
        "machine_name": m.name,
        "opcua_url": f"ads://{m.host}" if m.kind == "ads" else m.opcua_url,
        "simulate": demo,
        "poll_seconds": mgr.settings.poll_seconds,
        "kpi_meta": KPI_META,
        "profile": m.profile,
        "painel": familia_da_maquina(m),
        "vnc": vnc,
        "vnc_control": bool(m.vnc_control_password) and vnc,
        "zones": [{"label": z[0], "actual": z[1], "setpoint": z[2], "min": z[3], "max": z[4]}
                  for z in _zones()],
    }


def _zones():
    """CHY: bico + 5 zonas fixas. Beckhoff: 8 zonas, sem bico.
    B&R (Euromap 63): so as zonas ligadas no painel, sem bico."""
    m = _machine(app)
    if m.profile == "ads":
        return ADS_ZONES
    if m.profile != "em63":
        return BARREL_ZONES
    zones = [z for z in BARREL_ZONES if z[0] != "Bico"]
    vals = _c(app).values
    active = [z for z in zones if vals.get(z[2]) is not None]
    return active or zones

@app.get("/api/live")
def live():
    return _c(app).live()


@app.get("/api/history")
def history(tags: str = Query(..., description="tags separadas por vírgula"),
            minutes: float = Query(60, ge=1, le=60 * 24 * 31)):
    wanted = [t for t in (s.strip() for s in tags.split(",")) if t][:40]
    since = time.time() - minutes * 60
    return {"since": since, "series": _c(app).storage.history(wanted, since)}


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


@app.get("/api/production")
def production(hours: float = Query(8, ge=1, le=24 * 31)):
    c = _c(app)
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


# ---- paradas -----------------------------------------------------------
class StopUpdate(BaseModel):
    reason: str | None = None  # None = sem motivo
    note: str | None = None  # o que aconteceu (texto livre)


class ReasonIn(BaseModel):
    label: str


class ReasonUpdate(BaseModel):
    label: str | None = None
    active: bool | None = None
    planned: bool | None = None


@app.get("/api/stops")
def stops(hours: float = Query(24, ge=1, le=24 * 31)):
    """Paradas da máquina aberta no período, com o tempo parado somado por motivo."""
    c = _c(app)
    now = time.time()
    since = now - hours * 3600
    labels = _mgr(app).store.reason_labels()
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


@app.put("/api/stops/{id}")
def classify_stop(id: int, body: StopUpdate):
    reason = body.reason or None
    note = None if body.note is None else body.note.strip()[:500]
    known = _mgr(app).store.reason_labels()
    if reason is None and note:
        reason = "outro"  # escreveu o que aconteceu sem escolher motivo: fica como Outro
    if reason is not None and reason not in known:
        raise HTTPException(422, "motivo desconhecido")
    try:
        r = _c(app).storage.classify_stop(id, reason, note)
    except KeyError:
        raise HTTPException(404, "Parada não encontrada")
    r["reason_label"] = known.get(r["reason"] or "") if r["reason"] else None
    return r


@app.get("/api/stop-reasons")
def stop_reasons():
    return {"reasons": _mgr(app).store.list_reasons()}


@app.post("/api/stop-reasons", status_code=201)
def add_stop_reason(body: ReasonIn):
    try:
        return _mgr(app).store.add_reason(body.label)
    except ValueError as exc:
        raise HTTPException(422, str(exc))


@app.put("/api/stop-reasons/{code}")
def update_stop_reason(code: str, body: ReasonUpdate):
    try:
        return _mgr(app).store.update_reason(code, body.label, body.active, body.planned)
    except KeyError:
        raise HTTPException(404, "Motivo não encontrado")
    except ValueError as exc:
        raise HTTPException(422, str(exc))


# ---- ordens de produção ------------------------------------------------
class OrderIn(BaseModel):
    code: str
    product: str = ""
    planned: int
    machine_id: int
    mold_id: int | None = None
    due: float | None = None
    notes: str = ""


class OrderUpdate(BaseModel):
    code: str | None = None
    product: str | None = None
    planned: int | None = None
    machine_id: int | None = None
    mold_id: int | None = None
    due: float | None = None
    notes: str | None = None


class OrderMove(BaseModel):
    direction: int  # -1 sobe, +1 desce


def _order_public(o: Order, names: dict, molds: dict) -> dict:
    d = o.public()
    d["machine_name"] = names.get(o.machine_id)
    m = molds.get(o.mold_id)
    d["mold"] = {"code": m.code, "name": m.name, "active_cavities": m.active_cavities} if m else None
    d["rate_per_hour"] = d["eta_seconds"] = None
    mgr = _mgr(app)
    # ritmo pela produção da última hora (só da máquina que está sendo lida agora)
    if o.status == RUNNING and mgr.collector and mgr.machine and mgr.machine.id == o.machine_id:
        now = time.time()
        per = _pieces_per_bucket(mgr.collector.storage, now - 3600, 3600)
        rate = sum(v for _, v in per)
        if rate > 0:
            d["rate_per_hour"] = round(rate)
            if d["remaining"]:
                d["eta_seconds"] = round(d["remaining"] / rate * 3600)
    return d


def _order_or_404(id: int) -> Order:
    o = _mgr(app).store.get_order(id)
    if o is None:
        raise HTTPException(404, "Ordem não encontrada")
    return o


def _order_reply(o: Order) -> dict:
    store = _mgr(app).store
    return _order_public(o, {m.id: m.name for m in store.list()}, {x.id: x for x in store.list_molds()})


@app.get("/api/orders")
def list_orders(machine_id: int | None = None):
    store = _mgr(app).store
    names = {m.id: m.name for m in store.list()}
    molds = {x.id: x for x in store.list_molds()}
    return {"orders": [_order_public(o, names, molds) for o in store.list_orders(machine_id)]}


@app.post("/api/orders", status_code=201)
def add_order(body: OrderIn):
    try:
        return _order_reply(_mgr(app).store.add_order(Order(None, **body.model_dump())))
    except ValueError as exc:
        raise HTTPException(422, str(exc))


@app.put("/api/orders/{id}")
def update_order(id: int, body: OrderUpdate):
    _order_or_404(id)
    changes = body.model_dump(exclude_unset=True)
    for k in ("code", "planned", "machine_id"):
        if k in changes and changes[k] is None:
            raise HTTPException(422, f"{k} não pode ficar vazio")
    try:
        return _order_reply(_mgr(app).store.update_order(id, changes))
    except ValueError as exc:
        raise HTTPException(422, str(exc))


@app.delete("/api/orders/{id}", status_code=204)
def delete_order(id: int):
    _order_or_404(id)
    try:
        _mgr(app).store.delete_order(id)
    except ValueError as exc:
        raise HTTPException(409, str(exc))
    return Response(status_code=204)


@app.post("/api/orders/{id}/{action}")
def order_action(id: int, action: str, body: OrderMove | None = None):
    _order_or_404(id)
    store = _mgr(app).store
    ops = {"start": store.start_order, "pause": store.pause_order, "resume": store.resume_order,
           "finish": store.finish_order}
    try:
        if action == "move":
            if body is None:
                raise HTTPException(422, "informe a direção")
            o = store.move_order(id, body.direction)
        elif action in ops:
            o = ops[action](id)
        else:
            raise HTTPException(404, "ação desconhecida")
    except ValueError as exc:
        raise HTTPException(409, str(exc))
    return _order_reply(o)


# ---- OEE --------------------------------------------------------------
def _oee_window(period: str, now: float) -> tuple[float, float, str]:
    m = _mgr(app).machine
    midnight = datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    if period == "atual":
        shifts = oee_calc.parse_shifts(m.shifts) if m and m.shifts else []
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
        raise HTTPException(422, "período inválido (use atual, hoje, 8h ou 24h)")
    return now - hours * 3600, now, f"Últimas {hours} h"


@app.get("/api/oee")
def oee(period: str = "atual"):
    """OEE da máquina aberta: disponibilidade x desempenho x qualidade."""
    c, mgr = _c(app), _mgr(app)
    now = time.time()
    start, end, label = _oee_window(period, now)
    r = oee_calc.compute(c.storage, mgr.store, mgr.machine.id, start, end, now)
    r["label"] = label
    return r


@app.get("/api/compare")
def compare_machines(period: str = "7d"):
    """Todas as máquinas no mesmo período: peças, refugo, OEE, paradas e ciclo."""
    try:
        return compare_calc.compare(_mgr(app), period)
    except ValueError as exc:
        raise HTTPException(422, str(exc))


@app.get("/api/oee/daily")
def oee_daily(days: int = Query(7, ge=1, le=31)):
    """OEE por dia (ou por turno, se a máquina tem turnos), mais recente primeiro."""
    c, mgr = _c(app), _mgr(app)
    now = time.time()
    m = mgr.machine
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
            r = oee_calc.compute(c.storage, mgr.store, m.id, ws.timestamp(), we.timestamp(), now)
            if r["monitored_seconds"] < 60:
                continue  # Monitor não leu essa máquina no período
            r["day"] = day.strftime("%d/%m")
            r["label"] = lab
            rows.append(r)
    return {"rows": sorted(rows, key=lambda r: -r["start"]), "shifts": m.shifts}


# ---- exportar relatórios -------------------------------------------------
_MEDIA = {"csv": "text/csv; charset=utf-8",
          "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
          "pdf": "application/pdf"}
_FULL = ["resumo", "oee", "producao", "motivos", "paradas", "ordens", "parametros", "alarmes"]


def _slug(text: str) -> str:
    import re
    import unicodedata
    t = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", t).strip("-") or "maquina"


@app.get("/api/export")
def export(kind: str = "completo", format: str = "xlsx", hours: float = Query(24, ge=1, le=24 * 31)):
    """Baixa um relatório da máquina aberta: um tipo (CSV/Excel/PDF) ou o completo (Excel/PDF)."""
    c, mgr = _c(app), _mgr(app)
    if format not in _MEDIA:
        raise HTTPException(422, "formato inválido (use csv, xlsx ou pdf)")
    kinds = _FULL if kind == "completo" else [kind]
    if any(k not in reports.KINDS for k in kinds):
        raise HTTPException(404, "relatório desconhecido")
    if kind == "completo" and format == "csv":
        raise HTTPException(422, "o relatório completo sai em Excel ou PDF; para CSV escolha um relatório")
    end = time.time()
    start = end - hours * 3600
    m = mgr.machine
    tables = [reports.build(k, c.storage, mgr.store, m, start, end, _pieces_per_bucket) for k in kinds]
    period = f"{reports._dt(start)} a {reports._dt(end)}"
    if format == "csv":
        body = reports.to_csv(tables[0])
    elif format == "xlsx":
        body = reports.to_xlsx(tables)
    else:
        body = reports.to_pdf(m.name, f"{m.client} · {period}", tables)
    name = f"relatorio_{_slug(m.name)}_{kind}_{datetime.fromtimestamp(end):%Y%m%d-%H%M}.{format}"
    return Response(body, media_type=_MEDIA[format], headers={"Content-Disposition": f'attachment; filename="{name}"'})


# ---- histórico de parâmetros -------------------------------------------
class ParamIgnore(BaseModel):
    tag: str
    ignored: bool = True


def _param_label(tag: str) -> str:
    meta = KPI_META.get(tag)
    return meta["label"] if meta else humanize(tag)


@app.get("/api/param-changes")
def param_changes(hours: float = Query(24, ge=1, le=24 * 31)):
    """Alterações de parâmetros da máquina aberta (antes -> depois), mais recentes primeiro."""
    st = _c(app).storage
    rows = st.param_changes(time.time() - hours * 3600)
    for r in rows:
        r["label"] = _param_label(r["tag"])
    return {"changes": rows, "ignored": sorted(({"tag": t, "label": _param_label(t)} for t in st.ignored_params()),
                                              key=lambda x: x["label"])}


@app.put("/api/param-ignore")
def param_ignore(body: ParamIgnore):
    tag = body.tag.strip()
    if not tag:
        raise HTTPException(422, "variável vazia")
    _c(app).storage.set_param_ignored(tag, body.ignored)
    return {"tag": tag, "ignored": body.ignored}


@app.get("/api/alarms")
def alarms(hours: float = Query(24, ge=1, le=24 * 31)):
    c = _c(app)
    events = c.storage.alarm_events(time.time() - hours * 3600)
    for e in events:
        e["label"] = alarm_label(e["tag"])
    return {
        "active": [{"tag": t, "label": alarm_label(t)} for t in sorted(c.active_alarms)],
        "monitored": len(c.alarm_tags),
        "events": events,
    }


@app.get("/api/values")
def values(tags: str = Query(..., description="tags separadas por vírgula")):
    """Valores atuais de uma lista de tags (usado pelas telas do painel).

    As tags pedidas entram na leitura rápida por 30 s; assim a tela aberta
    atualiza a cada POLL_SECONDS em vez de esperar a leitura completa.
    """
    c = _c(app)
    wanted = [t for t in (s.strip() for s in tags.split(",")) if t][:300]
    c.watch(wanted)
    vals = c.current(wanted)
    return {
        "status": c.status(),
        "values": {t: (v if to_number(v) is not None or v is None else str(v)) for t, v in vals.items()},
    }


@app.get("/api/tags")
def tags(q: str = "", limit: int = Query(2000, ge=1, le=5000)):
    c = _c(app)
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


@app.websocket("/ws")
async def ws(socket: WebSocket):
    await socket.accept()
    c = _mgr(app).collector
    if c is None:
        await socket.close(code=1013, reason=SEM_MAQUINA)
        return
    q = c.subscribe()
    try:
        await socket.send_json(c.live())
        while True:
            payload = await q.get()
            await socket.send_json(payload)
            if payload.get("type") == "machine_changed":
                await socket.close()  # o navegador reconecta e assina o coletor novo
                break
    except (WebSocketDisconnect, asyncio.CancelledError, RuntimeError):
        pass
    finally:
        c.unsubscribe(q)


@app.websocket("/ws/vnc")
async def ws_vnc(socket: WebSocket, sid: str = Query("", max_length=64)):
    """Tela ao vivo pelo hub VNC: a senha digitada define se a pessoa so assiste ou pode operar."""
    offered = socket.headers.get("sec-websocket-protocol", "")
    await socket.accept(subprotocol="binary" if "binary" in offered else None)
    mgr = _mgr(app)
    hub: VncHub | None = mgr.hub
    bridge = mgr.bridge
    if hub is not None and bridge is not None and bridge.state == "missing":
        # Beckhoff sem as ferramentas no servidor: não adianta esperar, diz o que falta
        await socket.close(code=1008, reason=_close_reason(bridge.error or "Tela da Beckhoff indisponível"))
        return
    if hub is None:
        m = mgr.machine
        if m is None:
            reason = SEM_MAQUINA
        elif not m.effective_vnc_enabled or m.kind == "demo":
            reason = "Tela ao vivo desligada para esta máquina"
        else:
            reason = "Defina a senha VNC de visualização no cadastro da máquina"
        await socket.close(code=1008, reason=reason)
        return
    peer = socket.client.host if socket.client else "navegador"
    await hub.serve(WebSocketTransport(socket), sid or f"ws-{id(socket):x}", peer)


def _close_reason(text: str) -> str:
    """O motivo do fechamento do WebSocket cabe em 123 bytes (UTF-8)."""
    raw = text.encode("utf-8")
    return text if len(raw) <= 123 else raw[:120].decode("utf-8", "ignore") + "..."


class VncControl(BaseModel):
    sid: str
    action: str  # "take" | "release"


def _hub_or_404() -> VncHub:
    hub = _mgr(app).hub
    if hub is None:
        raise HTTPException(404, "Tela ao vivo desligada")
    return hub


@app.get("/api/vnc/status")
def vnc_status(sid: str = Query("", max_length=64)):
    out = _hub_or_404().status(sid)
    bridge = _mgr(app).bridge
    if bridge is not None:  # Beckhoff: estado da ponte CERHost (o que falta, se conectou)
        out["bridge"] = {"state": bridge.state, "error": bridge.error}
    return out


@app.post("/api/vnc/control")
async def vnc_control(body: VncControl):
    hub = _hub_or_404()
    if body.action == "take":
        ok, msg = await hub.take(body.sid)
        if not ok:
            raise HTTPException(403 if "visualizacao" in msg or "desligada" in msg else 409, msg)
        return {"ok": True, "message": msg}
    if body.action == "release":
        return {"ok": await hub.release(body.sid, "liberado pelo operador")}
    raise HTTPException(400, "acao invalida")


# ---- Auvo: tarefas dos técnicos -----------------------------------------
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
def auvo_status():
    sync = getattr(app.state, "auvo", None)
    if sync is None:
        return {"enabled": False, "message": _AUVO_OFF}
    return sync.status()


@app.post("/api/auvo/sync")
async def auvo_sync(days: int | None = Query(None, ge=1, le=365)):
    out = await asyncio.to_thread(_auvo().run, days, 180)
    if not out["ok"]:
        raise HTTPException(409 if "andamento" in out["error"] else 502, f"Falha ao sincronizar com o Auvo: {out['error']}")
    return out


@app.get("/api/auvo/tasks")
def auvo_tasks(start: str | None = None, end: str | None = None, responsible: str = "", customer: str = "",
               task_type: str = "", q: str = ""):
    store = _auvo().store
    s, e = _auvo_period(start, end)
    rows = store.query(s, e, responsible, customer, task_type, q.strip())
    return {"start": s, "end": e, "tasks": rows, "options": store.options(s, e)}


def _cell(v: str) -> str:
    """Texto que começa com = + - @ viraria fórmula no Excel: protege com apóstrofo."""
    return "'" + v if v[:1] in ("=", "+", "-", "@") else v


@app.get("/api/auvo/export")
def auvo_export(format: str = "xlsx", start: str | None = None, end: str | None = None, responsible: str = "",
                customer: str = "", task_type: str = "", q: str = ""):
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


dist = Path(settings.frontend_dist)
if (dist / "index.html").exists():
    app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str):
        target = (dist / path).resolve()
        if path and target.is_file() and target.is_relative_to(dist.resolve()):
            return FileResponse(target)
        return FileResponse(dist / "index.html")
