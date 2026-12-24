"""The provider and model the user last picked, shared by every interface.

Picking a model in Studio, an editor or terminal chat saves it here. New
conversations start with it in all of them, and so do Super-Agent threads.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import TYPE_CHECKING

from agent_forge.config import REPLACED_MODELS, USER_CONFIG_DIR
from agent_forge.observability import get_logger

if TYPE_CHECKING:
    from collections.abc import Container

logger = get_logger("model_preference")

PREFERENCES_FILE = "acp-preferences.json"
PREFERENCES_FILE_ENV = "AGENT_FORGE_ACP_PREFERENCES_FILE"


def preferences_path() -> Path:
    """Return the preferences file, honoring ``AGENT_FORGE_ACP_PREFERENCES_FILE``."""
    override = os.environ.get(PREFERENCES_FILE_ENV, "").strip()
    return Path(override).expanduser() if override else USER_CONFIG_DIR / PREFERENCES_FILE


def remembered_model(providers: Container[str]) -> tuple[str, str] | None:
    """Return the last picked provider and model, if the provider is still configured.

    A pick that Agent Forge no longer offers moves to the model that replaced it.
    """
    try:
        data = json.loads(preferences_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    provider = str(data.get("provider") or "").strip()
    model = str(data.get("model") or "").strip()
    if not provider or not model or provider not in providers:
        return None
    return provider, REPLACED_MODELS.get(model, model)


def remember_model(provider: str, model: str) -> None:
    """Save the user's pick; a file that cannot be written only loses the memory."""
    path = preferences_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"provider": provider, "model": model}), encoding="utf-8")
        tmp.replace(path)
    except OSError as exc:
        logger.warning("model_preference_write_failed", error=str(exc))
