# `springform`

Blow a prebaked **form** into a per-repo **container**: give it a GitHub repo
and it starts a [colima](https://github.com/abiosoft/colima) container that
already has **`pi` + `@tintinweb/pi-subagents`** prebuilt, clones your repo
inside it, injects a `--env` file, optionally mounts a `--data` dir, and points
`pi` at a model server on the host. What that server is (Ollama, typically) is
not springform's business.

Spec, not implemented yet. **Read [`SPEC.md`](SPEC.md)** — it is the load-bearing
document; this README is a 30-second entry point.

```bash
springform up jswest/bartleby --env .env --data ~/bartleby-data
```

## Status

Sketch. Decided: colima is the substrate (so the guest is Linux `arm64`), the
form ships with `pi` prebuilt, the model server stays on the host, the VM is a
dedicated colima profile, and egress is open. No design questions are open; the
build is tracked in [issue #1](https://github.com/jswest/springform/issues/1).

## Develop

`uv` project. The core and its tests need no Docker; running a real container
needs `colima` and `docker` on the host (`brew install colima docker`).

```bash
uv sync
uv run springform --help
uv run pytest                 # dev group
```

## Key files

| File   | What |
|--------|------|
| `SPEC.md`      | the design (read first) |
| `base.toml`    | pinned form contents `springform prebake` builds from |
| `.env.example` | the `--env` shape |
| `src/springform/` | skeleton; `cli.py` documents the surface, verbs are stubs |

MIT.
