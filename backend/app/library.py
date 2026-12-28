"""Manuais e vídeos de cada painel (biblioteca por família de controlador).

Cada família (CHY, B&R, Beckhoff, Inovance) tem sua pasta, e "geral" vale para todas:

    BIBLIOTECA_DIR/<familia>/<id>.<ext>    o arquivo (vídeo, PDF, planilha...)
    BIBLIOTECA_DIR/<familia>/<id>.json     título, tipo, data e, nos vídeos, a transcrição

A pasta fica fora do git (vídeos são grandes e o repositório é público). Na hospedagem, aponte
BIBLIOTECA_DIR para um disco que não se perde em cada deploy.

A Senhora Chen busca nas transcrições (com o minuto de cada trecho) e no texto dos documentos,
só da família da máquina aberta + geral, para não responder sobre a B&R com material da CHY.
"""
from __future__ import annotations

import json
import logging
import math
import re
import secrets
import threading
import time
import unicodedata
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from .knowledge import _split, tokens

log = logging.getLogger("biblioteca")

FAMILIAS = {"geral": "Geral (todas)", "chy": "CHY", "br": "B&R", "beckhoff": "Beckhoff", "inovance": "Inovance"}
_KIND_FAMILIA = {"chy": "chy", "chy_painel": "chy", "em63": "br", "ads": "beckhoff", "inovance": "inovance"}

VIDEO_EXTS = {".mp4": "video/mp4", ".webm": "video/webm", ".mov": "video/quicktime", ".m4v": "video/mp4"}
DOC_EXTS = {".pdf": "application/pdf", ".txt": "text/plain; charset=utf-8", ".md": "text/markdown; charset=utf-8",
            ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
            ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg"}
TEXT_EXTS = {".txt", ".md"}
WINDOW_SECONDS = 30      # trechos de vídeo entregues à IA: ~30 s de fala cada
MAX_RESULTS = 3
_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,80}$")


def familia_da_maquina(m) -> str:
    """Família do painel: pelo tipo de conexão; no demo, pelo nome (ex.: "JM228 MK6 B&R")."""
    kind = getattr(m, "kind", "")
    if kind in _KIND_FAMILIA:
        return _KIND_FAMILIA[kind]
    name = _fold(getattr(m, "name", ""))
    for word, fam in (("b&r", "br"), ("inovance", "inovance"), ("beckhoff", "beckhoff")):
        if word in name:
            return fam
    return "chy"


def _fold(text: str) -> str:
    text = unicodedata.normalize("NFKD", (text or "").lower())
    return "".join(c for c in text if not unicodedata.combining(c))


