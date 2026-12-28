"""Tarefas do Auvo guardadas no Monitor (só as colunas que o gestor usa) e a sincronização.

A sincronização puxa da API as tarefas de um período e grava/atualiza pelo taskID.
Fica num banco próprio (data/auvo.db): não mistura com os dados das máquinas.
"""
from __future__ import annotations

import logging
import re
import sqlite3
import threading
import time
import unicodedata
from datetime import date, timedelta

log = logging.getLogger("auvo")

# coluna do banco -> (título no relatório, campo da API)
COLUMNS = {
    "creation_date": ("Data cadastro tarefa", "creationDate"),
    "task_date": ("Data", "taskDate"),
    "task_type": ("Tipo da tarefa", "taskTypeDescription"),
    "responsible": ("Responsável", "userToName"),
    "customer": ("Cliente", "customerDescription"),
    "orientation": ("Orientação", "orientation"),
    "report": ("Relato", "report"),
    "pendency": ("Pendências", "pendency"),
}
SEM_TIPO = "Sem tipo"


def _text(v) -> str:
    return "" if v is None else str(v).strip()


# Questionários: só entram as perguntas técnicas (lista do que PODE). Refeição, pernoite, pedágio, fotos,
# nº de série, tensões e qualquer pergunta desconhecida (que pode ter nome de gente) nem são gravadas.
_SYMPTOM = re.compile(r"sintoma|motivo do chamado|defeito|problema|falha")
_WORK = re.compile(r"servicos? (executad|realizad)|servicios? (ejecutad|realizad)|solucao|causa|diagnostico|detalhamento|"
                   r"^mecanic|^eletric|^processo|^comando|^hidraulic|pecas? (trocad|substituid)|^verificar|recomendac")
_NOT_TEXT = re.compile(r"^fotos?\b|assinatura|^nome\b")
_EMPTY_REPLY = {"ok", "sim", "nao", "si", "no", "na", "n/a", "true", "false", "feito", "nenhum", "nenhuma", "conforme", "normal"}


