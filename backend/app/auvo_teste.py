"""Teste de conexão com o Auvo: faz login, puxa algumas tarefas e mostra quais campos vêm.

Uso (na pasta backend):  .venv/bin/python -m app.auvo_teste [dias]
Não imprime a chave nem o token.
"""
from __future__ import annotations

import sys
from datetime import date, timedelta

from .auvo import AuvoClient, AuvoError
from .config import settings

# Colunas marcadas em amarelo no relatório -> campo da API (a confirmar neste teste)
AMARELAS = {
    "Data cadastro tarefa": "creationDate",
    "Data": "taskDate",
    "Tipo da tarefa": "taskTypeDescription",
    "Responsavel": "userToName",
    "Cliente": "customerId",
    "Orientacao": "orientation",
}
PISTAS = ("report", "relat", "pend", "observ", "note", "descr", "customer")


def _curto(v, n=80) -> str:
    s = " ".join(str(v).split())
    return s if len(s) <= n else s[:n] + "…"


def main() -> int:
    dias = int(sys.argv[1]) if len(sys.argv) > 1 else 7
    fim = date.today()
    ini = fim - timedelta(days=dias)
    try:
        cli = AuvoClient(settings.auvo_api_key, settings.auvo_api_token, settings.auvo_base_url)
        cli.login()
        print("1) Login OK")
        tarefas, total = cli.list_tasks(ini.isoformat(), fim.isoformat(), page_size=5)
        print(f"2) Tarefas de {ini:%d/%m} a {fim:%d/%m}: {total} no total (mostrando {len(tarefas)})")
        if not tarefas:
            return 0
        chaves_lista = sorted(tarefas[0].keys())
        print("\n3) Campos que vêm na LISTA:\n   " + ", ".join(chaves_lista))

        detalhe = cli.get_task(tarefas[0].get("taskID") or tarefas[0].get("id"))
        extras = sorted(set(detalhe) - set(chaves_lista))
        print("\n4) Campos a mais no DETALHE de uma tarefa:\n   " + (", ".join(extras) or "(nenhum)"))

        todas = set(chaves_lista) | set(detalhe)
        pistas = sorted(k for k in todas if any(p in k.lower() for p in PISTAS))
        print("\n5) Possíveis Relato/Pendências/Cliente:\n   " + (", ".join(pistas) or "(nenhum)"))

        print("\n6) Colunas amarelas nas tarefas:")
        for t in tarefas:
            full = {**t, **(detalhe if t is tarefas[0] else {})}
            linha = [f"{col}={_curto(full.get(campo, '—'), 40)}" for col, campo in AMARELAS.items()]
            print("   - " + " | ".join(linha))
            for k in pistas:
                if full.get(k) not in (None, "", []):
                    print(f"       {k}: {_curto(full[k])}")
        return 0
    except AuvoError as e:
        print(f"Erro: {e}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
