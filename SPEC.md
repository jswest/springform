# `springform` — design spec

> **Status: spec, not implemented.** A `springform` sketch. The name is a pun: a
> *form* is a shape you blow up with *spring* — `springform` blows a prebaked
> **image (the form)** into a per-repo **container** in one shot.
>
> This doc is written to match the house style of the drawer's other specs
> (`skills/ultraship/SPEC.md`, its sibling `signet`), so it can be picked up and
> "pressed" like the rest of `~/Code/workflows/`.
>
> **What it is, in one line:** give `springform` a GitHub repo (`jswest/bartleby`)
> and it spins a **colima container** from a cached, prebaked image that already
> has **`pi`** (with `@tintinweb/pi-subagents`), clones the repo inside it,
> injects a `--env` file and an optional `--data` mount, and gives the guest a
> route to a model server on the host.
>
> **Decided (John, 2026-12-02):**
>
> 1. **The container substrate is colima.** `springform` drives the `docker` CLI
>    against a colima VM. This closes the old "pluggable engine" question, and it
>    means the **guest is Linux (`arm64`)**, not macOS — colima runs Linux
>    containers inside a Lima VM. Anything that needs a macOS toolchain inside
>    the guest is out of scope (§12).
> 2. **The form comes prebuilt with `pi`.** `springform prebake` builds a Docker
>    image containing Node, a global `pi`, and `@tintinweb/pi-subagents`.
>    Per-repo containers start *from* that image, so a cold start is a container
>    start, not an install.
> 3. **The model server lives on the host, and `springform` does not care what
>    it is.** The guest gets a route to a host port (default `11434`, where
>    Ollama conventionally listens) and `pi` is pointed at it. `springform`
>    never installs, starts, probes, or manages whatever is listening there.
>    There is no Ollama in the form and no model baked into it.
>
> **Still proposed (confirm before building):**
>
> 4. **Repo provisioning is host-side clone → inject.** `springform` clones on
>    the host using the **host's `gh` auth** (`jswest`, ssh protocol) and copies
>    the tree into the guest's working dir. The guest never sees a token or
>    private key — credentials stay on the host, matching the Pi
>    [containerization](../../.nvm/versions/node/v24.5.0/lib/node_modules/@earendil-works/pi-coding-agent/docs/containerization.md)
>    philosophy ("provider credentials remain on the host").
> 5. **Environment is opt-in, never leaked.** `--env .env` names a host file
>    whose variables are passed into the guest. `springform` **does not**
>    auto-export host secrets; only the named file's variables cross.
> 6. **Data mount is explicit and shown.** `--data DIR` bind-mounts to guest
>    `/data` (rw by default, `--data-ro` for read-only). No silent
>    `~/.pi/agent` mounts — that would expose host credentials/sessions.
> 7. **Published ports are explicit.** `--forward HOST:GUEST` publishes a guest
>    port on the host. There is no default forward: the guest→host model-server
>    path (§6) needs none.
>
> **Guardrails carried from Pi's `containerization.md`:** the isolated guest may
> still affect whatever you expose to it — a rw mount, passed env, and network
> egress. `springform` therefore (a) shows every mount and forward at start,
> (b) treats `--env`/`--data` as explicit opt-ins, and (c) never mounts the host
> `~/.pi/agent`. Egress scoping is a goal whose mechanism under colima is not
> yet settled (§6, Open Question C).

---

## 1. Problem & goals

**Problem.** Working on a repo often needs an *isomorphic, reproducible*
environment: the same `pi` + `@tintinweb/pi-subagents`, a model backend it can
reach, and a clean checkout of one GitHub repo — and you want it to look the
same every time, without polluting the host or each other. Today that means
hand-rolling a container per repo. `springform` is that hand rolling, turned
into one command.

**Goals.**

- One command turns a GitHub repo ref + env file (+ optional data dir) into a
  running, isolated container with the repo cloned in and `pi` ready.
- The heavy toolchain install happens **once** (prebake); per-repo is a fast
  container start.
- Fully **uv-managed Python** — the tool itself is a `uv` project.
- Credentials and host state stay on the host; the container is *exposed* to
  only what `--env`/`--data`/`--forward` explicitly say.
- Agnostic about the model server: `springform` supplies the route, not the
  thing at the end of it.

**Non-goals (see §12):** not a general CI runner, not a multi-arch story, not a
container registry of its own, not a wrapper around all of Docker.

---

## 2. The shape — host vs. guest

