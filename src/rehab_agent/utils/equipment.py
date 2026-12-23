"""Equipment labels shared by card reuse and prescription validation."""

import re


def equipment_set(value: str) -> set[str]:
    return {
        " ".join(piece.casefold().split()) for piece in re.split("[,;]", value) if piece.strip()
    }
