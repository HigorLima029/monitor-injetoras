"""Histórico de alteração de parâmetros (antes -> depois, com data e hora).

A cada leitura completa (todas as variáveis, ~1 min) o Monitor compara os parâmetros com a
leitura completa anterior. Para não encher o histórico de "alterações" que não são ajustes:
  - a 1ª leitura completa depois de conectar só vira a base (não compara com nada; foi o erro
    do iChen, que registrou dezenas de mudanças falsas na hora em que o gateway ligou);
  - variáveis de processo/valor real ficam de fora pelo nome (Now, Real, Act, contadores...);
  - variável que muda o tempo todo é tratada como valor de processo e ignorada (volátil);
  - quem olha pode marcar uma variável como "não é parâmetro", e ela sai do histórico.
"""
from __future__ import annotations

import math
import re
from collections import deque

from .tags import ALARM_PREFIX, KPI_META, PIECE_TAG

PARAM_SCHEMA = """
CREATE TABLE IF NOT EXISTS param_changes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    tag TEXT NOT NULL,
    old TEXT,
    new TEXT
);
CREATE INDEX IF NOT EXISTS ix_param_changes_ts ON param_changes(ts);
CREATE TABLE IF NOT EXISTS param_ignore (tag TEXT PRIMARY KEY);
"""

# Valores reais / de processo (não são ajustes do operador). Comparação por pedaço do nome.
_PROCESS = re.compile(
    r"(Now|Real|Act(ual)?|Monitor|Last|Consumption|Count(er)?|Production|Total|Status|State|WiFi|"
    r"Sensor|Current|Cur[A-Z]|Elapsed|Remain|Version)",
)
# KPIs do Monitor que são ajustes e devem entrar (setpoints de temperatura etc.)
_KPI_SETPOINT = re.compile(r"^(Max|Min)?Temp(Nozzle|Z\d+|Oil)$")

VOLATILE_WINDOW = 10  # leituras completas observadas
VOLATILE_CHANGES = 3  # mudou em 3 das últimas 10: é valor de processo
STABLE_READS = 2  # só vale como ajuste se estava parado nas 2 leituras completas anteriores


def is_candidate(tag: str) -> bool:
    if tag.startswith(ALARM_PREFIX) or tag == PIECE_TAG:
        return False
    if _KPI_SETPOINT.match(tag):
        return True
    if tag in KPI_META:
        return False
    return not _PROCESS.search(tag)


def _norm(v):
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, (int, float)):
        if isinstance(v, float) and not math.isfinite(v):
            return None
        return round(float(v), 4)
    if v is None:
        return None
    return str(v)


def _text(v) -> str | None:
    if v is None:
        return None
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)


class ParamStorageMixin:
    def add_param_changes(self, ts: float, changes: list[tuple[str, object, object]]) -> None:
        if not changes:
            return
        with self._lock, self._conn:
            self._conn.executemany(
                "INSERT INTO param_changes(ts, tag, old, new) VALUES (?,?,?,?)",
                [(ts, t, _text(o), _text(n)) for t, o, n in changes],
            )

    def param_changes(self, since: float, limit: int = 1000) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, ts, tag, old, new FROM param_changes WHERE ts >= ? "
                "AND tag NOT IN (SELECT tag FROM param_ignore) ORDER BY ts DESC, id DESC LIMIT ?",
                (since, limit),
            ).fetchall()
        return [dict(zip(("id", "ts", "tag", "old", "new"), r)) for r in rows]

    def ignored_params(self) -> set[str]:
        with self._lock:
            return {r[0] for r in self._conn.execute("SELECT tag FROM param_ignore")}

    def set_param_ignored(self, tag: str, ignored: bool) -> None:
        with self._lock, self._conn:
            if ignored:
                self._conn.execute("INSERT OR IGNORE INTO param_ignore(tag) VALUES (?)", (tag,))
            else:
                self._conn.execute("DELETE FROM param_ignore WHERE tag=?", (tag,))


class ParamTracker:
    def __init__(self, storage):
        self.storage = storage
        self.base: dict[str, object] | None = None
        self.recent: dict[str, deque] = {}  # tag -> mudou? nas últimas leituras completas
        self.volatile: set[str] = set()

    def reset(self) -> None:
        """Conexão caiu/voltou: a próxima leitura completa vira a base de novo."""
        self.base = None

    def on_full_read(self, ts: float, values: dict[str, object]) -> list[tuple[str, object, object]]:
        cur = {t: _norm(v) for t, v in values.items() if is_candidate(t)}
        if self.base is None:
            self.base = cur
            return []
        ignored = self.storage.ignored_params()
        changes = []
        for tag, new in cur.items():
            if tag not in self.base:
                continue  # variável que apareceu agora: vira base
            old = self.base[tag]
            changed = old != new
            hist = self.recent.setdefault(tag, deque(maxlen=VOLATILE_WINDOW))
            stable = len(hist) >= STABLE_READS and not any(list(hist)[-STABLE_READS:])
            hist.append(changed)
            if sum(hist) >= VOLATILE_CHANGES:
                self.volatile.add(tag)
            if (changed and stable and old is not None and new is not None
                    and tag not in self.volatile and tag not in ignored):
                changes.append((tag, old, new))
        self.base.update(cur)
        self.storage.add_param_changes(ts, changes)
        return changes
