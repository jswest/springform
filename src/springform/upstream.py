"""Write the `upstream` provider into guest pi's models.json (SPEC §6).

springform never probes, starts, or health-checks whatever listens at the URL.
"""

from __future__ import annotations

import json
import tomllib
from collections.abc import Sequence
from pathlib import Path

from springform.engine import Engine, run_guest

DEFAULT_URL = "http://host.docker.internal:11434/v1"
PROVIDER = "upstream"

# Runs in the guest (Node is always there; Python is not). Reads the provider
# entry from stdin and merges it into $HOME/.pi/agent/models.json, leaving
# every other provider and top-level key alone. A missing or unparseable file
# is treated as empty.
MERGE_SCRIPT = f"""
const fs = require("fs"), path = require("path");
const file = path.join(process.env.HOME, ".pi", "agent", "models.json");
const entry = JSON.parse(fs.readFileSync(0, "utf8"));
let doc = {{}};
try {{ doc = JSON.parse(fs.readFileSync(file, "utf8")); }} catch (e) {{}}
if (doc === null || typeof doc !== "object" || Array.isArray(doc)) doc = {{}};
if (doc.providers === null || typeof doc.providers !== "object" || Array.isArray(doc.providers)) doc.providers = {{}};
doc.providers[{PROVIDER!r}] = entry;
fs.mkdirSync(path.dirname(file), {{ recursive: true }});
fs.writeFileSync(file, JSON.stringify(doc, null, 2) + "\\n");
"""


def resolve(
    base_toml: Path, url: str | None, models: Sequence[str]
) -> tuple[str, list[str]]:
    """The upstream URL and model ids: `--upstream` / `--model` when given,
    else base.toml's `[upstream]`, else the default URL and no models."""
    with base_toml.open("rb") as f:
        table = tomllib.load(f).get("upstream", {})
    return url or table.get("url") or DEFAULT_URL, list(models or table.get("models") or [])


def render_provider(url: str, models: list[str]) -> dict:
    return {
        "baseUrl": url,
        "api": "openai-completions",
        "apiKey": "springform",
        "models": [{"id": m} for m in models],
    }


def apply_upstream(engine: Engine, container_id: str, url: str, models: list[str]) -> None:
    """Merge the upstream provider into the guest's models.json."""
    run_guest(
        engine,
        container_id,
        ["node", "-e", MERGE_SCRIPT],
        f"writing models.json in {container_id} failed",
        input=json.dumps(render_provider(url, models)).encode(),
    )