def slug(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", _fold(text)).strip("-")[:50].strip("-")
    return s or "arquivo"


def tempo(seconds: float) -> str:
    s = int(seconds or 0)
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def kind_of(name: str) -> str | None:
    ext = Path(name).suffix.lower()
    return "video" if ext in VIDEO_EXTS else "documento" if ext in DOC_EXTS else None


def media_type(name: str) -> str:
    ext = Path(name).suffix.lower()
    return VIDEO_EXTS.get(ext) or DOC_EXTS.get(ext) or "application/octet-stream"


def looks_valid(ext: str, head: bytes) -> bool:
    """Confere o começo do arquivo para não aceitar qualquer coisa com a extensão trocada."""
    ext = ext.lower()
    if ext in (".mp4", ".mov", ".m4v"):
        return head[4:8] == b"ftyp"
    if ext == ".webm":
        return head.startswith(b"\x1a\x45\xdf\xa3")
    if ext == ".pdf":
        return head.startswith(b"%PDF")
    if ext in (".docx", ".xlsx", ".pptx"):
        return head.startswith(b"PK")
    if ext == ".png":
        return head.startswith(b"\x89PNG")
    if ext in (".jpg", ".jpeg"):
        return head.startswith(b"\xff\xd8\xff")
    if ext in TEXT_EXTS:
        return b"\x00" not in head
    return False


# ---- legendas enviadas à mão (.srt / .vtt / texto com "0:12 ...") ------------
_TS = r"(?:(\d+):)?(\d{1,2}):(\d{2})(?:[.,](\d{1,3}))?"


def _secs(h, m, s, ms) -> float:
    return int(h or 0) * 3600 + int(m) * 60 + int(s) + (int((ms or "0").ljust(3, "0")) / 1000)


def parse_subtitles(text: str) -> list[dict]:
    """SRT/VTT ("00:00:01,000 --> 00:00:04,000") ou linhas "1:12 texto". Devolve segmentos."""
    segs: list[dict] = []
    arrow = re.compile(rf"{_TS}\s*-->\s*{_TS}")
    lines = text.replace("\r", "").split("\n")
    i = 0
    while i < len(lines):
        m = arrow.search(lines[i])
        if m:
            g = m.groups()
            ini, fim = _secs(*g[:4]), _secs(*g[4:])
            buf = []
            i += 1
            while i < len(lines) and lines[i].strip() and not arrow.search(lines[i]):
                buf.append(re.sub(r"<[^>]+>", "", lines[i]).strip())
                i += 1
            if buf and buf[-1].isdigit() and len(buf) > 1:
                buf.pop()
            if buf:
                segs.append({"ini": ini, "fim": fim, "texto": " ".join(buf)})
            continue
        m = re.match(rf"\s*\[?{_TS}\]?\s*[-–:]?\s*(.+)", lines[i])
        if m and not arrow.search(lines[i]):
            g = m.groups()
            segs.append({"ini": _secs(*g[:4]), "fim": None, "texto": g[4].strip()})
        i += 1
    for a, b in zip(segs, segs[1:]):
        if a["fim"] is None:
            a["fim"] = b["ini"]
    if segs and segs[-1]["fim"] is None:
        segs[-1]["fim"] = segs[-1]["ini"] + 5
    return [s for s in segs if s["texto"]]


@dataclass
class _Chunk:
    item: dict
    ini: float | None
    pagina: int | None
    text: str
    tf: Counter
    length: int
    falas: list | None = None   # vídeo: [(segundo, texto)] de cada frase do trecho


def _windows(segments: list[dict]) -> list[list[tuple[float, str]]]:
    """Junta as frases da transcrição em janelas de ~30 s, guardando o segundo de cada frase."""
    out, cur = [], []
    for s in segments:
        txt = (s.get("pt") or s.get("texto") or "").strip()
        if not txt:
            continue
        ini = float(s.get("ini") or 0)
        cur.append((ini, txt))
        if float(s.get("fim") or ini) - cur[0][0] >= WINDOW_SECONDS:
            out.append(cur)
            cur = []
    if cur:
        out.append(cur)
    return out


class Library:
    def __init__(self, folder: str):
        self.folder = Path(folder or "data/biblioteca")
        self.lock = threading.RLock()  # ler, mudar e gravar um item sem outro gravar no meio
        self._stamp: tuple = ()
        self._chunks: list[_Chunk] = []
        self._df: Counter = Counter()
        self._avg = 1.0

    # ---- arquivos ----------------------------------------------------------
    def dir(self, familia: str) -> Path:
        if familia not in FAMILIAS:
            raise ValueError("família desconhecida")
        return self.folder / familia

    def _meta_path(self, familia: str, id: str) -> Path:
        if not _ID.match(id or ""):
            raise ValueError("item inválido")
        return self.dir(familia) / f"{id}.json"

    def get(self, familia: str, id: str) -> dict | None:
        try:
            p = self._meta_path(familia, id)
        except ValueError:
            return None
        if not p.is_file():
            return None
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            log.exception("metadado ilegível: %s", p)
            return None

    def file_of(self, item: dict) -> Path:
        return self.dir(item["familia"]) / item["arquivo"]

    def save(self, item: dict) -> None:
        p = self._meta_path(item["familia"], item["id"])
        tmp = p.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(item, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(p)

    def apply(self, id: str, **changes) -> dict | None:
        """Grava só estes campos no item como ele está AGORA: se mudou de painel ou de título durante
        a leitura, vale o novo; se foi apagado, não volta (devolve None)."""
        with self.lock:
            item = next((i for i in (self.get(f, id) for f in FAMILIAS) if i), None)
            if item is not None:
                item.update(changes)
                self.save(item)
            return item

    def new_item(self, familia: str, original_name: str, titulo: str) -> dict:
        ext = Path(original_name).suffix.lower()
        kind = kind_of(original_name)
        if kind is None:
            raise ValueError("tipo de arquivo não aceito")
        folder = self.dir(familia)
        folder.mkdir(parents=True, exist_ok=True)
        base = slug(titulo or Path(original_name).stem)
        id = f"{base}-{secrets.token_hex(3)}"
        return {"id": id, "familia": familia, "tipo": kind, "titulo": (titulo or Path(original_name).stem)[:120],
                "arquivo": f"{id}{ext}", "nome_original": Path(original_name).name[:200],
                "enviado_em": time.time(), "tamanho": 0,
                "transcricao": [], "idioma": "", "status": "pronto" if kind == "documento" else "aguardando",
                "erro": "", "duracao": None}

    def delete(self, familia: str, id: str) -> bool:
        with self.lock:
            item = self.get(familia, id)
            if item is None:
                return False
            self.file_of(item).unlink(missing_ok=True)
            self._meta_path(familia, id).unlink(missing_ok=True)
            (self.dir(familia) / f"{id}.txt").unlink(missing_ok=True)
            return True

    def items(self, familias: list[str] | None = None) -> list[dict]:
        out = []
        for fam in familias or list(FAMILIAS):
            d = self.folder / fam
            if not d.is_dir():
                continue
            for p in d.glob("*.json"):
                item = self.get(fam, p.stem)
                if item:
                    out.append(item)
        out.sort(key=lambda x: x.get("enviado_em", 0), reverse=True)
        return out

    @staticmethod
    def public(item: dict, with_transcript: bool = False) -> dict:
        keys = ("id", "familia", "tipo", "titulo", "arquivo", "nome_original", "enviado_em", "tamanho",
                "idioma", "status", "erro", "duracao")
        out = {k: item.get(k) for k in keys}
        out["familia_nome"] = FAMILIAS.get(item.get("familia", ""), "")
        out["tem_transcricao"] = bool(item.get("transcricao"))
        out["tem_texto"] = bool(item.get("transcricao")) or bool(item.get("texto_paginas"))
        if with_transcript:
            out["transcricao"] = item.get("transcricao") or []
        return out

    # ---- texto dos documentos ----------------------------------------------
    def extract_text(self, item: dict) -> None:
        """Guarda o texto de PDF/TXT/MD (por página) para a busca. Outros tipos: só download."""
        path = self.file_of(item)
        ext = path.suffix.lower()
        pages: list[str] = []
        try:
            if ext in TEXT_EXTS:
                pages = [path.read_text(encoding="utf-8", errors="replace")]
            elif ext == ".pdf":
                try:
                    from pypdf import PdfReader
                except ImportError:
                    log.warning("pypdf não instalado: o PDF fica só para download")
                    return
                reader = PdfReader(str(path))
                pages = [(pg.extract_text() or "") for pg in reader.pages[:600]]
        except Exception:  # PDF quebrado/protegido: fica só para download
            log.warning("não consegui ler o texto de %s (fica só para download)", path.name)
            return
        item["texto_paginas"] = [p.strip()[:20000] for p in pages]

    # ---- busca ---------------------------------------------------------------
    def _load(self) -> None:
        files = sorted(self.folder.glob("*/*.json")) if self.folder.is_dir() else []
        stamp = tuple((str(p), p.stat().st_mtime) for p in files)
        if stamp == self._stamp:
            return
        chunks: list[_Chunk] = []
        for item in self.items():
            head = f"{item.get('titulo', '')}\n"
            if item.get("tipo") == "video":
                for falas in _windows(item.get("transcricao") or []):
                    txt = " ".join(t for _, t in falas)
                    tf = Counter(tokens(head + txt))
                    chunks.append(_Chunk(item, falas[0][0], None, txt, tf, sum(tf.values()) or 1, falas))
            for n, page in enumerate(item.get("texto_paginas") or [], 1):
                for piece in _split(page, 1000) if page else []:
                    tf = Counter(tokens(head + piece))
                    chunks.append(_Chunk(item, None, n, piece, tf, sum(tf.values()) or 1))
        self._chunks, self._stamp = chunks, stamp
        self._df = Counter(t for c in chunks for t in c.tf)
        self._avg = (sum(c.length for c in chunks) / len(chunks)) if chunks else 1.0

    def search(self, query: str, familias: list[str], k: int = MAX_RESULTS) -> list[dict]:
        self._load()
        q = set(tokens(query))
        pool = [c for c in self._chunks if c.item.get("familia") in familias]
        if not q or not pool:
            return []
        n = len(self._chunks)
        k1, b = 1.4, 0.7
        scored = []
        for c in pool:
            s = 0.0
            for t in q:
                f = c.tf.get(t)
                if f:
                    idf = math.log(1 + (n - self._df[t] + 0.5) / (self._df[t] + 0.5))
                    s += idf * f * (k1 + 1) / (f + k1 * (1 - b + b * c.length / self._avg))
            if s > 0:
                scored.append((s, c))
        scored.sort(key=lambda x: x[0], reverse=True)
        out = []
        for _, c in scored[:k]:
            it = c.item
            hit = {"titulo": it["titulo"], "tipo": it["tipo"], "painel": FAMILIAS.get(it["familia"], ""),
                   "familia": it["familia"], "id": it["id"], "trecho": c.text[:900]}
            if c.falas:
                best = self._best_line(c.falas, q)
                hit["minuto"] = tempo(best)
                hit["segundos"] = int(best)
                # cada frase com o seu minuto: a IA cita o minuto da frase que responde
                hit["trecho"] = "\n".join(f"{tempo(t)} {txt}" for t, txt in c.falas)[:1400]
                hit["minutos_do_trecho"] = {tempo(t): int(t) for t, _ in c.falas}
            if c.pagina is not None:
                hit["pagina"] = c.pagina
            out.append(hit)
        return out

    def _best_line(self, falas: list[tuple[float, str]], q: set[str]) -> float:
        """Segundo da frase do trecho que mais combina com a pergunta (empate: a primeira)."""
        best, best_s = falas[0][0], 0.0
        for t, txt in falas:
            s = sum(math.log(1 + len(self._chunks) / (1 + self._df[w])) for w in set(tokens(txt)) & q)
            if s > best_s:
                best, best_s = t, s
        return best

    def catalog(self, familias: list[str]) -> list[dict]:
        return [{"titulo": i["titulo"], "tipo": i["tipo"], "painel": FAMILIAS.get(i["familia"], ""),
                 "status": i.get("status")} for i in self.items(familias)]
