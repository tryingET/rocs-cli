"""Unicode 15.0 lexical and path semantics, independent of the host UCD."""

import base64
import json
import unicodedata
import zlib
from bisect import bisect_right
from typing import Literal

from rocs_cli._unicode15_data import ASSIGNED15, CASEFOLD15, LETTER_NUMBER15

UNICODE_VERSION = "15.0.0"


def _unpack(data: str) -> bytes:
    return zlib.decompress(base64.b64decode(data))


def _boundaries(data: str) -> tuple[int, ...]:
    # Inclusive ranges -> sorted half-open boundaries. Odd insertion indices are inside.
    return tuple(
        edge for start, end in json.loads(_unpack(data)) for edge in (int(start), int(end) + 1)
    )


_ASSIGNED = _boundaries(ASSIGNED15)
_LETTER_NUMBER = _boundaries(LETTER_NUMBER15)
_CASEFOLD = {int(key, 16): value for key, value in json.loads(_unpack(CASEFOLD15)).items()}


def normalize(form: Literal["NFC", "NFKC"], text: str) -> str:
    """Use UAX #15 normalization stability only on already assigned scalars.

    A later assignment may introduce a combining mark or decomposition.
    Keep the original scalar, and never reorder or compose across it.
    """
    if text.isascii():
        return text
    parts = []
    start = 0
    for index, character in enumerate(text):
        if bisect_right(_ASSIGNED, ord(character)) % 2 == 0:
            parts.append(unicodedata.normalize(form, text[start:index]))
            parts.append(character)
            start = index + 1
    parts.append(unicodedata.normalize(form, text[start:]))
    return "".join(parts)


def normalize_lexical(value: str) -> str:
    folded = normalize("NFKC", value).translate(_CASEFOLD)
    return " ".join(folded.split())


def tokens(value: str) -> list[str]:
    """Split into Letter/Number runs, keeping repetitions for phrase matching."""
    result: list[str] = []
    current: list[str] = []
    for character in normalize_lexical(value):
        if bisect_right(_LETTER_NUMBER, ord(character)) % 2:
            current.append(character)
        elif current:
            result.append("".join(current))
            current.clear()
    if current:
        result.append("".join(current))
    return result
