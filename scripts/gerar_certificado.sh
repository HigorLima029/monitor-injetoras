#!/usr/bin/env bash
# Certificado próprio para o HTTPS do Monitor (fase de teste, rede interna / ZeroTier).
#
# Uso: scripts/gerar_certificado.sh [--forcar] [IP ...]
#   Gera data/tls/cert.pem e data/tls/key.pem (pasta em TLS_DIR, se definida), válido para
#   localhost, 127.0.0.1 e cada IP informado. Não sobrescreve sem --forcar.
#   O navegador avisa que o certificado não é de uma autoridade: aceite uma vez por aparelho.
set -euo pipefail
cd "$(dirname "$0")/.."

forcar=0
ips=()
for arg in "$@"; do
  case "$arg" in
    --forcar) forcar=1 ;;
    *)
      # só IPv4 ou IPv6 simples: nada de espaço, ponto e vírgula ou outra coisa no openssl
      if [[ ! "$arg" =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}$ && ! "$arg" =~ ^[0-9a-fA-F:]+$ ]]; then
        echo "IP inválido: $arg" >&2
        exit 2
      fi
      ips+=("$arg") ;;
  esac
done

dir="${TLS_DIR:-data/tls}"
cert="$dir/cert.pem"
key="$dir/key.pem"
if [ -e "$cert" ] && [ "$forcar" -ne 1 ]; then
  echo "Já existe $cert. Para gerar outro, use --forcar." >&2
  exit 1
fi

san="DNS:localhost,IP:127.0.0.1"
for ip in "${ips[@]}"; do
  [ "$ip" = "127.0.0.1" ] || san="$san,IP:$ip"
done

mkdir -p "$dir"
umask 077
tmpkey="$(mktemp "$dir/.key.XXXXXX")"
tmpcert="$(mktemp "$dir/.cert.XXXXXX")"
trap 'rm -f "$tmpkey" "$tmpcert"' EXIT
# MSYS_NO_PATHCONV: no Git Bash do Windows o "/CN=..." viraria um caminho de pasta
MSYS_NO_PATHCONV=1 openssl req -x509 -newkey rsa:2048 -nodes -days 825 -subj "/CN=monitor-injetoras" \
  -addext "subjectAltName=$san" -keyout "$tmpkey" -out "$tmpcert" 2>/dev/null
chmod 600 "$tmpkey"
chmod 644 "$tmpcert"
mv "$tmpkey" "$key"
mv "$tmpcert" "$cert"
trap - EXIT
echo "Certificado gerado em $cert (válido para: ${san//,/, })"
