"""Quem pode ver e fazer o quê, por perfil (`mae`, `tecnico`, `cliente`).

Regras num lugar só, para as rotas HTTP e os WebSockets decidirem igual:
- conta mãe e técnico veem todas as máquinas (inclusive as em preparação, sem cliente) e os
  dados de conexão (IP, portas, AMS Net ID, notas; nunca as senhas);
- cliente vê só as máquinas do próprio cliente, sem os dados de conexão;
- controlar a tela: nunca o cliente; máquina vinculada a um cliente só com a autorização dele.
"""
from __future__ import annotations

from .accounts import Grant, User
from .machines import Machine

STAFF = ("mae", "tecnico")
CLIENTE_SO_VE = "Cliente só visualiza a tela."
PRECISA_AUTORIZACAO = "Precisa da autorização do cliente."


def can_view(user: User, machine: Machine) -> bool:
    if user.role in STAFF:
        return True
    if user.role == "cliente":
        return user.client_id is not None and machine.client_id == user.client_id
    return False


def sees_connection(user: User) -> bool:
    return user.role in STAFF


def control_problem(user: User, machine: Machine, grant: Grant | None) -> str | None:
    """Por que o usuário não pode assumir o controle da tela (None = pode)."""
    if user.role not in STAFF:
        return CLIENTE_SO_VE
    if machine.client_id is not None and grant is None:
        return PRECISA_AUTORIZACAO
    return None


def machine_view(user: User, machine: Machine, status: dict, client_name: str, *,
                 as_client: bool = False) -> dict:
    """A máquina como o usuário pode vê-la (`as_client`: "ver como o cliente")."""
    if as_client or not sees_connection(user):
        return {
            "id": machine.id,
            "name": machine.name,
            "kind": machine.kind,
            "profile": machine.profile,
            "client_id": machine.client_id,
            "client_name": client_name,
            "status": status,
            "vnc": machine.effective_vnc_enabled and machine.kind != "demo",
        }
    return {**machine.public(), "client_name": client_name, "status": status}


# ---- textos sem dados de conexão (cliente e "ver como o cliente") ------------------
SEM_CONEXAO = "Sem conexão com a máquina."
TELA_INDISPONIVEL = "Tela indisponível no momento."
EM_ATENDIMENTO = "Técnico em atendimento"


def hides_connection(user: User, as_client: bool = False) -> bool:
    return as_client or not sees_connection(user)


def collector_status(status: dict, hide: bool) -> dict:
    """`Collector.status()` para o usuário: o erro da conexão traz IP e porta da máquina."""
    if not hide or not status.get("last_error"):
        return status
    return {**status, "last_error": SEM_CONEXAO}


def live_payload(payload: dict, hide: bool) -> dict:
    """Mensagem do coletor (`live()`, `/values`): o mesmo, com o status filtrado."""
    if not hide or "status" not in payload:
        return payload
    return {**payload, "status": collector_status(payload["status"], True)}


def vnc_status(status: dict, hide: bool) -> dict:
    """`VncHub.status()` (+ `bridge`) para o usuário: sem erros do painel/ponte (IP, porta,
    ferramentas do servidor), sem o IP de quem opera e sem o registro."""
    if not hide:
        return status
    out = dict(status)
    panel = dict(out.get("panel") or {})
    if panel.get("error"):
        panel["error"] = TELA_INDISPONIVEL
    out["panel"] = panel
    if out.get("bridge"):
        b = dict(out["bridge"])
        if b.get("error"):
            b["error"] = TELA_INDISPONIVEL
        out["bridge"] = b
    if out.get("controller"):
        c = {k: v for k, v in out["controller"].items() if k != "peer"}
        c["label"] = EM_ATENDIMENTO
        out["controller"] = c
    out.pop("events", None)
    return out


# ---- módulos por cliente -------------------------------------------------------------
def client_modules(accounts, client_id: int | None) -> tuple[str, ...]:
    """O que o cliente pode usar além da base. Máquina sem cliente (em preparação): tudo."""
    from .modules import ALL
    if client_id is None or accounts is None:
        return ALL
    c = accounts.get_client(client_id)
    return c.modules if c else ()


def user_modules(accounts, user: User) -> tuple[str, ...]:
    """Equipe tem todos; o usuário do cliente, os do cliente dele."""
    from .modules import ALL
    if user.role in STAFF:
        return ALL
    if user.client_id is None:
        return ()
    return client_modules(accounts, user.client_id)
