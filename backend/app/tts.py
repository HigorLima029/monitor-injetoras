"""Voz da Senhora Chen (texto -> áudio), mais natural que a voz robótica do navegador.

Provedores, na ordem de IA_TTS (o primeiro que funcionar ganha):
- edge: vozes neurais da Microsoft (as do "Ler em voz alta" do Edge) pelo pacote edge-tts. Grátis e
  sem chave, mas usa um serviço não oficial: pode mudar ou sair do ar sem aviso. Bom para o teste.
- openai: /audio/speech da OpenAI (pago, precisa de crédito na conta).
Se nenhum funcionar, a tela cai na voz do navegador.
"""
from __future__ import annotations

import logging
import re

import httpx

log = logging.getLogger("voz")

MAX_TTS_CHARS = 1500
EDGE_VOICE = "pt-BR-FranciscaNeural"
OPENAI_TTS_MODEL = "gpt-4o-mini-tts"
OPENAI_TTS_VOICE = "nova"
OPENAI_TTS_INSTRUCTIONS = ("Fale em português do Brasil, com tom simpático, calmo e profissional, como uma "
                           "especialista técnica explicando para um operador de fábrica.")


class TTSError(Exception):
    pass


def for_speech(text: str) -> str:
    """Tira marcação e lê siglas do jeito certo."""
    text = re.sub(r"[*_`#>|]", "", text)
    text = re.sub(r"^\s*[-•]\s+", "", text, flags=re.M)
    text = re.sub(r"\bOEE\b", "O E E", text)
    text = re.sub(r"\bIHM\b", "I H M", text)
    text = re.sub(r"\bp\.\s*(\d)", r"página \1", text)
    text = re.sub(r"\s*\n+\s*", ". ", text)
    return re.sub(r"\.\s*\.", ".", text).strip()[:MAX_TTS_CHARS]


async def _edge(text: str, voice: str) -> bytes:
    try:
        import edge_tts
    except ImportError:
        raise TTSError("pacote edge-tts não instalado")
    audio = bytearray()
    try:
        comm = edge_tts.Communicate(text, voice or EDGE_VOICE, rate="+8%")
        async for chunk in comm.stream():
            if chunk.get("type") == "audio":
                audio += chunk["data"]
    except Exception as exc:  # rede, serviço fora do ar, voz inexistente
        raise TTSError(f"edge: {type(exc).__name__}: {exc}")
    if not audio:
        raise TTSError("edge: sem áudio")
    return bytes(audio)


async def _openai(text: str, api_key: str, transport: httpx.AsyncBaseTransport | None) -> bytes:
    if not api_key:
        raise TTSError("openai: sem chave")
    body = {"model": OPENAI_TTS_MODEL, "voice": OPENAI_TTS_VOICE, "input": text,
            "instructions": OPENAI_TTS_INSTRUCTIONS, "response_format": "mp3"}
    try:
        async with httpx.AsyncClient(timeout=30, transport=transport) as client:
            r = await client.post("https://api.openai.com/v1/audio/speech", json=body,
                                  headers={"Authorization": f"Bearer {api_key}"})
    except httpx.HTTPError as exc:
        raise TTSError(f"openai: {type(exc).__name__}")
    if r.status_code >= 400:
        raise TTSError(f"openai: erro {r.status_code}: {r.text[:300]}")
    return r.content


async def synthesize(text: str, order: str, voice: str = "", openai_key: str = "",
                     transport: httpx.AsyncBaseTransport | None = None) -> tuple[bytes, str]:
    """Devolve (mp3, provedor). TTSError se nenhum provedor conseguir."""
    clean = for_speech(text)
    if not clean:
        raise TTSError("texto vazio")
    errors = []
    for name in [p.strip().lower() for p in (order or "").split(",") if p.strip()]:
        try:
            if name == "edge":
                return await _edge(clean, voice), name
            if name == "openai":
                return await _openai(clean, openai_key, transport), name
            errors.append(f"{name}: provedor desconhecido")
        except TTSError as exc:
            log.warning("voz %s falhou: %s", name, exc)
            errors.append(str(exc))
    raise TTSError(" / ".join(errors) or "nenhum provedor de voz configurado (IA_TTS)")
