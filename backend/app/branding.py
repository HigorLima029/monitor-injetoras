"""Aparência por cliente: duas cores e um logo.

- cor principal: botões e destaques (no padrão, o laranja Chen Hsong);
- cor do menu: fundo do menu lateral (no padrão, preto);
- logo: PNG ou JPG pequeno, guardado em `imagens_dir` como `cliente-<id>.<ext>`. A tela já reduz a
  imagem antes de enviar; aqui só se confere o tipo pelos bytes e o tamanho. SVG não entra (pode
  levar script).
"""
from __future__ import annotations

import re
from pathlib import Path

from .config import settings

LOGO_TYPES = {"image/png": "png", "image/jpeg": "jpg"}
LOGO_MAGIC = {"png": b"\x89PNG\r\n\x1a\n", "jpg": b"\xff\xd8\xff"}
LOGO_MEDIA = {"png": "image/png", "jpg": "image/jpeg"}
MAX_LOGO_BYTES = 512 * 1024
COR_INVALIDA = "Cor inválida: use o formato #RRGGBB."

_HEX = re.compile(r"#?([0-9a-fA-F]{6})")


def normalize_color(value: str | None) -> str | None:
    """'#FF6A13' ou 'ff6a13' → '#ff6a13'; vazio → None (padrão). Qualquer outra coisa: ValueError."""
    if value is None or not str(value).strip():
        return None
    m = _HEX.fullmatch(str(value).strip())
    if not m:
        raise ValueError(COR_INVALIDA)
    return "#" + m.group(1).lower()


def folder(app) -> Path:
    fleet = getattr(app.state, "fleet", None)
    d = getattr(getattr(fleet, "settings", None), "imagens_dir", "") or settings.imagens_dir
    return Path(d or "data/imagens")


def logo_file(base: Path, client_id: int) -> Path | None:
    for ext in LOGO_MAGIC:
        f = base / f"cliente-{client_id}.{ext}"
        if f.is_file():
            return f
    return None


def logo_version(base: Path, client_id: int) -> int | None:
    f = logo_file(base, client_id)
    return f.stat().st_mtime_ns // 1_000_000 if f else None


def remove_logo(base: Path, client_id: int) -> None:
    for ext in LOGO_MAGIC:
        (base / f"cliente-{client_id}.{ext}").unlink(missing_ok=True)


def check_logo(content_type: str, data: bytes) -> str:
    """Extensão do logo, ou ValueError/OverflowError com a mensagem para a tela."""
    ext = LOGO_TYPES.get((content_type or "").split(";")[0].strip().lower())
    if ext is None or not data.startswith(LOGO_MAGIC[ext]):
        raise ValueError("Envie o logo em PNG ou JPG.")
    if len(data) > MAX_LOGO_BYTES:
        raise OverflowError("Logo grande demais (máximo 512 KB).")
    return ext


def save_logo(base: Path, client_id: int, ext: str, data: bytes) -> None:
    base.mkdir(parents=True, exist_ok=True)
    remove_logo(base, client_id)
    (base / f"cliente-{client_id}.{ext}").write_bytes(data)


def brand_out(base: Path, client) -> dict:
    return {"primary": client.primary, "menu": client.menu, "logo_v": logo_version(base, client.id)}
