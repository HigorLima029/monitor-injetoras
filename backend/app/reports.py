"""Relatórios para exportar (CSV, Excel e PDF) a partir do que o Monitor já guarda.

Cada relatório é uma tabela (título, colunas, linhas). O CSV sai no formato do Excel em
português (separador ';', vírgula decimal e BOM UTF-8, para abrir com acento certo).
"""
from __future__ import annotations

import csv
import io
import time
from datetime import datetime, timedelta
from pathlib import Path

from . import oee as oee_calc
from .compare import machine_buckets
from .param_names import param_label
from .tags import alarm_label

KINDS = {
    "resumo": "Resumo",
    "producao": "Produção por hora",
    "paradas": "Paradas",
    "motivos": "Paradas por motivo",
    "oee": "OEE por dia ou turno",
    "ordens": "Ordens de produção",
    "parametros": "Alteração de parâmetros",
    "alarmes": "Alarmes",
}


def _dt(ts: float | None) -> str:
    return datetime.fromtimestamp(ts).strftime("%d/%m/%Y %H:%M") if ts else ""


def _min(seconds: float | None) -> float | None:
    return None if seconds is None else round(seconds / 60, 1)


def _pct(x: float | None) -> float | None:
    return None if x is None else round(x * 100, 1)


def _num(v):
    """Valor guardado como texto vira número quando é número (o Excel soma e ordena certo)."""
    try:
        f = float(v)
        return int(f) if f.is_integer() else f
    except (TypeError, ValueError):
        return v


class Table:
    def __init__(self, kind: str, columns: list[str], rows: list[list], title: str | None = None):
        self.kind, self.title, self.columns, self.rows = kind, title or KINDS[kind], columns, rows


