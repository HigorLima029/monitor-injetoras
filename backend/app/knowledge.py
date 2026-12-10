"""Base de conhecimento da Senhora Chen: manuais e catálogos Chen Hsong em texto.

Os arquivos (.txt ou .md) ficam numa pasta fora do git (CONHECIMENTO_DIR, padrão
data/conhecimento/), porque o repositório é público e o material é da Chen Hsong.

O texto é cortado em trechos (por documento "# ..." e por página/seção "## ...") e a busca é
por palavras (BM25), sem banco vetorial e sem internet. A IA recebe só os melhores trechos,
com documento e página, para citar a fonte.
"""
from __future__ import annotations

import logging
import math
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger("conhecimento")

CHUNK_CHARS = 1100     # tamanho de cada trecho entregue à IA
MAX_RESULTS = 4        # trechos por busca (cabem no limite de tokens do plano grátis)
EXTS = (".txt", ".md")

STOP = set("""
a o e é de da do das dos em no na nos nas um uma uns umas para por com sem ao aos à às que se
como mais menos ou os as seu sua seus suas ele ela isso esse essa este esta qual quais quando onde
porque pra pro ser ter tem há foi são está estão the and of to in for el la los las del y en con
por para un una es que se lo al como más o maquina máquina injetora chen hsong
""".split())
_TOKEN = re.compile(r"[a-z0-9]+(?:[./-][a-z0-9]+)*")


def _fold(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.lower())
    return "".join(c for c in text if not unicodedata.combining(c))


def tokens(text: str) -> list[str]:
    """Palavras sem acento. Códigos (E.400.0, MK6.6, JM208) ficam inteiros e também em partes."""
    out: list[str] = []
    for tok in _TOKEN.findall(_fold(text)):
        if re.search(r"[./-]", tok):
            out.append(tok)
            out += [p for p in re.split(r"[./-]", tok) if p]
        else:
            out.append(tok)
        # "jm208" também casa com "jm" + "208"
        m = re.fullmatch(r"([a-z]+)(\d+)", tok)
        if m:
            out += [m.group(1), m.group(2)]
    return [t for t in out if t not in STOP and (len(t) > 1 or t.isdigit())]


def _clean(text: str) -> str:
    lines = []
    for line in text.splitlines():
        if line.strip().startswith("```"):
            continue
        lines.append(re.sub(r"[ \t]{2,}", "  ", line.strip()))
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


@dataclass
class Chunk:
    doc: str
    source: str
    section: str
    text: str
    tf: Counter
    length: int
    title_tokens: frozenset


def _split(text: str, size: int) -> list[str]:
    """Corta em blocos de ~size caracteres, de preferência entre parágrafos ou linhas."""
    parts, cur = [], ""
    for para in re.split(r"\n(?=\S)|\n\n", text):
        if len(cur) + len(para) + 1 > size and cur:
            parts.append(cur)
            cur = ""
        while len(para) > size:
            cut = para.rfind("\n", 0, size)
            cut = cut if cut > size // 3 else size
            parts.append((cur + "\n" + para[:cut]).strip() if cur else para[:cut])
            cur, para = "", para[cut:].lstrip()
        cur = f"{cur}\n{para}".strip() if cur else para
    if cur.strip():
        parts.append(cur)
    return [p for p in (x.strip() for x in parts) if len(p) > 40]


def parse(text: str, file_name: str = "") -> list[Chunk]:
    chunks: list[Chunk] = []
    doc, source, section, buf = "Introdução", file_name, "", []

    def flush():
        body = _clean("\n".join(buf))
        buf.clear()
        if not body:
            return
        title = f"{doc} {section}"
        for piece in _split(body, CHUNK_CHARS):
            tf = Counter(tokens(f"{doc} {section}\n{piece}"))
            chunks.append(Chunk(doc, source, section, piece, tf, sum(tf.values()) or 1,
                                frozenset(tokens(title))))

    for line in text.splitlines():
        if line.startswith("# "):
            flush()
            doc, section, source = line[2:].strip(), "", file_name
        elif line.startswith("## "):
            flush()
            section = line[3:].strip()
        else:
            m = re.match(r"\s*Fonte(?: original| dos dois recortes)?:\s*(.+?\.pdf)", line, re.I)
            if m:
                source = m.group(1)
            buf.append(line)
    flush()
    return chunks


class KnowledgeBase:
    def __init__(self, folder: str):
        self.folder = Path(folder) if folder else None
        self.chunks: list[Chunk] = []
        self._stamp: tuple = ()
        self._df: Counter = Counter()
        self._avg = 1.0

    def _files(self) -> list[Path]:
        if not self.folder or not self.folder.is_dir():
            return []
        return sorted(p for p in self.folder.iterdir() if p.is_file() and p.suffix.lower() in EXTS)

    def load(self) -> None:
        """(Re)lê a pasta quando um arquivo muda; assim basta copiar o arquivo, sem reiniciar."""
        files = self._files()
        stamp = tuple((p.name, p.stat().st_mtime, p.stat().st_size) for p in files)
        if stamp == self._stamp:
            return
        chunks: list[Chunk] = []
        for p in files:
            try:
                chunks += parse(p.read_text(encoding="utf-8", errors="replace"), p.name)
            except OSError:
                log.exception("não consegui ler %s", p)
        self.chunks, self._stamp = chunks, stamp
        self._df = Counter(t for c in chunks for t in c.tf)
        self._avg = (sum(c.length for c in chunks) / len(chunks)) if chunks else 1.0
        log.info("conhecimento: %d arquivo(s), %d trechos", len(files), len(chunks))

    @property
    def documents(self) -> list[str]:
        self.load()
        return list(dict.fromkeys(c.doc for c in self.chunks))

    def guide(self) -> str:
        """Orientação de atendimento que abre o arquivo do especialista (antes do 1º "# ")."""
        self.load()
        text = "\n".join(c.text for c in self.chunks if c.doc == "Introdução")
        i = text.find("Orientação")
        return text[i:] if i >= 0 else text

    def search(self, query: str, family: str = "", k: int = MAX_RESULTS) -> list[dict]:
        self.load()
        q = tokens(f"{query} {family}")
        if not q or not self.chunks:
            return []
        fam = set(tokens(family))
        n = len(self.chunks)
        k1, b = 1.4, 0.7
        scored = []
        for c in self.chunks:
            s = 0.0
            for t in set(q):
                f = c.tf.get(t)
                if not f:
                    continue
                idf = math.log(1 + (n - self._df[t] + 0.5) / (self._df[t] + 0.5))
                s += idf * f * (k1 + 1) / (f + k1 * (1 - b + b * c.length / self._avg))
            if s <= 0:
                continue
            hits = len(c.title_tokens & set(q))
            s *= 1 + 0.35 * hits                      # pergunta cita o modelo/seção do documento
            if fam and fam <= c.title_tokens:
                s *= 1.6                               # família pedida explicitamente
            scored.append((s, c))
        scored.sort(key=lambda x: x[0], reverse=True)
        out = []
        for _, c in scored[:k]:
            out.append({"documento": c.doc, "arquivo_original": c.source,
                        "secao": c.section or "(início)", "trecho": c.text})
        return out