def _plain(s: str) -> str:
    s = "".join(c for c in unicodedata.normalize("NFKD", s.lower()) if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", s).strip()


def technical_answers(t: dict) -> tuple[str, str]:
    """(problema, serviço) que o técnico escreveu nos questionários da tarefa."""
    symptom, work = [], []
    for form in t.get("questionnaires") or []:
        for a in (form or {}).get("answers") or []:
            if not isinstance(a, dict):
                continue
            label, reply = _text(a.get("questionDescription")), a.get("reply")
            reply = ", ".join(_text(x) for x in reply) if isinstance(reply, list) else _text(reply)
            q = _plain(label)
            if (_plain(reply).strip(" .!") in _EMPTY_REPLY or len(re.findall(r"[^\W\d_]", reply)) < 4
                    or re.match(r"https?://", reply) or _NOT_TEXT.search(q)):
                continue
            if _SYMPTOM.search(q):
                symptom.append(reply)
            elif _WORK.search(q):
                line = f"{label.strip(' :')}: {reply}"
                # o serviço executado vem primeiro: é o que não pode ser cortado
                work.insert(0, line) if "execut" in q or "ejecut" in q else work.append(line)
    return "\n".join(dict.fromkeys(symptom)), "\n".join(dict.fromkeys(work))


def from_api(t: dict) -> dict:
    row = {col: _text(t.get(field)) for col, (_, field) in COLUMNS.items()}
    row["task_type"] = row["task_type"] or SEM_TIPO
    row["task_id"] = int(t["taskID"])
    row["customer_id"] = t.get("customerId")
    row["finished"] = 1 if t.get("finished") else 0
    row["task_url"] = _text(t.get("taskUrl"))
    row["last_update"] = _text(t.get("dateLastUpdate"))
    row["symptom"], row["work"] = technical_answers(t)
    return row


class AuvoStore:
    def __init__(self, path: str):
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.Lock()
        with self.lock, self.db:
            self.db.executescript(
                """
                CREATE TABLE IF NOT EXISTS auvo_tasks (
                    task_id INTEGER PRIMARY KEY,
                    creation_date TEXT, task_date TEXT, task_type TEXT, responsible TEXT,
                    customer_id INTEGER, customer TEXT, orientation TEXT, report TEXT, pendency TEXT,
                    finished INTEGER, task_url TEXT, last_update TEXT, synced_at REAL
                );
                CREATE INDEX IF NOT EXISTS ix_auvo_date ON auvo_tasks(task_date);
                CREATE TABLE IF NOT EXISTS auvo_meta (key TEXT PRIMARY KEY, value TEXT);
                """
            )
            have = {r["name"] for r in self.db.execute("PRAGMA table_info(auvo_tasks)")}
            if "work" not in have:  # banco de antes dos questionários: cria e busca o período todo de novo
                self.db.execute("ALTER TABLE auvo_tasks ADD COLUMN symptom TEXT NOT NULL DEFAULT ''")
                self.db.execute("ALTER TABLE auvo_tasks ADD COLUMN work TEXT NOT NULL DEFAULT ''")
                self.db.execute("DELETE FROM auvo_meta WHERE key='backfill_days'")

    def upsert(self, rows: list[dict]) -> int:
        now = time.time()
        cols = ["task_id", "customer_id", "finished", "task_url", "last_update", "symptom", "work", *COLUMNS]
        sql = (f"INSERT INTO auvo_tasks ({','.join(cols)}, synced_at) VALUES ({','.join('?' * len(cols))}, ?) "
               f"ON CONFLICT(task_id) DO UPDATE SET " + ", ".join(f"{c}=excluded.{c}" for c in cols[1:])
               + ", synced_at=excluded.synced_at")
        with self.lock, self.db:
            self.db.executemany(sql, [[r.get(c) for c in cols] + [now] for r in rows])
        return len(rows)

    def query(self, start: str, end: str, responsible: str = "", customer: str = "",
              task_type: str = "", text: str = "", limit: int = 5000) -> list[dict]:
        """Tarefas com data entre start e end (yyyy-mm-dd, inclusive), mais recentes primeiro."""
        where, args = ["substr(task_date,1,10) BETWEEN ? AND ?"], [start, end]
        for col, val in (("responsible", responsible), ("customer", customer), ("task_type", task_type)):
            if val:
                where.append(f"{col} = ?")
                args.append(val)
        if text:
            where.append("(report LIKE ? OR pendency LIKE ? OR orientation LIKE ? OR customer LIKE ?)")
            args += [f"%{text}%"] * 4
        sql = f"SELECT * FROM auvo_tasks WHERE {' AND '.join(where)} ORDER BY task_date DESC, task_id DESC LIMIT ?"
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, [*args, limit])]

    def options(self, start: str, end: str) -> dict[str, list[str]]:
        out = {}
        with self.lock:
            for col in ("responsible", "customer", "task_type"):
                out[col] = [r[0] for r in self.db.execute(
                    f"SELECT DISTINCT {col} FROM auvo_tasks WHERE substr(task_date,1,10) BETWEEN ? AND ? "
                    f"AND {col} != '' ORDER BY {col}", (start, end))]
        return out

    def finished_reports(self) -> list[dict]:
        """Tarefas concluídas com relato (base de conhecimento da Senhora Chen)."""
        with self.lock:
            return [dict(r) for r in self.db.execute(
                "SELECT task_id, task_date, task_type, responsible, customer, orientation, report, pendency, "
                "task_url, symptom, work FROM auvo_tasks WHERE finished=1 AND (report != '' OR work != '')")]

    def names(self) -> tuple[list[str], list[str]]:
        """Todos os clientes e técnicos já vistos (para tirar os nomes dos textos)."""
        with self.lock:
            return tuple([r[0] for r in self.db.execute(f"SELECT DISTINCT {c} FROM auvo_tasks WHERE {c} != ''")]
                         for c in ("customer", "responsible"))

    def stamp(self) -> tuple:
        """Muda sempre que uma sincronização grava algo."""
        with self.lock:
            return tuple(self.db.execute("SELECT COUNT(*), MAX(synced_at) FROM auvo_tasks").fetchone())

    def count(self) -> int:
        with self.lock:
            return self.db.execute("SELECT COUNT(*) FROM auvo_tasks").fetchone()[0]

    def get_meta(self, key: str) -> str | None:
        with self.lock:
            r = self.db.execute("SELECT value FROM auvo_meta WHERE key=?", (key,)).fetchone()
        return r[0] if r else None

    def set_meta(self, key: str, value: str | None) -> None:
        with self.lock, self.db:
            self.db.execute("INSERT INTO auvo_meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                            (key, value))

    def close(self) -> None:
        self.db.close()


class AuvoSync:
    """Puxa as tarefas do Auvo para o banco local. Na primeira vez busca `backfill_days`;
    depois, só os últimos `recent_days` (tarefas antigas ainda podem ganhar relato/pendência)."""

    def __init__(self, client, store: AuvoStore, backfill_days: int = 90, recent_days: int = 30,
                 today=date.today):
        self.client, self.store = client, store
        self.backfill_days, self.recent_days = backfill_days, recent_days
        self.today = today
        self._running = threading.Lock()

    def run(self, days: int | None = None, wait: float = 0) -> dict:
        """`wait` > 0: se outra sincronização estiver rodando, espera ela terminar (botão da tela)."""
        got = self._running.acquire(timeout=wait) if wait > 0 else self._running.acquire(blocking=False)
        if not got:
            return {"ok": False, "error": "já existe uma sincronização em andamento"}
        try:
            if days is None:
                # período maior no .env que o já buscado: puxa as tarefas antigas uma vez
                done = int(self.store.get_meta("backfill_days") or 0)
                days = self.recent_days if done >= self.backfill_days else self.backfill_days
            end = self.today() + timedelta(days=1)
            start = self.today() - timedelta(days=days)
            rows = [from_api(t) for t in self.client.iter_tasks(start.isoformat(), end.isoformat())]
            n = self.store.upsert(rows)
            self.store.set_meta("last_sync", str(time.time()))
            if days >= int(self.store.get_meta("backfill_days") or 0) and days >= self.backfill_days:
                self.store.set_meta("backfill_days", str(days))
            self.store.set_meta("last_error", None)
            log.info("Auvo: %d tarefas sincronizadas (%s a %s)", n, start, end)
            return {"ok": True, "tasks": n, "start": start.isoformat(), "end": end.isoformat()}
        except Exception as e:  # rede, login, resposta estranha: registra e segue
            self.store.set_meta("last_error", f"{time.time()}|{e}")
            log.warning("Auvo: falha na sincronização: %s", e)
            return {"ok": False, "error": str(e)}
        finally:
            self._running.release()

    def status(self) -> dict:
        last = self.store.get_meta("last_sync")
        err = self.store.get_meta("last_error")
        err_at, _, err_msg = (err or "").partition("|")
        return {
            "enabled": True,
            "running": self._running.locked(),
            "last_sync": float(last) if last else None,
            "last_error": err_msg or None,
            "last_error_at": float(err_at) if err else None,
            "tasks": self.store.count(),
        }