def build(kind: str, storage, store, machine, start: float, end: float, pieces_per_hour,
          client_name: str = "") -> Table:
    now = time.time()
    if kind == "producao":
        rows = [[_dt(b), int(v)] for b, v in pieces_per_hour(storage, start, 3600)]
        return Table(kind, ["Hora", "Peças"], rows)

    if kind in ("paradas", "motivos"):
        labels = store.reason_labels()
        planned = store.planned_reason_codes()
        stops = sorted(storage.stops(start), key=lambda s: s["started"])
        if kind == "paradas":
            rows = [[_dt(s["started"]), _dt(s["ended"]) or "em andamento", _min((s["ended"] or now) - s["started"]),
                     labels.get(s["reason"] or "", s["reason"]) if s["reason"] else "Sem motivo",
                     "sim" if s["reason"] in planned else "não", s["note"], s["detail"]] for s in stops]
            return Table(kind, ["Início", "Fim", "Duração (min)", "Motivo", "Planejada", "O que aconteceu", "Detalhe"], rows)
        agg: dict[str, list] = {}
        for s in stops:
            dur = max(0.0, min(s["ended"] or now, end) - max(s["started"], start))
            lab = labels.get(s["reason"] or "", s["reason"]) if s["reason"] else "Sem motivo"
            a = agg.setdefault(lab, [lab, 0.0, 0, "sim" if s["reason"] in planned else "não"])
            a[1] += dur
            a[2] += 1
        rows = sorted(([l, _min(sec), n, p] for l, sec, n, p in agg.values()), key=lambda r: -(r[1] or 0))
        return Table(kind, ["Motivo", "Tempo parado (min)", "Paradas", "Planejada"], rows)

    if kind == "oee":
        shifts = oee_calc.parse_shifts(machine.shifts) if machine.shifts else []
        rows = []
        day = datetime.fromtimestamp(start).replace(hour=0, minute=0, second=0, microsecond=0)
        last = datetime.fromtimestamp(end)
        while day <= last:
            wins = ([(day + timedelta(minutes=a), day + timedelta(minutes=b if b > a else b + 1440),
                      f"{a // 60:02d}:{a % 60:02d}-{b // 60:02d}:{b % 60:02d}") for a, b in shifts]
                    or [(day, day + timedelta(days=1), "Dia inteiro")])
            for ws, we, lab in wins:
                s, e = max(ws.timestamp(), start), min(we.timestamp(), end)
                if e <= s:
                    continue
                r = oee_calc.compute(storage, store, machine.id, s, e, now)
                if r["monitored_seconds"] < 60:
                    continue
                rows.append([day.strftime("%d/%m/%Y"), lab, _pct(r["oee"]), _pct(r["availability"]),
                             _pct(r["performance"]), _pct(r["quality"]), _min(r["monitored_seconds"]),
                             _min(r["unplanned_stop_seconds"]), _min(r["planned_stop_seconds"]), r["cycles"], r["pieces"], r["bad"]])
            day += timedelta(days=1)
        return Table(kind, ["Dia", "Turno", "OEE (%)", "Disponibilidade (%)", "Desempenho (%)", "Qualidade (%)",
                            "Tempo lido (min)", "Parado não planejado (min)", "Parado planejado (min)", "Ciclos", "Peças", "Refugo"], rows)

    if kind == "ordens":
        status = {"fila": "Na fila", "andamento": "Em andamento", "pausada": "Pausada", "concluida": "Concluída"}
        rows = []
        for o in store.list_orders(machine.id, done_limit=1000):
            if o.status == "concluida" and (o.finished_at or 0) < start:
                continue
            p = o.public()
            rows.append([o.code, o.product, status.get(o.status, o.status), o.planned, p["produced"], p["progress"],
                         _dt(o.started_at), _dt(o.finished_at),
                         _min((o.finished_at - o.started_at)) if o.started_at and o.finished_at else None, _dt(o.due)])
        return Table(kind, ["Ordem", "Produto", "Situação", "Planejado", "Produzido", "Atingido (%)", "Início", "Fim",
                            "Duração (min)", "Entrega"], rows)

    if kind == "parametros":
        rows = [[_dt(c["ts"]), param_label(c["tag"]), _num(c["old"]), _num(c["new"]), c["tag"]]
                for c in sorted(storage.param_changes(start, limit=10000), key=lambda c: c["ts"])]
        return Table(kind, ["Quando", "Parâmetro", "Antes", "Depois", "Nome no painel"], rows)

    if kind == "alarmes":
        evs = sorted(storage.alarm_events(start, limit=10000), key=lambda e: e["started"])
        # alarme sem fim e máquina parada de responder: conta só até a última leitura
        last = storage.last_sample_ts()
        lost = last is not None and now - last > 120
        until, open_ = (last, "sem comunicação") if lost else (now, "ativo")
        rows = [[_dt(e["started"]), _dt(e["ended"]) or open_, _min(max(0.0, (e["ended"] or until) - e["started"])),
                 alarm_label(e["tag"])] for e in evs]
        return Table(kind, ["Início", "Fim", "Duração (min)", "Alarme"], rows)

    if kind == "resumo":
        r = oee_calc.compute(storage, store, machine.id, start, end, now)
        rows = [
            ["Máquina", machine.name], ["Cliente", client_name or "—"], ["Período", f"{_dt(start)} a {_dt(end)}"],
            ["Gerado em", _dt(now)], ["Peças", r["pieces"]], ["Ciclos", r["cycles"]], ["Refugo", r["bad"]],
            ["OEE (%)", _pct(r["oee"])], ["Disponibilidade (%)", _pct(r["availability"])],
            ["Desempenho (%)", _pct(r["performance"])], ["Qualidade (%)", _pct(r["quality"])],
            ["Tempo lido (min)", _min(r["monitored_seconds"])], ["Tempo produzindo (min)", _min(r["run_seconds"])],
            ["Parado não planejado (min)", _min(r["unplanned_stop_seconds"])],
            ["Parado planejado (min)", _min(r["planned_stop_seconds"])],
        ] + [["Aviso", w] for w in r["warnings"]]
        return Table(kind, ["Item", "Valor"], rows)

    raise ValueError(f"relatório desconhecido: {kind}")