`springform` keeps the host thin and the guest rich-but-derived. The host owns
auth, disk, and the model server; the guest is *recreated from the form each
time* and carries nothing that doesn't come from the form or the invocation.

```
  HOST (arm64 macOS)
  ┌──────────────────────────────────────────────────────────────────────┐
  │  springform (uv)  ──drives──▶  docker CLI  ──▶  colima VM (Linux)     │
  │                                                                       │
  │   1. prebake → docker build → image springform/form:<hash> (the FORM) │
  │   2. up REPO → clone on host (gh/ssh) → copy into the container       │
  │   3. up REPO → start from the form; pass --env; mount --data; -p      │
  │   4. up REPO → point guest pi at host.docker.internal:<port>          │
  │                                                                       │
  │   form image ──▶ container (per repo)   ◀── /data (bind, opt-in)      │
  │                    │  /workspace  <- cloned repo tree                 │
  │                    │  ~/.pi/agent + @tintinweb/pi-subagents           │
  └────────────────────┼──────────────────────────────────────────────────┘
                       │ guest → host.docker.internal:11434
  whatever listens on the host port (Ollama, conventionally) — not springform's business
```

**Host responsibilities:** build the form image and own every per-repo
container; do the clone; pass env; set up mounts and published ports; point the
guest's `pi` at the host port; lifecycle the container.

**Guest responsibilities:** be a working `pi` + subagents environment with one
repo at its working dir. It holds no secrets of its own and runs no model
server.

**The "form" vs. "the container."** The form is a Docker image, rebuilt only by
`springform prebake`. A per-repo container is started from that image with
three deltas applied: the cloned repo, the `--env` variables, and the `--data`
mount. Two containers off one form share its layers and diverge only in those
deltas.

---

## 3. Repository argument

The positional repo is GitHub-shorthand, resolved the way a person expects:

| Input | Resolves to | Notes |
|---|---|---|
| `jswest/bartleby` | `git@github.com:jswest/bartleby.git` | default: ssh, via host `gh`/ssh key |
| `github.com/jswest/bartleby` | https or ssh (host preference) | explicit host |
| `git@github.com:jswest/bartleby` | as-is | passthrough |
| a git URL | as-is | any clone-able URL |
| a local path | `git clone` of it | same path, any location |

Options: `--branch <ref>` (default: repo default branch), `--commit <sha>`
(pin), `--shallow` (default on; full history off unless `--full-history`).
Private repos work because the **host** does the clone with its own `gh` auth —
the guest is never handed credentials (§9).

**Container id.** `jswest/bartleby` → `jswest-bartleby`, used as the Docker
container name with a `springform-` prefix. `--branch main` does not change the
id; a branch/commit is a *checkout* inside the container, not a new container.
`--name` overrides the derived id.

---

## 4. The substrate — colima

`springform` shells out to two host CLIs and has no Python hypervisor binding:

- **`colima`** — to check the VM is running (`colima status`) and to start it.
- **`docker`** — for everything else (`build`, `create`, `cp`, `start`, `exec`,
  `logs`, `stop`, `rm`), pointed at colima's Docker context.

Both are host prerequisites (`brew install colima docker`); neither is installed
on this machine today, so every colima-specific behavior below is **unverified
until the first build** and marked as such.

**Preflight is fail-loud.** If `colima` or `docker` is missing, `springform`
says exactly what to install and exits. If the VM is stopped, `up` and `prebake`
refuse with the `colima start` command to run rather than starting a VM
unasked (see Open Question B for the profile this should target).

**A thin `Engine` seam, one backend.** The code still talks to an internal
interface so tests can run against a fake with no Docker present — but there is
one real implementation and no selector, no `$SPRINGFORM_ENGINE`, no optional
dependency groups:

```python
class Engine(Protocol):
    def preflight(self) -> None: ...                     # colima + docker present, VM up
    def build_form(self, context: Path, tag: str) -> None: ...
    def form_exists(self, tag: str) -> bool: ...
    def create(self, container: Container) -> None: ...  # env, mounts, ports, add-host
    def inject(self, container_id: str, tree: Path, dest: str) -> None: ...
    def start(self, container_id: str) -> None: ...
    def stop(self, container_id: str, *, rm: bool = False) -> None: ...
    def exec(self, container_id: str, argv: list[str], *, tty: bool = False) -> int: ...
    def logs(self, container_id: str) -> Iterator[str]: ...
    def inspect(self, container_id: str) -> ContainerState | None: ...
```

`ColimaEngine` implements each method as a `docker` subprocess call.
Containers carry a `springform.*` label set (repo, branch, form tag) so `ps`
can be answered by Docker itself (§10).

