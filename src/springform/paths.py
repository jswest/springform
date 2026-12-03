"""Where springform keeps host-side state (SPEC §10).

Everything is derived from `home()` at call time, so tests can redirect it by
setting SPRINGFORM_HOME to a temp dir.
"""

from __future__ import annotations

import os
from pathlib import Path


def home() -> Path:
    """$SPRINGFORM_HOME, defaulting to ~/.springform."""
    override = os.environ.get("SPRINGFORM_HOME")
    return Path(override).expanduser() if override else Path.home() / ".springform"


def base_dir() -> Path:
    """Rendered Dockerfile + base.json manifest for the form (SPEC §7)."""
    return home() / "base"


def clone_dir(container_id: str) -> Path:
    """Host-side clone injected into the guest (SPEC §3)."""
    return home() / "clone" / container_id


def keys_dir(container_id: str) -> Path:
    """Per-container deploy keypair, `--github` only (SPEC §6.1)."""
    return home() / "keys" / container_id


def relay_file(container_id: str) -> Path:
    """Relay pid + port record, `--github` only (SPEC §6.1)."""
    return home() / "relay" / f"{container_id}.json"
