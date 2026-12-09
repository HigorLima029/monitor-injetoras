#!/usr/bin/env bash
# Instala o que falta, compila o painel e sobe o monitor em https://localhost:8000
# (certificado próprio em data/tls: o navegador pede para aceitar uma vez por aparelho)
set -euo pipefail
cd "$(dirname "$0")"

[ -f .env ] || cp .env.example .env

if [ ! -d backend/.venv ]; then
  python3 -m venv backend/.venv
  backend/.venv/bin/pip install -q -r backend/requirements.txt
fi

if [ ! -f frontend/dist/index.html ]; then
  (cd frontend && npm install && npm run build)
fi

if [ "${1:-}" = "--demo" ]; then
  # Demo isolada: cadastro e histórico próprios, nunca toca no data/monitor_config.db real.
  # Na subida o cadastro vazio vira a máquina "demo" e o histórico de data/demo.db é copiado
  # para data/demo_machines/<id>.db, que é onde ela lê.
  export SIMULATE=1 DB_PATH=data/demo.db CONFIG_DB_PATH=data/demo_config.db MACHINES_DIR=data/demo_machines
  rm -rf data/demo.db data/demo_config.db data/demo_machines
  mkdir -p data
  (cd backend && .venv/bin/python -m app.demo_seed)
fi

# HTTPS: sem certificado, gera um próprio válido para os IPs desta máquina
if [ ! -f data/tls/cert.pem ]; then
  # shellcheck disable=SC2046
  scripts/gerar_certificado.sh $(hostname -I 2>/dev/null | tr ' ' '\n' | grep -E '^[0-9.]+$' || true)
fi

# Sem conta mãe ninguém entra: avisa como criar (a demo cria a dela e mostra acima)
if ! (cd backend && .venv/bin/python -m app.admin tem-mae); then
  echo
  echo "Ainda não existe conta mãe. Para criar (pede a senha e o código do autenticador):"
  echo "  cd backend && .venv/bin/python -m app.admin criar-mae --usuario SEU_LOGIN --nome \"SEU NOME\""
  echo
fi

ROOT="$(pwd)"
# o .env vale também aqui (o Python lê sozinho; o uvicorn não)
if [ -z "${FORWARDED_ALLOW_IPS:-}" ] && [ -f .env ]; then
  FORWARDED_ALLOW_IPS="$( (grep -E '^FORWARDED_ALLOW_IPS=' .env || true) | tail -1 | cut -d= -f2- | tr -d '"[:space:]')"
fi
cd backend
# --forwarded-allow-ips: só confia no IP real (X-Forwarded-For) quando o pedido vem de um
# proxy desta máquina (ex.: Cloudflare Tunnel em 127.0.0.1); assim o bloqueio de login
# conta tentativas por quem tenta de verdade, não pelo IP do túnel.
exec .venv/bin/uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-8000}" \
  --ssl-certfile "$ROOT/data/tls/cert.pem" --ssl-keyfile "$ROOT/data/tls/key.pem" \
  --proxy-headers --forwarded-allow-ips "${FORWARDED_ALLOW_IPS:-127.0.0.1}"