# ---- dashboard -----------------------------------------------------------
def dashboard(storage, store, machine, start: float, end: float, pieces_per_bucket,
              with_oee: bool = True, with_stops: bool = True) -> dict:
    """Visão pronta do período: números, peças por hora (ou por dia, acima de 48 h), paradas por
    motivo e OEE. Os mesmos dados dos relatórios em Excel e PDF; blocos fora dos módulos do
    cliente vêm como None."""
    now = time.time()
    hourly = end - start <= 48 * 3600
    size = 3600 if hourly else 86400
    fmt = "%H:%M" if hourly else "%d/%m"
    buckets = machine_buckets(storage, store, machine.id, start, end, size)  # mesma conta do Comparar
    per_bucket = [{"t": b, "label": datetime.fromtimestamp(b).strftime(fmt), "pieces": round(v)}
                  for b, v in buckets]
    bad = sum(v for _, v in storage.increments("BadProduction", start, size))
    stops = storage.stops(start)
    stopped = sum(max(0.0, min(st["ended"] or now, end) - max(st["started"], start)) for st in stops)
    r = oee_calc.compute(storage, store, machine.id, start, end, now)
    by_reason = None
    if with_stops:
        t = build("motivos", storage, store, machine, start, end, pieces_per_bucket)
        by_reason = [{"reason": row[0], "minutes": row[1] or 0, "count": row[2], "planned": row[3] == "sim"}
                     for row in t.rows]
    return {
        "machine": machine.name, "start": start, "end": end, "hours": round((end - start) / 3600),
        "bucket": "hora" if hourly else "dia",
        "kpis": {"pieces": sum(b["pieces"] for b in per_bucket), "bad": int(bad), "stops": len(stops),
                 "stopped_min": _min(stopped) or 0, "run_min": _min(r["run_seconds"]) or 0},
        "per_bucket": per_bucket,
        "stops_by_reason": by_reason,
        "oee": ({"oee": _pct(r["oee"]), "availability": _pct(r["availability"]),
                 "performance": _pct(r["performance"]), "quality": _pct(r["quality"])} if with_oee else None),
        "warnings": r["warnings"] if with_oee else [],
    }


# ---- formatos ------------------------------------------------------------
def _br(v):
    if isinstance(v, float):
        return f"{v:.1f}".replace(".", ",") if not v.is_integer() else str(int(v))
    return "" if v is None else v


def to_csv(t: Table) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";", lineterminator="\r\n")
    w.writerow(t.columns)
    for row in t.rows:
        w.writerow([_br(v) for v in row])
    return ("﻿" + buf.getvalue()).encode("utf-8")


XLSX_MAX_CELL = 32000  # o Excel aceita até 32.767 caracteres por célula


def _xlsx_value(v):
    """Tira caracteres de controle que o Excel não aceita (vêm de textos digitados no celular)."""
    if not isinstance(v, str):
        return v
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
    v = ILLEGAL_CHARACTERS_RE.sub(" ", v)
    return v if len(v) <= XLSX_MAX_CELL else v[:XLSX_MAX_CELL] + "…"


def to_xlsx(tables: list[Table]) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    wb.remove(wb.active)
    head_fill = PatternFill("solid", fgColor="1F3A4D")
    for t in tables:
        ws = wb.create_sheet(t.title[:31])
        ws.append(t.columns)
        for c in ws[1]:
            c.font = Font(bold=True, color="FFFFFF")
            c.fill = head_fill
        for row in t.rows:
            ws.append([_xlsx_value(v) for v in row])
        ws.freeze_panes = "A2"
        for i, col in enumerate(t.columns, start=1):
            width = max([len(str(col))] + [len(str(r[i - 1])) for r in t.rows[:500] if r[i - 1] is not None])
            ws.column_dimensions[get_column_letter(i)].width = min(60, width + 2)
            if width > 60:  # texto longo (ex.: relato do técnico): quebra a linha na célula
                for cell in ws[get_column_letter(i)][1:]:
                    cell.alignment = Alignment(wrap_text=True, vertical="top")
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


CHEN_LOGO = Path(__file__).parent / "assets" / "logo-chenhsong.png"


def _logo_flowable(logo: bytes | None, max_w: float, max_h: float):
    """O logo do cliente no tamanho certo (sem distorcer), ou None se faltar ou não abrir."""
    if not logo:
        return None
    from reportlab.lib.utils import ImageReader
    from reportlab.platypus import Image
    try:
        w, h = ImageReader(io.BytesIO(logo)).getSize()
    except Exception:  # arquivo quebrado: o relatório sai sem logo, mas sai
        return None
    if not w or not h:
        return None
    k = min(max_w / w, max_h / h)
    img = Image(io.BytesIO(logo), width=w * k, height=h * k)
    img.hAlign = "LEFT"
    return img


