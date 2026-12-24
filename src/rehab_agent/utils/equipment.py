"""Equipment labels shared by card reuse and prescription validation."""

import re

NO_EQUIPMENT_LABELS = frozenset({"none", "bodyweight", "no equipment"})


def equipment_set(value: str) -> set[str]:
    return {
        " ".join(piece.casefold().split()) for piece in re.split("[,;]", value) if piece.strip()
    }


def _label(value: str) -> str:
    label = " ".join(value.casefold().split())
    if label in {"resistance bands", "heavy resistance bands"}:
        return label.removesuffix("s")
    return label


def merge_equipment(existing: str, additions: str) -> str:
    """Keep the original wording and append only newly confirmed labels."""
    seen = {_label(item) for item in equipment_set(existing)}
    labels = [existing] if existing else []
    for item in re.split("[,;]", additions):
        label = _label(item)
        if label and label not in seen:
            labels.append(item.strip())
            seen.add(label)
    return ", ".join(labels)


def missing_equipment(required: set[str], available: set[str]) -> set[str]:
    """Match availability without changing card identity or stored prescriptions."""
    confirmed = {_label(item) for item in available}
    if "heavy resistance band" in confirmed:
        confirmed.add("resistance band")
    return {_label(item) for item in required} - confirmed - NO_EQUIPMENT_LABELS
