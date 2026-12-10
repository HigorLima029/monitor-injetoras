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
from collections import OrderedDict
from typing import AsyncIterator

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


CACHE_ITEMS = 30  # últimas falas em memória: ouvir de novo é instantâneo
_cache: OrderedDict[tuple[str, str], bytes] = OrderedDict()


def cache_get(key: tuple[str, str]) -> bytes | None:
    audio = _cache.get(key)
    if audio is not None:
        _cache.move_to_end(key)
    return audio


def cache_put(key: tuple[str, str], audio: bytes) -> None:
    if not audio:
        return
    _cache[key] = audio
    _cache.move_to_end(key)
    while len(_cache) > CACHE_ITEMS:
        _cache.popitem(last=False)


async def _edge_chunks(text: str, voice: str) -> AsyncIterator[bytes]:
    """Áudio em pedaços, conforme a Microsoft gera (o 1º chega em menos de 1 s)."""
    try:
        import edge_tts
    except ImportError:
        raise TTSError("pacote edge-tts não instalado")
    try:
        comm = edge_tts.Communicate(text, voice or EDGE_VOICE, rate="+8%")
        async for chunk in comm.stream():
            if chunk.get("type") == "audio" and chunk.get("data"):
                yield chunk["data"]
    except TTSError:
        raise
    except Exception as exc:  # rede, serviço fora do ar, voz inexistente
        raise TTSError(f"edge: {type(exc).__name__}: {exc}")


async def stream(text: str, order: str, voice: str = "", openai_key: str = "",
                 transport: httpx.AsyncBaseTransport | None = None) -> tuple[AsyncIterator[bytes], str]:
    """Como synthesize, mas começa a devolver áudio assim que o 1º pedaço existe.

    Só troca de provedor ANTES do 1º pedaço; depois disso o áudio já está tocando.
    """
    clean = for_speech(text)
    if not clean:
        raise TTSError("texto vazio")
    key = (voice or EDGE_VOICE, clean)
    cached = cache_get(key)
    if cached is not None:
        async def once():
            yield cached
        return once(), "cache"
    names = [p.strip().lower() for p in (order or "").split(",") if p.strip()]
    errors = []
    for name in names:
        if name == "edge":
            gen = _edge_chunks(clean, voice)
            try:
                first = await gen.__anext__()
            except StopAsyncIteration:
                errors.append("edge: sem áudio")
                continue
            except TTSError as exc:
                log.warning("voz edge falhou: %s", exc)
                errors.append(str(exc))
                continue

            async def rest(first=first, gen=gen):
                parts = [first]
                yield first
                try:
                    async for c in gen:
                        parts.append(c)
                        yield c
                except TTSError as exc:  # caiu no meio: o que já tocou fica
                    log.warning("voz edge caiu no meio: %s", exc)
                    return
                cache_put(key, b"".join(parts))
            return rest(), "edge"
        try:
            if name == "openai":
                audio = await _openai(clean, openai_key, transport)
            else:
                errors.append(f"{name}: provedor desconhecido")
                continue
        except TTSError as exc:
            log.warning("voz %s falhou: %s", name, exc)
            errors.append(str(exc))
            continue
        cache_put(key, audio)

        async def whole(audio=audio):
            yield audio
        return whole(), name
    raise TTSError(" / ".join(errors) or "nenhum provedor de voz configurado (IA_TTS)")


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