---

## 5. `springform up` — assembling a container

The happy path, end to end:

```bash
springform up jswest/bartleby --env .env --data ~/bartleby-data
```

Steps, in order, each fail-loud:

1. **Preflight.** `colima` and `docker` present, VM running (§4). `git` present
   on host. Form image exists and is fresh (else refuse, or build with
   `--auto-prebake` — §7). Any `--forward` host port is free (refuse, don't
   steal). `--env` file and `--data` dir exist.
2. **Clone on host** into `~/.springform/clone/jswest-bartleby` using host
   `gh`/ssh. Honor `--branch`/`--commit`/`--shallow`.
3. **Create the container** from the form image with:
   - `--env-file` for the `--env` variables,
   - a bind mount of `--data` at guest `/data` (rw; `--data-ro` for ro),
   - `-p HOST:GUEST` for each `--forward`,
   - the host-gateway alias the guest uses to reach the host (§6),
   - a long-lived idle command as PID 1 so `exec`/`shell` have something to
     attach to.
4. **Inject the repo** — copy the staged clone into guest `/workspace`
   (`docker cp`), or bind-mount it under `--mount-repo` (§5.1). Then start.
5. **Point `pi` at the host port** (§6): set the provider `baseUrl` in the
   guest's `~/.pi/agent/models.json` to the upstream URL, and verify
   `@tintinweb/pi-subagents` is present (it is, from the form — verify, don't
   reinstall).
6. **Report ready.** Print the container id, the upstream URL as seen by the
   guest, every mount and published port, the names (not values) of the env
   variables passed, and the exact `exec`/`shell` commands to drop in.
   **Stop** — the container is yours; `springform` does not start `pi` on your
   behalf.

`up` on an id that already exists refuses and points at `down --rm`; it does not
silently replace a container.

### 5.1 `--mount-repo` (opt-in live checkout)

Default provisioning injects a *snapshot* of the clone — cheap and host-owned.
`--mount-repo` instead **bind-mounts the host clone dir** at `/workspace` so
edits write through to `~/.springform/clone/<id>`. Use this to iterate; use the
default to stay in a clean snapshot. `springform` prints which mode is active.

---

## 6. Networking — the upstream, and why springform doesn't care

**Decided:** the model server is the host's concern. `springform`'s whole job
here is two things:

1. make the host reachable from the guest, and
2. write the URL into `pi`'s config.

It does not check that anything is listening, does not start Ollama, and does
not treat a dead port as an error — `up` succeeds and `pi` will report the
connection failure itself if nothing is there.

**The route.** Inside the container the host is addressed as
`host.docker.internal`. `springform` passes
`--add-host=host.docker.internal:host-gateway` on create so the name resolves
regardless of colima's defaults. *(Unverified until first build: that the
host-gateway address reaches a service bound to the Mac's `127.0.0.1`, which is
how Ollama binds by default. If it does not, the fallback is
`host.lima.internal` or asking the user to bind the server to `0.0.0.0` — see
Open Question A.)*

**The URL.** Default upstream is `http://host.docker.internal:11434/v1`.
`--upstream URL` overrides it per `up`; `base.toml` `[upstream]` sets the
default. It is written into the guest's `~/.pi/agent/models.json`:

```json
{
  "providers": {
    "upstream": {
      "baseUrl": "http://host.docker.internal:11434/v1",
      "api": "openai-completions",
      "apiKey": "springform",
      "models": [ { "id": "qwen2.5-coder:7b" } ]
    }
  }
}
```

The key is a dummy — `pi` requires one to list the provider. The one place the
"doesn't care" rule leaks is `models`: `pi` needs model ids up front, so they
come from `base.toml` `[upstream] models` or `--model` (Open Question D).

**Published ports.** `--forward HOST:GUEST` is plain Docker port publishing —
a service started *inside* the guest, exposed on the host. It is unrelated to
the upstream route and has no default. (The old `11434:11434` default is gone:
publishing guest `11434` on the host would collide with the very server the
guest is trying to reach.)

**Egress.** The earlier design promised default egress restricted to the model
gateway, with `--net` to open it. Under Docker-on-colima that is not free: a
default bridge network has full egress, and an `--internal` network cuts off the
host gateway too. Enforcing "upstream only" needs either firewall rules inside
the colima VM or an internal network plus a small forwarding proxy. This is
**unresolved** (Open Question C). Until it is, the spec does not claim scoped
egress, and `up` must print the container's actual egress posture.

---

