"""Coletor: lê o gateway periodicamente, guarda histórico e avisa os clientes WebSocket."""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Callable

from .sources import Source
from .storage import Storage
from .params import ParamTracker
from .stops import StopTracker
from .tags import ALARM_PREFIX, HISTORY_TAGS, PIECE_TAG, alarm_label

log = logging.getLogger("coletor")


def to_number(value: Any) -> float | None:
    if isinstance(value, bool):
        return float(value)
    if isinstance(value, (int, float)):
        return float(value)
    return None


class Collector:
    def __init__(self, source: Source, storage: Storage, poll_seconds: float = 5,
                 full_poll_seconds: float = 60, retention_days: int = 7, read_timeout: float = 20,
                 cavities: Callable[[], int] | None = None,
                 stop_min_seconds: Callable[[], float] | None = None,
                 on_pieces: Callable[[float], None] | None = None,
                 on_alarms: Callable[[set[str], float], None] | None = None):
        self.source = source
        self.storage = storage
        self.poll_seconds = poll_seconds
        self.full_poll_seconds = full_poll_seconds
        self.retention_days = retention_days
        # Limite de cada conexão/leitura: em Wi-Fi/4G a conexão pode cair "em silêncio" e a
        # leitura ficaria esperando para sempre, com o painel mostrando dados velhos.
        self.read_timeout = read_timeout

        self.connected = False
        self.last_ok: float | None = None
        self.last_error: str | None = None
        self.tags: list[str] = []
        self.values: dict[str, Any] = {}
        self.active_alarms: set[str] = storage.open_alarm_tags()
        self.last_count_change: float | None = None
        # Peças = ciclos x cavidades ativas do molde montado na hora de cada ciclo. O total é
        # acumulado aqui (e guardado como PieceCount), para a troca de molde não mudar o passado.
        self.cavities = cavities or (lambda: 1)
        self.piece_count: float = storage.last_value(PIECE_TAG) or 0.0
        self.on_pieces = on_pieces  # peças novas -> ordem de produção em andamento
        self.on_alarms = on_alarms  # alarmes que acabaram de ligar -> aviso por e-mail
        self.reads = 0
        # paradas: começam quando o contador fica parado mais que o tempo mínimo da máquina
        self.stops = StopTracker(storage, stop_min_seconds or (lambda: 120))
        self._lost_at: float | None = None
        self.params = ParamTracker(storage)
        self._last_full = 0.0
        self._last_prune = 0.0
        self._subscribers: set[asyncio.Queue] = set()
        self._watched: dict[str, float] = {}
        self._task: asyncio.Task | None = None
        self._wake = asyncio.Event()

    # ---- ciclo de vida --------------------------------------------------
    def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name="coletor")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        await self.source.close()

    def set_poll_seconds(self, seconds: float) -> None:
        """Novo intervalo entre leituras; acorda o laço se estiver dormindo (alguém entrou: ler já)."""
        if seconds == self.poll_seconds:
            return
        self.poll_seconds = seconds
        self._wake.set()

    async def _pause(self, started: float) -> None:
        """Dorme `poll_seconds` desde `started` (fim da leitura); trocar o intervalo recalcula na hora."""
        loop = asyncio.get_running_loop()
        while True:
            self._wake.clear()
            remaining = started + self.poll_seconds - loop.time()
            if remaining <= 0:
                return
            try:
                await asyncio.wait_for(self._wake.wait(), remaining)
            except asyncio.TimeoutError:
                return

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=5)
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self._subscribers.discard(q)

    # ---- leitura --------------------------------------------------------
    @property
    def alarm_tags(self) -> list[str]:
        return [t for t in self.tags if t.startswith(ALARM_PREFIX)]

    @property
    def fast_tags(self) -> list[str]:
        known = set(self.tags)
        now = time.time()
        self._watched = {t: exp for t, exp in self._watched.items() if exp > now}
        base = [t for t in HISTORY_TAGS if t in known] + self.alarm_tags
        extra = [t for t in self._watched if t in known and t not in base]
        return base + extra

    def watch(self, tags: list[str], seconds: float = 30) -> None:
        """Inclui tags na leitura rápida enquanto alguém está olhando a tela que as usa."""
        until = time.time() + seconds
        for t in tags:
            self._watched[t] = until

    def current(self, tags: list[str]) -> dict[str, Any]:
        return {t: self.values.get(t) for t in tags}

    async def _run(self) -> None:
        while True:
            try:
                await asyncio.wait_for(self.source.connect(), self.read_timeout * 2)
                self.tags = await asyncio.wait_for(self.source.list_tags(), self.read_timeout * 3)
                self.stops.on_reconnect(self._lost_at, time.time())
                self._lost_at = None
                self.connected = True
                self.last_error = None
                log.info("conectado: %d variáveis", len(self.tags))
                loop = asyncio.get_running_loop()
                while True:
                    await self.poll_once()
                    await self._pause(loop.time())
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # rede instável: registra e tenta de novo
                self.connected = False
                if isinstance(exc, asyncio.TimeoutError):
                    self.last_error = f"o painel não respondeu em {self.read_timeout:.0f} s (rede lenta ou caiu)"
                else:
                    self.last_error = f"{type(exc).__name__}: {exc}"[:300]
                log.warning("conexão caiu: %s", self.last_error)
                if self._lost_at is None:
                    self._lost_at = self.last_ok
                self.stops.on_disconnect(self.last_ok)
                self.params.reset()
                await self.source.close()
                self._broadcast()
                await asyncio.sleep(5)

    async def poll_once(self) -> None:
        now = time.time()
        full = now - self._last_full >= self.full_poll_seconds
        tags = self.tags if full else self.fast_tags
        values = await asyncio.wait_for(self.source.read(tags), self.read_timeout)
        if full:
            self._last_full = now
        self._apply(now, values)
        if full:
            try:
                self.params.on_full_read(now, values)
            except Exception:  # histórico de parâmetros nunca derruba a leitura
                log.exception("falha ao registrar alteração de parâmetros")

    def _apply(self, now: float, values: dict[str, Any]) -> None:
        prev_count = to_number(self.values.get("ProductionCount"))
        self.values.update(values)
        self.connected = True
        self.last_ok = now
        self.reads += 1

        count = to_number(self.values.get("ProductionCount"))
        if prev_count is not None and count is not None and count != prev_count:
            self.last_count_change = now
        if count is not None:
            step = count - prev_count if prev_count is not None else 0.0
            # mesmas regras do histórico: ignora contador zerado, salto vindo de 0 e salto falso
            if 0 < step <= Storage.MAX_STEP and prev_count != 0:
                try:
                    cav = max(1, int(self.cavities()))
                except Exception:  # cadastro indisponível: conta 1 peça por ciclo
                    log.exception("não deu para ler as cavidades do molde")
                    cav = 1
                self.piece_count += step * cav
                if self.on_pieces:
                    try:
                        self.on_pieces(step * cav)
                    except Exception:  # ordem nunca derruba a leitura
                        log.exception("não deu para somar as peças na ordem")
            values = {**values, PIECE_TAG: self.piece_count}
            self.values[PIECE_TAG] = self.piece_count

        history = {t: to_number(values[t]) for t in HISTORY_TAGS if t in values}
        if history:
            self.storage.add_samples(now, history)

        active = {t for t in values if t.startswith(ALARM_PREFIX) and (to_number(values[t]) or 0) != 0}
        checked = {t for t in values if t.startswith(ALARM_PREFIX)}
        new = active - self.active_alarms
        for tag in new:
            self.storage.open_alarm(tag, now)
        for tag in (self.active_alarms & checked) - active:
            self.storage.close_alarm(tag, now)
        self.active_alarms = (self.active_alarms - checked) | active
        if new and self.on_alarms:
            try:
                self.on_alarms(new, now)
            except Exception:  # aviso nunca derruba a leitura
                log.exception("não deu para avisar o alarme")

        cycled = prev_count is not None and count is not None and count > prev_count
        off = to_number(self.values.get("DeviceOnOff"))
        try:
            self.stops.on_read(now, cycled, off == 0, [alarm_label(t) for t in sorted(self.active_alarms)])
        except Exception:  # paradas nunca derrubam a leitura
            log.exception("falha ao registrar parada")

        if now - self._last_prune > 3600:
            self.storage.prune(now - self.retention_days * 86400)
            self._last_prune = now
        self._broadcast()

    # ---- estado derivado ------------------------------------------------
    @property
    def stale(self) -> bool:
        """Conectado, mas sem leitura nova há tempo demais (a leitura travou)."""
        limit = max(30.0, 4 * self.poll_seconds, self.read_timeout + self.poll_seconds + 5)
        return self.last_ok is not None and time.time() - self.last_ok > limit

    @property
    def online(self) -> bool:
        return self.connected and not self.stale

    @property
    def current_alarms(self) -> set[str]:
        """Alarmes ligados agora. Sem comunicação não dá para saber: vazio (`active_alarms` guarda os
        da última leitura, para não virarem alarme novo quando a máquina voltar)."""
        return self.active_alarms if self.online else set()

    @property
    def last_seen(self) -> float | None:
        """Última leitura da máquina, mesmo que tenha sido antes de o servidor reiniciar."""
        return self.last_ok or self.storage.last_sample_ts()

    def machine_state(self) -> str:
        if not self.online:
            return "offline"
        if self.active_alarms:
            return "alarme"
        cycle = to_number(self.values.get("CycleMonitor")) or 0
        window = max(3 * cycle, 120)
        if self.last_count_change and time.time() - self.last_count_change <= window:
            return "produzindo"
        return "parada"

    def status(self) -> dict:
        return {
            "connected": self.online,
            "state": self.machine_state(),
            "last_ok": self.last_ok,
            "last_error": self.last_error,
            "tag_count": len(self.tags),
            "reads": self.reads,
            "active_alarms": sorted(self.current_alarms),
            "server_time": time.time(),
        }

    def live(self) -> dict:
        known = set(self.values)
        return {
            "status": self.status(),
            "values": {t: self.values[t] for t in HISTORY_TAGS if t in known},
        }

    def _broadcast(self) -> None:
        self.notify(self.live())

    def notify(self, payload: dict) -> None:
        """Coloca `payload` na fila de cada assinante (descarta o mais antigo se estiver cheia)."""
        for q in list(self._subscribers):
            if q.full():
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            q.put_nowait(payload)
