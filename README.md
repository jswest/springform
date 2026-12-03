# `springform`

Blow a prebaked **form** into a per-repo **container**: give it a GitHub repo
and it starts a [colima](https://github.com/abiosoft/colima) container that
already has **`pi` + `@tintinweb/pi-subagents`** prebuilt, clones your repo
inside it, injects a `--env` file, optionally mounts a `--data` dir, and points
`pi` at a model server on the host. What that server is (Ollama, typically) is
not springform's business.

**Read [`SPEC.md`](SPEC.md)** — it is the load-bearing document; this README is
a 30-second entry point.

## Status

v1 works. `prebake`, `up` (with `--env`, `--data`, `--mount-repo`), `exec`,
`ps`, and `down --rm` have been run for real in the colima VM. `up --github`
has unit tests only and has not yet been run against a real repo.

## Quickstart

```bash
# prerequisites: colima + docker; for --github, a stored `gh auth login`
brew install colima docker

# a dedicated VM that shares only ~/.springform (up prints this if it is missing)
colima start --profile springform --mount ~/.springform:w

uv run springform prebake                       # build the form (once)
uv run springform up owner/repo [--env .env] [--data DIR] [--github]
uv run springform shell owner-repo              # the id is printed by `up`
uv run springform down owner-repo --rm          # tear it down
```

Caveats:

- **Egress is open.** The container can reach the whole internet, so anything
  in `--env` can leave it. `up` says so.
- **`--data` must be inside a path the VM shares**, or `up` refuses and prints
  the `colima stop` / `colima start --mount ...` fix.
- **`--github`** gives push via a per-container deploy key plus relayed
  `gh issue` / `gh pr` on that one repo — never a token in the container.
- **A stopped container cannot be restarted yet** ([#21](https://github.com/jswest/springform/issues/21));
  `down --rm` discards unpushed work in a snapshot container.

State lives in `$SPRINGFORM_HOME` (default `~/.springform`).

## Develop

`uv` project. The core and its tests need no Docker; running a real container
needs `colima` and `docker` on the host.

```bash
uv sync
uv run springform --help
uv run pytest -q
```

## Key files

| File   | What |
|--------|------|
| `SPEC.md`      | the design (read first) |
| `base.toml`    | pinned form contents `springform prebake` builds from |
| `.env.example` | the `--env` shape |
| `src/springform/` | the implementation; `cli.py` is the entry point, `assemble.py` is `up` |
| `tests/`       | unit tests against a fake engine; no Docker needed |

MIT.
