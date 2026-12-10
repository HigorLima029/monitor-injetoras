"""Comando de administração: cria e recupera a conta mãe (super-admin).

Uso: python -m app.admin criar-mae --usuario LOGIN --nome NOME
     python -m app.admin resetar-senha --usuario LOGIN
     python -m app.admin resetar-2fa --usuario LOGIN

A senha é sempre pedida no terminal (nunca por argumento de linha de comando)
e nunca é impressa.
"""
from __future__ import annotations

import argparse
import getpass as _getpass
import sys
import time

from .accounts import AccountStore
from .config import settings
from .security import new_totp_secret, otpauth_uri, password_problem, verify_totp


def _ask_password(getpass, role: str, out) -> str | None:
    pw = getpass("Senha: ")
    if pw != getpass("Repita a senha: "):
        print("As senhas não conferem.", file=out)
        return None
    problem = password_problem(pw, role)
    if problem:
        print(problem, file=out)
        return None
    return pw


def _print_qr(uri: str, out) -> None:
    """QR code no próprio terminal: o app autenticador cadastra a conta pela câmera."""
    try:
        import segno
    except ImportError:  # sem o pacote: fica só o segredo para digitar
        print("(Para ver o QR code aqui: backend/.venv/bin/pip install segno)", file=out)
        return
    print("Escaneie o QR code com o app (adicionar conta > ler QR code):", file=out)
    segno.make(uri, error="m").terminal(out=out, compact=True)


def _confirm_totp(username: str, ask, out) -> str | None:
    """Mostra um segredo novo e só o devolve se o usuário provar que o cadastrou."""
    secret = new_totp_secret()
    print("Cadastre no app autenticador do celular (Google Authenticator, "
          "Microsoft Authenticator...).", file=out)
    uri = otpauth_uri(secret, username)
    _print_qr(uri, out)
    print("Se a câmera não ler, adicione a conta à mão com este segredo:", file=out)
    print(f"Segredo: {secret}", file=out)
    print(f"Endereço otpauth: {uri}", file=out)
    code = (ask("Digite o código de 6 dígitos mostrado no app: ") or "").strip()
    if not verify_totp(secret, code, time.time()):
        print("Código incorreto. Nada foi gravado.", file=out)
        return None
    return secret


def main(argv: list[str], *, getpass=_getpass.getpass, out=sys.stdout,
         store: AccountStore | None = None, ask=input) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.admin")
    sub = parser.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("criar-mae", help="cria a conta mãe (só uma)")
    c.add_argument("--usuario", required=True)
    c.add_argument("--nome", required=True)
    for name, text in (("resetar-senha", "define uma nova senha e derruba as sessões"),
                       ("resetar-2fa", "gera um novo segredo do autenticador")):
        s = sub.add_parser(name, help=text)
        s.add_argument("--usuario", required=True)
    sub.add_parser("tem-mae", help="sai com 0 se já existe conta mãe, 1 se não (usado pelo run.sh)")
    args = parser.parse_args(argv)

    own = store is None
    store = store or AccountStore(settings.config_db_path)
    try:
        return _run(args, store, getpass, out, ask)
    except ValueError as e:
        print(str(e), file=out)
        return 1
    except (KeyboardInterrupt, EOFError):
        print("\nCancelado.", file=out)
        return 1
    finally:
        if own:
            store.close()


def _run(args, store: AccountStore, getpass, out, ask) -> int:
    if args.cmd == "tem-mae":
        return 0 if any(u.role == "mae" for u in store.list_users()) else 1
    if args.cmd == "criar-mae":
        login = args.usuario.strip().lower()
        if not login:
            print("Informe o login.", file=out)
            return 1
        if not args.nome.strip():
            print("Informe o nome.", file=out)
            return 1
        if any(u.role == "mae" for u in store.list_users()):
            print("Já existe uma conta mãe. Use resetar-senha ou resetar-2fa.", file=out)
            return 1
        if store.get_by_username(login):
            print("Esse login já existe.", file=out)
            return 1
        pw = _ask_password(getpass, "mae", out)
        if pw is None:
            return 1
        secret = _confirm_totp(login, ask, out)
        if secret is None:
            return 1
        user = store.add_user(login, args.nome, "mae", pw, totp_secret=secret)  # atômico
        print(f"Conta mãe '{user.username}' criada.", file=out)
        return 0

    user = store.get_by_username(args.usuario)
    if user is None:
        print(f"Usuário '{args.usuario}' não encontrado.", file=out)
        return 1
    if args.cmd == "resetar-senha":
        pw = _ask_password(getpass, user.role, out)
        if pw is None:
            return 1
        store.set_password(user.id, pw)
        store.delete_user_sessions(user.id)
        print("Senha alterada; as sessões abertas foram encerradas.", file=out)
        return 0
    secret = _confirm_totp(user.username, ask, out)  # resetar-2fa
    if secret is None:
        return 1
    store.set_totp(user.id, secret)
    store.delete_user_sessions(user.id)
    print("Autenticador atualizado; as sessões abertas foram encerradas.", file=out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
