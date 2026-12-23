"""Common fields for versioned plan data."""


def required_text(value: object, key: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Provide a non-empty {key}.")
    return value.strip()


def labels(value: object, key: str) -> list[str]:
    if not isinstance(value, list):
        raise ValueError(f"Provide a list for {key}.")
    items = [required_text(item, key) for item in value]
    if len(set(items)) != len(items):
        raise ValueError(f"Duplicate value in {key}.")
    return items
