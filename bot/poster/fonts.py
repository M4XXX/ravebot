"""Poster fonts: the shipped OFL fonts, admin uploads and per-character fallback.

A FontLibrary is immutable after construction. Characters the chosen font lacks
are drawn with the first fallback font (Noto Sans, Noto Sans Symbols 2, Noto Sans
JP) that has them; emoji usually stay missing.
"""
import functools
import hashlib
import io
import tempfile
import unicodedata
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from fontTools.ttLib import TTFont
from PIL import ImageFont

FONT_DIR = Path(__file__).resolve().parent / "fonts"
DEFAULT_FONT = "michroma"
BUILTIN_IDS = ("michroma", "orbitron", "audiowide", "russo_one")
FALLBACK_IDS = ("noto_sans", "noto_sans_symbols2", "noto_sans_jp")

type FontCache = dict[tuple[str, int], ImageFont.FreeTypeFont]


@dataclass(frozen=True)
class _Font:
    path: str  # FreeType reads the file itself: no copy of the font per size
    cmap: frozenset[int]
    digest: str


@functools.cache
def _builtin(font_id: str) -> _Font:
    """A shipped font; its character set is read once and never changes."""
    path = FONT_DIR / f"{font_id}.ttf"
    data = path.read_bytes()
    cmap = _cmap(data)
    if cmap is None:
        raise RuntimeError(f"Shipped font {font_id} cannot be read")
    return _Font(str(path), cmap, hashlib.sha256(data).hexdigest())


def _cmap(data: bytes) -> frozenset[int] | None:
    """The code points a font maps, or None when it is not a usable font."""
    try:
        font = TTFont(io.BytesIO(data), lazy=True)
        cmap = font.getBestCmap()
        ImageFont.truetype(io.BytesIO(data), 12)
    except Exception:
        return None
    return frozenset(cmap) if cmap else None


def check_font(data: bytes) -> bool:
    """True when the bytes are a usable font: FreeType loads it, fontTools reads its
    character map and a test string renders."""
    if _cmap(data) is None:
        return False
    try:
        font = ImageFont.truetype(io.BytesIO(data), 40)
        return font.getmask("DJ Ag 12").getbbox() is not None
    except Exception:
        return False


def _joins_previous(char: str) -> bool:
    """Marks, joiners and variation selectors stay with the character before them."""
    return unicodedata.category(char) in ("Mn", "Me", "Cf") or "\ufe00" <= char <= "\ufe0f"


class FontLibrary:
    """Shipped fonts plus valid uploads.

    Uploads are written once to a private temporary folder that is removed with
    the library, so every size loads from a file instead of copying the bytes.
    """

    def __init__(self, uploads: Mapping[str, bytes] | None = None) -> None:
        fonts: dict[str, _Font] = {
            font_id: _builtin(font_id) for font_id in (*BUILTIN_IDS, *FALLBACK_IDS)
        }
        upload_ids = []
        self._folder: tempfile.TemporaryDirectory[str] | None = None
        for font_id, data in sorted((uploads or {}).items()):
            if font_id in fonts:
                continue  # a shipped font cannot be replaced
            cmap = _cmap(data)
            if cmap is None:
                continue
            if self._folder is None:
                self._folder = tempfile.TemporaryDirectory(prefix="ravebot-fonts-")
            path = Path(self._folder.name) / f"upload-{len(upload_ids)}.font"
            path.write_bytes(data)
            fonts[font_id] = _Font(str(path), cmap, hashlib.sha256(data).hexdigest())
            upload_ids.append(font_id)
        self._fonts = fonts
        self._ids = (*BUILTIN_IDS, *upload_ids)

    def ids(self) -> list[str]:
        """Selectable fonts: the shipped ones first, then valid uploads by id."""
        return list(self._ids)

    def resolve(self, font_id: str) -> str:
        """The id actually used: an unknown or fallback-only id becomes the default."""
        return font_id if font_id in self._ids else DEFAULT_FONT

    def digest(self, font_id: str) -> str:
        return self._fonts[self.resolve(font_id)].digest

    def fallback_digest(self) -> str:
        return hashlib.sha256(
            "".join(self._fonts[f].digest for f in FALLBACK_IDS).encode()
        ).hexdigest()

    def runs(
        self, text: str, font_id: str, size: int
    ) -> list[tuple[str, ImageFont.FreeTypeFont]]:
        """Split text into runs that each use one font able to draw them."""
        return self.cached_runs(text, font_id, size, {})

    def cached_runs(
        self, text: str, font_id: str, size: int, cache: FontCache
    ) -> list[tuple[str, ImageFont.FreeTypeFont]]:
        """runs() with a caller-owned cache of loaded fonts (one per render)."""
        primary = self.resolve(font_id)
        order = (primary, *FALLBACK_IDS)
        pieces: list[tuple[str, str]] = []
        for char in text:
            if pieces and _joins_previous(char):
                pieces[-1] = (pieces[-1][0] + char, pieces[-1][1])
                continue
            code = ord(char)
            chosen = next((f for f in order if code in self._fonts[f].cmap), primary)
            if char.isspace() and pieces:
                chosen = pieces[-1][1]  # keep spaces in the current run
            if pieces and pieces[-1][1] == chosen:
                pieces[-1] = (pieces[-1][0] + char, chosen)
            else:
                pieces.append((char, chosen))
        load = self._loader(cache)
        return [(chunk, load(chosen, size)) for chunk, chosen in pieces]

    def _loader(self, cache: FontCache) -> Callable[[str, int], ImageFont.FreeTypeFont]:
        def load(font_id: str, size: int) -> ImageFont.FreeTypeFont:
            key = (font_id, size)
            if key not in cache:
                cache[key] = ImageFont.truetype(
                    self._fonts[font_id].path,
                    size,
                    layout_engine=ImageFont.Layout.BASIC,
                )
            return cache[key]

        return load