## 7. The form — `springform prebake`

`prebake` builds the form image — the expensive step; everything else is cheap
and frequent. It renders a Dockerfile from `base.toml`, runs `docker build`, and
tags the result `springform/form:<hash>` where `<hash>` is derived from the
rendered Dockerfile.

**What the form bakes in (pinned):**

| Layer | Contents | Source |
|---|---|---|
| base | a slim Debian-family Node image, `linux/arm64` | pinned tag in `base.toml` |
| agent | **`pi` (global npm install)** — `@earendil-works/pi-coding-agent` | pinned semver |
| subagents | **`@tintinweb/pi-subagents`** installed into guest `~/.pi/agent` (`pi install npm:@tintinweb/pi-subagents`) | pinned tag (e.g. `0.19.0`) |
| toolchain | **`uv`**, `git`, `curl`, `ca-certificates` | pinned / distro |
| user | a non-root user owning `/workspace` and `~/.pi/agent` | fixed |
| default config | a seed `~/.pi/agent/models.json` with the upstream provider stub (rewritten per `up`) | baked |

No model server and no model weights are baked in (§6).

`prebake` writes a manifest at `~/.springform/base/base.json` (pinned versions,
image tag, `built_at`) alongside the rendered Dockerfile. The form is **stale**
when the hash of the current `base.toml` rendering differs from the manifest's,
or the tagged image is no longer in colima's image store (e.g. after
`colima delete`). **`up` refuses to start from a stale or missing form unless
`--auto-prebake` is set.**

**`base.toml` lives at the project root** and pins every version, so the form is
reproducible and reviewable (commit it; like `ship.toml`/`claudit.toml` in the
drawer).

---

## 8. CLI surface

`springform` is a `uv` project with a console entrypoint `springform`. Subcommands
in `argparse` (matches `signet`; swap to `typer` only if needed):

```
springform prebake            [re]build the form image (reads base.toml)
springform up     <repo> [--env F] [--data D] [--data-ro] [--forward H:G]...
                  [--upstream URL] [--model ID]...
                  [--branch R] [--commit SHA] [--shallow|--full-history]
                  [--mount-repo] [--auto-prebake] [--name N]
springform down   [<container>| --all] [--rm]
springform ps                       list running + stopped containers, mounts, ports
springform exec   <container> -- <cmd...>     run a command in a container (no TTY)
springform shell  <container>                   interactive shell into a container
springform logs   <container>
springform rm     <container> [--all]           delete a container (keeps the form)
```

**What `up` does *not* do:** start `pi`, run subagents, or open a TTY for you
— it gets the container *ready* and stops. `exec`/`shell` are how you drive it.
This keeps "spawn an autonomous subagent fleet" a deliberate human step,
matching the drawer's boundary philosophy (open, don't auto-merge).

