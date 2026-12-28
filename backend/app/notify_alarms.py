"""Alarmes por e-mail (passo 2 das notificações).

O coletor avisa cada alarme que LIGA (`on_alarms`). Para cada pessoa que ativou o aviso, tem
e-mail e pode ver a máquina:
- o primeiro alarme abre uma espera de 2 minutos; tudo o que ligar nesse tempo vai no mesmo e-mail;
- o mesmo alarme da mesma máquina só gera outro e-mail depois de 1 hora; as vezes que ele voltou
  nesse meio-tempo são contadas e aparecem no e-mail seguinte;
- máquina simulada vai num e-mail separado, com [DEMO] no assunto;
- na hora de enviar, permissão e preferências são conferidas de novo.
Nada aqui escreve na máquina: só usa o que a coleta já leu.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from dataclasses import dataclass, field
from html import escape

from . import authz, mailer
from .tags import alarm_label

log = logging.getLogger("alarmes")

WINDOW = 120.0      # junta os alarmes deste tempo num e-mail só
COOLDOWN = 3600.0   # o mesmo alarme da mesma máquina não gera outro e-mail antes disto
FORGET = 86400.0    # memória de repetição sem uso
MAX_TRIES = 5       # tentativas de envio (uma a cada WINDOW)
MAX_LINES = 50      # alarmes listados num e-mail
STOP_TIMEOUT = 25.0  # ao desligar o servidor, tempo máximo para mandar o que estava esperando


@dataclass
class Item:
    machine_id: int
    tag: str
    ts: float
    returned: int = 0  # vezes que voltou desde o último e-mail


@dataclass
class Batch:
    due: float
    items: list[Item] = field(default_factory=list)
    tries: int = 0


@dataclass
class Seen:
    ts: float          # quando entrou num e-mail pela última vez
    returned: int = 0  # vezes que voltou depois disso


def _one_line(text: str) -> str:
    return " ".join(str(text).split())


def _count(n: int, one: str, many: str) -> str:
    return f"1 {one}" if n == 1 else f"{n} {many}"


class AlarmNotifier:
    def __init__(self, fleet, accounts, send, clock=time.time):
        self.fleet = fleet
        self.accounts = accounts
        self.send = send  # send(msg): bloqueante, roda fora do laço do servidor
        self.clock = clock
        self._batches: dict[tuple[int, bool], Batch] = {}  # (usuário, demo) -> esperando
        self._seen: dict[tuple[int, int, str], Seen] = {}  # (usuário, máquina, alarme)
        self._task: asyncio.Task | None = None

    # ---- ciclo de vida --------------------------------------------------
    def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name="alarmes-email")

    async def stop(self) -> None:
        """Manda já o que estava esperando: depois de reiniciar, esses alarmes não são mais novos."""
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        if self._batches:
            try:
                await asyncio.wait_for(self.flush_due(everything=True), STOP_TIMEOUT)
            except asyncio.TimeoutError:
                log.warning("desligando sem conseguir mandar todos os alarmes por e-mail")

    async def _run(self) -> None:
        while True:
            await asyncio.sleep(1)
            try:
                await self.flush_due()
            except Exception:
                log.exception("falha ao mandar alarmes por e-mail")

    # ---- entrada --------------------------------------------------------
    def _recipient(self, user, machine) -> str:
        """E-mail de quem deve receber os alarmes desta máquina agora ('' = não recebe)."""
        if not self.accounts.can_enter(user) or not authz.can_view(user, machine):
            return ""
        email, prefs = self.accounts.get_notify(user.id)
        if not prefs["alarms"] or (prefs["machines"] != "all" and machine.id not in prefs["machines"]):
            return ""
        return email

    def on_alarms(self, machine_id: int, tags, ts: float) -> None:
        """Alarmes que acabaram de ligar numa máquina."""
        if not mailer.configured():
            return
        machine = self.fleet.store.get(machine_id)
        if machine is None:
            return
        now = self.clock()
        for user in self.accounts.list_users():
            if not self._recipient(user, machine):
                continue
            for tag in sorted(tags):
                key = (user.id, machine_id, tag)
                seen = self._seen.get(key)
                if seen is not None and now - seen.ts < COOLDOWN:
                    seen.returned += 1
                    continue
                batch = self._batches.setdefault((user.id, machine.kind == "demo"), Batch(now + WINDOW))
                batch.items.append(Item(machine_id, tag, ts, seen.returned if seen else 0))
                self._seen[key] = Seen(now)

    # ---- saída ----------------------------------------------------------
    async def flush_due(self, everything: bool = False) -> None:
        now = self.clock()
        for key in [k for k, b in self._batches.items() if everything or b.due <= now]:
            await self._deliver(key, self._batches.pop(key))
        for key in [k for k, s in self._seen.items() if now - s.ts > FORGET]:
            del self._seen[key]

    async def _deliver(self, key: tuple[int, bool], batch: Batch) -> None:
        user_id, demo = key
        user = self.accounts.get_user(user_id)
        if user is None:
            return
        email, groups = "", []
        for mid in dict.fromkeys(i.machine_id for i in batch.items):
            machine = self.fleet.store.get(mid)
            to = self._recipient(user, machine) if machine is not None else ""
            if to:
                email = to
                groups.append((machine, [i for i in batch.items if i.machine_id == mid]))
        if not groups:
            return
        total = sum(len(items) for _, items in groups)
        what = f"{_count(total, 'alarme', 'alarmes')} ({', '.join(_one_line(m.name) for m, _ in groups)})"
        try:
            msg = self._message(user, email, groups, total, demo)
            await asyncio.to_thread(self.send, msg)
        except Exception as exc:  # um envio com problema não para os outros
            batch.tries += 1
            if batch.tries < MAX_TRIES:
                log.warning("alarme por e-mail falhou (tentativa %d): %s", batch.tries, type(exc).__name__)
                self._retry(key, batch)
                return
            log.exception("desisti de mandar alarmes por e-mail")
            for i in batch.items:  # não chegou: o próximo não conta como repetido
                self._seen.pop((user_id, i.machine_id, i.tag), None)
            reason = str(exc) if isinstance(exc, mailer.MailError) else type(exc).__name__
            self.accounts.log("alarme_email", user, detail=f"falhou para {email}: {what}: {reason}")
            return
        self.accounts.log("alarme_email", user, detail=f"enviado para {email}: {what}")

    def _retry(self, key: tuple[int, bool], batch: Batch) -> None:
        newer = self._batches.get(key)  # chegou alarme novo durante o envio: vai junto
        if newer is not None:
            batch.items += newer.items
        batch.due = self.clock() + WINDOW
        self._batches[key] = batch

    # ---- texto ----------------------------------------------------------
    def _situation(self, item: Item) -> str:
        rt = self.fleet.runtime(item.machine_id)
        c = rt.collector if rt is not None else None
        if c is None or not c.online:
            return "máquina sem comunicação agora"
        return "ainda ligado" if item.tag in c.current_alarms else "já desligou"

    def _message(self, user, email: str, groups, total: int, demo: bool):
        text, html, left = [], [], MAX_LINES
        for machine, items in groups:
            name = _one_line(machine.name)
            if user.role in authz.STAFF and machine.client_id is not None:
                client = self.accounts.get_client(machine.client_id)
                name += f" ({_one_line(client.name)})" if client else ""
            shown, left = items[:left], max(0, left - len(items))
            if not shown:
                continue
            text.append(name)
            html.append(f'<h3 style="margin:20px 0 6px">{escape(name)}</h3>'
                        '<table cellpadding="6" style="border-collapse:collapse">')
            for i in shown:
                hour = time.strftime("%d/%m %H:%M", time.localtime(i.ts))
                note = self._situation(i)
                if i.returned:
                    note += f"; voltou {_count(i.returned, 'vez', 'vezes')} desde o último e-mail"
                label = _one_line(alarm_label(i.tag))
                text.append(f"  {hour}  {label} ({note})")
                html.append(f'<tr style="border-top:1px solid #ddd"><td style="white-space:nowrap">{hour}</td>'
                            f'<td><strong>{escape(label)}</strong></td><td style="color:#666">{escape(note)}</td></tr>')
            html.append("</table>")
            text.append("")
        if total > MAX_LINES:
            more = f"E mais {total - MAX_LINES}. Veja todos na página Alarmes do CH Pulse."
            text += [more, ""]
            html.append(f"<p>{more}</p>")
        foot = ("O mesmo alarme não gera outro e-mail antes de 1 hora. "
                "Para mudar os avisos, entre no CH Pulse em Minha conta.")
        if demo:
            foot = "Dados simulados da demonstração. " + foot
        where = _one_line(groups[0][0].name) if len(groups) == 1 else f"{len(groups)} máquinas"
        if total == 1:
            what = _one_line(alarm_label(groups[0][1][0].tag))
            subject = f"{where}: {what}"
        elif len(groups) == 1:
            subject = f"{where}: {total} alarmes"
        else:
            subject = f"{total} alarmes em {where}"
        body = "".join(html)
        return mailer.build(
            email, ("[DEMO] " if demo else "") + f"CH Pulse: {subject}", "\n".join(text) + "\n" + foot,
            f'<div style="font-family:Arial,sans-serif;font-size:14px;color:#222">{body}'
            f'<p style="margin-top:24px;color:#666;font-size:12px">{foot}</p></div>')