def to_pdf(machine_name: str, period: str, tables: list[Table], logo: bytes | None = None,
           accent: str | None = None, powered_by: bool = False) -> bytes:
    """PDF do relatório. Com `logo` (o do cliente), ele vai no topo; sem, vai a faixa da Chen
    Hsong com o nome CH Pulse. `powered_by` põe "powered by Chen Hsong" no rodapé; `accent` (#rrggbb) é a cor da linha sob o título."""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import HRFlowable, Paragraph, SimpleDocTemplate, Spacer, Table as RTable, TableStyle

    from xml.sax.saxutils import escape as esc  # o Paragraph lê marcação: "B&R" precisa virar texto

    styles = getSampleStyleSheet()
    small = styles["BodyText"].clone("small", fontSize=8, leading=10)
    out = io.BytesIO()
    doc = SimpleDocTemplate(out, pagesize=landscape(A4), leftMargin=12 * mm, rightMargin=12 * mm,
                            topMargin=12 * mm, bottomMargin=16 * mm, title=f"Relatório {machine_name}")

    def footer(canvas, d):
        canvas.saveState()
        canvas.setFont("Helvetica", 7.5)
        canvas.setFillColor(colors.HexColor("#6B7280"))
        canvas.drawString(12 * mm, 8 * mm, f"Página {d.page}")
        canvas.drawRightString(d.pagesize[0] - 12 * mm, 8 * mm,
                               "CH Pulse · powered by Chen Hsong" if powered_by else "CH Pulse · Chen Hsong")
        canvas.restoreState()

    story = []
    img = _logo_flowable(logo, 60 * mm, 18 * mm)
    if img is not None:
        story += [img, Spacer(1, 4 * mm)]
    else:  # sem logo do cliente: faixa da Chen Hsong (o logo é branco, precisa do fundo escuro)
        ours = _logo_flowable(CHEN_LOGO.read_bytes() if CHEN_LOGO.exists() else None, 62 * mm, 10 * mm)
        white = {"fontName": "Helvetica-Bold", "fontSize": 14, "leading": 17, "textColor": colors.white}
        name = Paragraph("CH Pulse", styles["BodyText"].clone("marca", alignment=2, **white))
        chen = Paragraph("Chen Hsong", styles["BodyText"].clone("chen", **white))
        band = RTable([[ours or chen, name]], colWidths=[doc.width / 2] * 2)
        band.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#111111")),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("LEFTPADDING", (0, 0), (-1, -1), 5 * mm), ("RIGHTPADDING", (0, 0), (-1, -1), 5 * mm),
            ("TOPPADDING", (0, 0), (-1, -1), 3.5 * mm), ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5 * mm),
        ]))
        story += [band, Spacer(1, 4 * mm)]
    story += [Paragraph(f"Relatório de produção — {esc(machine_name)}", styles["Title"]),
              Paragraph(esc(period), styles["BodyText"])]
    if accent:
        story.append(HRFlowable(width="100%", thickness=1.5, color=colors.HexColor(accent),
                                spaceBefore=2 * mm, spaceAfter=0))
    story.append(Spacer(1, 6 * mm))
    max_rows = 200  # PDF é para ler: listas longas ficam no Excel
    for t in tables:
        story.append(Paragraph(esc(t.title), styles["Heading2"]))
        if not t.rows:
            story += [Paragraph("Nada no período.", small), Spacer(1, 4 * mm)]
            continue
        data = [[Paragraph(f"<b>{esc(c)}</b>", small) for c in t.columns]]
        for row in t.rows[:max_rows]:
            data.append([Paragraph(esc(str(_br(v))), small) for v in row])
        tbl = RTable(data, repeatRows=1, hAlign="LEFT")
        tbl.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#E3E8EC")),
            ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#B8C2CA")),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F6F8F9")]),
        ]))
        story.append(tbl)
        if len(t.rows) > max_rows:
            story.append(Paragraph(f"Mostrando {max_rows} de {len(t.rows)} linhas. A lista completa está no Excel.", small))
        story.append(Spacer(1, 5 * mm))
    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    return out.getvalue()