- `--env F` — host env file; its vars are passed into the guest (opt-in).
- `--data D` / `--data-ro` — bind mount to `/data` (rw/ro), always printed.
- `--forward H:G` — repeatable; publish guest port G on host port H. Ports are
  fixed at create time, so adding one means `down --rm` + `up` (the old
  `forward` verb for adding ports to a live container is dropped — Docker can't).
- `--upstream URL` — where guest `pi` looks for its model server (§6).
- `--auto-prebake` — build the form if missing/stale instead of refusing.
- `--name N` — override the derived container id.

`--net` is held back until egress scoping has a mechanism (Open Question C).

---

## 9. Data & credential guardrails

Carried directly from Pi `containerization.md` and made `springform`'s defaults:

- **No implicit `~/.pi/agent` mount.** The guest keeps its *own* baked
  `~/.pi/agent` (from the form). Exposing the host's would leak host
  credentials/settings/sessions — never done, not even behind a flag.
- **Env is opt-in.** Only `--env` file variables cross; host secrets are not
  auto-exported. `springform` prints the names of the variables it passes.
- **Mounts are shown.** Every `--data` mount and `--mount-repo` is printed at
  `up` and in `ps`, with rw/ro, so nothing is silent.
- **Clone, don't expose, host git.** Private-repo access uses host `gh`
  auth; the guest is handed a tree, not a key.
- **No Docker socket in the guest.** The container never gets
  `/var/run/docker.sock`; that would be a route back to every other container
  and to the VM.
- **Know what the VM can see.** A container sees only what `springform`
  bind-mounts, but colima itself shares host directories into its VM (by
  default, the home directory). That widens what a container escape reaches;
  it is the main argument for a dedicated, narrowly mounted colima profile
  (Open Question B). *(Default mount set unverified until first build.)*
- **Egress** — see §6; not yet a guarantee.

---

## 10. State & lifecycle

Docker (inside colima) is the source of truth for containers and the form
image. **`~/.springform/`** holds only what Docker doesn't:

```
~/.springform/
  base/                # rendered Dockerfile + base.json manifest for the form
  clone/<id>/          # host-side clone (gh/ssh), injected into the guest
```

- **`ps`** = `docker ps -a` filtered on the `springform.*` labels; repo, branch,
  form tag, mounts, and ports all come from `docker inspect`. No separate
  handle file to drift out of sync.
- **`exec`/`shell`/`logs`** are `docker exec` / `docker exec -it` / `docker logs`.
- **`down`** stops the container; **`down --rm`** and **`rm`** delete it and its
  `clone/<id>/`. Neither touches the form image.
- **`up --rm`** (one-shot) is deferred — it needs a command to run, and `up`
  deliberately doesn't run one (§8).

---

## 11. File layout

```
~/Code/workflows/springform/          # the project (a `uv` project)
  SPEC.md            # this document (dev-only)
  README.md          # short usage + pointer to SPEC
  base.toml          # pinned form contents (reviewable, committed)
  .env.example       # the --env shape, with comments
  pyproject.toml     # uv project; console entry `springform`
  src/springform/
    __init__.py
    cli.py           # argparse entrypoint `main`
    engine.py        # Engine protocol + ColimaEngine (docker/colima subprocess) (§4)
    form.py          # Dockerfile render + prebake + manifest + staleness (§7)
    repo.py          # repo-ref resolution + host-side clone (§3)
    assemble.py      # up: preflight → clone → create → inject → wire → report (§5)
    upstream.py      # models.json writer (§6)
    state.py         # ~/.springform layout + label-based ps (§10)
  tests/             # run against a fake Engine; no Docker required
```

**Deps.** Core = `rich` (output). `dev` group = `pytest`, `ruff`. No engine
extras: `colima` and `docker` are host CLIs, checked at preflight.

---

## 12. Out of scope (v1)

- Running `pi` / spawning subagents on `up`'s behalf — that's the human's call
  via `exec`/`shell`. `springform` readies, it doesn't drive.
- Installing, starting, health-checking, or choosing the model server (§6).
- A macOS guest, and repos that need a macOS toolchain inside the container.
- Multi-arch / x86 emulation.
- Other runtimes (podman, containerd/nerdctl, Docker Desktop) — colima only.
- A container registry or cross-machine push/pull of forms — the form is
  local-only and rebuilt by `prebake`.
- Changing a running container's mounts, ports, or upstream — `down --rm` +
  `up` for now.
- Unattended orchestration of many containers (a "fleet" mode) — one container
  per `up` is enough for v1.

---

## 13. Open questions for review

Closed 2026-12-02: Ollama ownership (host, and `springform` is agnostic — §6);
engine (colima — §4); the default starter model (none is baked — §7).

- **A — Host reachability under colima.** Does `host.docker.internal` via
  `host-gateway` reach a server bound to the Mac's loopback, or does it need
  `host.lima.internal` / a `0.0.0.0` bind? Settle by testing at first build;
  it decides the default upstream host in §6.
- **B — Colima profile.** Use the user's default colima profile, or a dedicated
  `springform` profile whose VM mounts only `~/.springform` and the `--data`
  dirs? Dedicated is safer (§9) but means a second VM and that `--data` dirs
  must be known to the VM. Also: should `up` ever start a stopped VM itself?
  Spec currently says refuse.
- **C — Egress scoping.** Firewall rules in the VM, an internal network plus a
  forwarding proxy, or accept open egress in v1 and say so at `up`? Until
  answered, `--net` stays out of the CLI.
- **D — Model ids.** `pi` needs model ids in `models.json` even though
  `springform` doesn't care what serves them. `base.toml` default plus
  `--model`, or leave `models` empty and let the user edit it in the guest?
- **E — Form staleness policy.** `up` *refuses* on a missing/stale form vs.
  *auto-prebakes*. Spec defaults to refuse + `--auto-prebake`; confirm.
- **F — `~/.springform` location.** Fixed, or configurable via
  `$SPRINGFORM_HOME` (parallels `$SIGNET_DRAWER`)?

---

*Sketch, not code. The substrate (colima, §4), the prebuilt-`pi` form (§7), and
the host-owned, don't-care upstream (§6) are decided. The colima behaviors
marked unverified are the first things to test once `colima` and `docker` are
installed.*
