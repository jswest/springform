"""Write the `upstream` provider into guest pi's models.json (SPEC §6).

springform never probes, starts, or health-checks whatever listens at the URL.
"""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

from springform.engine import Engine, EngineError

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


def _upstream_table(base_toml: Path | None) -> dict:
    if base_toml is None:
        return {}
    with base_toml.open("rb") as f:
        return tomllib.load(f).get("upstream", {})


def resolve_url(flag: str | None = None, base_toml: Path | None = None) -> str:
    return flag or _upstream_table(base_toml).get("url") or DEFAULT_URL


def resolve_models(
    flags: list[str] | None = None, base_toml: Path | None = None
) -> list[str]:
    return list(flags or _upstream_table(base_toml).get("models") or [])


def render_provider(url: str, models: list[str]) -> dict:
    return {
        "baseUrl": url,
        "api": "openai-completions",
        "apiKey": "springform",
        "models": [{"id": m} for m in models],
    }


def merge_provider(existing: dict | None, provider: dict) -> dict:
    """Return `existing` with the `upstream` provider set, others untouched."""
    doc = dict(existing) if isinstance(existing, dict) else {}
    providers = doc.get("providers")
    providers = dict(providers) if isinstance(providers, dict) else {}
    providers[PROVIDER] = provider
    doc["providers"] = providers
    return doc


def apply_upstream(
    engine: Engine,
    container_id: str,
    *,
    url: str | None = None,
    models: list[str] | None = None,
    base_toml: Path | None = None,
) -> None:
    """Merge the upstream provider into the guest's models.json.

    `url` and `models` are the `--upstream` / `--model` values; `base.toml`
    fills in whatever they leave unset.
    """
    provider = render_provider(
        resolve_url(url, base_toml), resolve_models(models, base_toml)
    )
    code = engine.exec(
        container_id,
        ["node", "-e", MERGE_SCRIPT],
        input=json.dumps(provider).encode(),
    )
    if code != 0:
        raise EngineError(f"writing models.json in {container_id} failed ({code})")
