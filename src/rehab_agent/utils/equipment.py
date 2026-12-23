"""Equipment labels shared by card reuse and prescription validation."""

import re

NO_EQUIPMENT_LABELS = frozenset({"none", "bodyweight", "no equipment"})


def equipment_set(value: str) -> set[str]:
    return {
        " ".join(piece.casefold().split()) for piece in re.split("[,;]", value) if piece.strip()
    }
