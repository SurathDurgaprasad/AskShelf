"""The one place content passes before it is stored or sent to a model."""


def check(texts: list[str], purpose: str) -> list[str]:
    """purpose is "store" or "model". A filter or redaction step can be added here."""
    return texts
