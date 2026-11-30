"""A tiny web-style app with one bug for the Agent Forge quick start."""


def index() -> tuple[str, int]:
    """Return the home page body and HTTP status."""
    return "Hello, World!", 200


def health() -> tuple[dict[str, str], int]:
    """Return the health payload and HTTP status."""
    return {"status": "error"}, 500
