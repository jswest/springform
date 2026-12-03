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
> 4. **The colima VM is dedicated.** `springform` uses its own colima profile,
>    `springform`, which shares only `$SPRINGFORM_HOME` (and any `--data` roots)
>    with the VM — not the home directory. It never uses the default profile.
> 5. **Egress is open in v1,** and `up` says so. The guest holds no host
>    credentials unless you pass them.
> 6. **GitHub access goes through a relay; no GitHub token enters the guest.**
>    With `up --github`, the guest's `gh` is a stand-in that forwards `issue`
>    and `pr` commands to a small springform process on the host, which runs
>    the real `gh` with the host's login, pinned to the one repo. `git push`
>    uses a per-container deploy key. Both are revoked at `down --rm` (§6.1).
>
> **Still proposed (confirm before building):**
>
> 7. **Repo provisioning is host-side clone → inject.** `springform` clones on
>    the host using the **host's `gh`/ssh auth** and copies the tree into the
>    guest's working dir, so the clone itself needs nothing from the guest.
> 8. **Environment is opt-in, never leaked.** `--env .env` names a host file
>    whose variables are passed into the guest. `springform` **does not**
>    auto-export host secrets; only the named file's variables cross.
> 9. **Data mount is explicit and shown.** `--data DIR` bind-mounts to guest
>    `/data` (rw by default, `--data-ro` for read-only). No silent
>    `~/.pi/agent` mounts — that would expose host credentials/sessions.
> 10. **Published ports are explicit.** `--forward HOST:GUEST` publishes a guest
>    port on the host. There is no default forward: the guest→host model-server
>    path (§6) needs none.
>
> **Guardrails carried from Pi's `containerization.md`:** the isolated guest may
> still affect whatever you expose to it — a rw mount, passed env, and network
> egress. `springform` therefore (a) shows every mount and forward at start,
> (b) treats `--env`/`--data` as explicit opt-ins, and (c) never mounts the host
> `~/.pi/agent`. Egress is open (§6), so anything passed in `--env` should be
> treated as able to leave the container — which is why GitHub access does not
> travel that way.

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
Private repos clone because the **host** does the clone with its own `gh` auth;
the guest gets GitHub access only under `up --github` (§6.1).

**Container id.** `jswest/bartleby` → `jswest-bartleby`, used as the Docker
container name with a `springform-` prefix. `--branch main` does not change the
id; a branch/commit is a *checkout* inside the container, not a new container.
`--name` overrides the derived id.

---

## 4. The substrate — colima

`springform` shells out to two host CLIs and has no Python hypervisor binding:

- **`colima`** — to check the dedicated VM is running and to read what it
  shares (`colima status --profile springform`, `colima ssh`).
- **`docker`** — for everything else (`build`, `create`, `cp`, `start`, `exec`,
  `logs`, `stop`, `rm`).

Both are host prerequisites (`brew install colima docker`). The behaviors below
were checked on 2026-12-02 against colima 0.10.3.

**A dedicated VM.** `springform` owns a colima profile named `springform` and
never touches the default one. Every `docker` call passes
`--context colima-springform` explicitly — it must not depend on, or change, the
user's current Docker context. (Starting a profile makes colima switch the
current context to it; that is colima's doing, and worth a line in the output.)

The VM shares only `$SPRINGFORM_HOME` with the Mac, plus any extra roots a
`--data` dir needs:

```bash
colima start --profile springform --mount ~/.springform:w [--mount <data-root>:w]
```

Verified: with `--mount` given, the home directory is *not* shared; the mount
set and the image store both survive `colima stop`/`start`.

**Preflight is fail-loud.** If `colima` or `docker` is missing, `springform`
says exactly what to install and exits. If the `springform` VM does not exist
or is stopped, `up` and `prebake` refuse and print the exact `colima start`
command above rather than starting a VM unasked.

**Unshared paths fail silently in Docker, so `springform` must check.**
Verified: bind-mounting a Mac directory the VM does not share produces an
*empty* directory in the container, with no error. Before creating a container,
`springform` confirms every bind source (`--data`, and the clone dir under
`--mount-repo`) is inside a path the VM shares. If not, it refuses and prints
the `colima stop` + `colima start ... --mount <dir>:w` commands that add it —
noting that restarting the VM stops every running springform container.

**A thin `Engine` seam, one backend.** The code still talks to an internal
interface so tests can run against a fake with no Docker present — but there is
one real implementation and no selector, no `$SPRINGFORM_ENGINE`, no optional
dependency groups:

```python
class Engine(Protocol):
    def preflight(self) -> None: ...                     # colima + docker present, VM up
    def is_shared(self, host_path: Path) -> bool: ...    # is this path visible in the VM?
    def build_form(self, context: Path, tag: str) -> None: ...
    def form_exists(self, tag: str) -> bool: ...
    def create(self, container: Container) -> None: ...  # env, mounts, ports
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
   steal). `--env` file and `--data` dir exist, and every bind source is
   shared into the VM (§4).
2. **Clone on host** into `$SPRINGFORM_HOME/clone/jswest-bartleby` using host
   `gh`/ssh. Honor `--branch`/`--commit`/`--shallow`.
3. **Create the container** from the form image with:
   - `--env-file` for the `--env` variables,
   - a bind mount of `--data` at guest `/data` (rw; `--data-ro` for ro),
   - `-p HOST:GUEST` for each `--forward`,
   - a long-lived idle command as PID 1 so `exec`/`shell` have something to
     attach to.
4. **Inject the repo** — copy the staged clone into guest `/workspace`
   (`docker cp`), or bind-mount it under `--mount-repo` (§5.1). Then start.
   Under `--github`, register the deploy key, start the relay, and set the
   guest checkout's `origin` to the ssh URL (§6.1). Without it, `origin` is
   left as cloned and pushes will simply fail in the guest.
5. **Point `pi` at the host port** (§6): set the provider `baseUrl` in the
   guest's `~/.pi/agent/models.json` to the upstream URL, and verify
   `@tintinweb/pi-subagents` is present (it is, from the form — verify, don't
   reinstall).
6. **Report ready.** Print the container id, the upstream URL as seen by the
   guest, every mount and published port, the names (not values) of the env
   variables passed, whether GitHub access was wired, a line stating that
   **egress is open**, and the exact `exec`/`shell` commands to drop in.
   **Stop** — the container is yours; `springform` does not start `pi` on your
   behalf.

`up` on an id that already exists refuses and points at `down --rm`; it does not
silently replace a container.

### 5.1 `--mount-repo` (opt-in live checkout)

Default provisioning injects a *snapshot* of the clone — cheap and host-owned.
`--mount-repo` instead **bind-mounts the host clone dir** at `/workspace` so
edits write through to `$SPRINGFORM_HOME/clone/<id>`. Use this to iterate; use the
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
`host.docker.internal`. Colima provides that name itself; `springform` adds no
`--add-host` flag. Verified: from a container in the `springform` VM,
`host.docker.internal:11434` reaches an Ollama bound to the Mac's `127.0.0.1`,
with no change to how the server binds.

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
come from `base.toml` `[upstream] models` or `--model`.

**Published ports.** `--forward HOST:GUEST` is plain Docker port publishing —
a service started *inside* the guest, exposed on the host. It is unrelated to
the upstream route and has no default. (The old `11434:11434` default is gone:
publishing guest `11434` on the host would collide with the very server the
guest is trying to reach.)

**Egress is open.** A springform container can reach the whole internet. That
is deliberate: an agent working on a repo needs `uv sync`, `npm install`, and
`git fetch`, and an upstream-only default would break the first thing it tries.
`up` prints this plainly. The consequence is that anything in `--env` can leave
the container, which is why GitHub access goes through the relay (§6.1)
instead of a token in the guest. A
`--no-net` opt-in for runs carrying real secrets is possible later; not v1.

### 6.1 GitHub access — `up --github`

Opt-in, GitHub repos only. Two pieces, both scoped to the one repo and both
torn down by `down --rm` / `rm`:

**A deploy key for git.** `up` generates an ed25519 keypair under
`$SPRINGFORM_HOME/keys/<id>/`, registers the public half on the repo as a
write-enabled deploy key (`gh repo deploy-key add --allow-write`, run on the
host), copies the private half into the guest's `~/.ssh`, and points `origin`
at the ssh URL. GitHub's host keys are baked into the form's `known_hosts`.
Removing the container deletes the key from GitHub and from disk. Registering a
deploy key needs admin on the repo; if that fails, `up` refuses and says why.

**A relay for `gh`.** The guest has no real `gh` and no token. Its `gh` is a
stand-in script that sends its arguments and stdin to
`http://host.docker.internal:<port>` and prints what comes back. On the host,
`up` starts one small relay process per container, bound to `127.0.0.1` on a
free port, which runs the real `gh` with the host's existing login and returns
exit code, stdout, and stderr. `down` stops it; `ps` shows it.

The relay is the policy point:

- **One repo.** It forces the repo (`GH_REPO`) and rejects `-R`/`--repo`.
- **An allowlist, not a denylist.** Only named `issue` and `pr` subcommands
  with named flags pass: `issue` list/view/create/comment/edit/close/reopen,
  and `pr` list/view/create/comment/edit/diff/checks/ready. Not `pr merge` —
  a human merges. Not `gh api`, `repo`, `auth`, `secret`, or anything else.
- **No host files, no browser.** Flags that read a path on the host
  (`--body-file`, `--template`, …) or open a browser (`--web`) are rejected;
  bodies travel over stdin.
- **A per-container secret.** Every request must carry a random secret that
  `up` generates and passes to that container alone, so another container or
  local process cannot use the relay. The secret is worth exactly what the
  relay allows, and dies with the container.

The stand-in covers the one thing the host cannot know: for `pr create` without
`--head`, it adds the guest checkout's current branch.

A hijacked agent can therefore do, at worst, what the allowlist permits on one
repo, for as long as the container lives — it cannot walk off with a credential
that outlives it. A full HTTP proxy that the real `gh` and `git` talk to, with
richer policy (no force-push, protected paths), remains future work (issue #12).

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
| toolchain | **`uv`**, `git`, `openssh-client`, `curl`, `ca-certificates` | pinned / distro |
| GitHub | the stand-in `gh` (§6.1) on `PATH` — no real `gh` — and GitHub's ssh host keys in `known_hosts` | baked |
| user | a non-root user owning `/workspace` and `~/.pi/agent` | fixed |
| default config | a seed `~/.pi/agent/models.json` with an empty provider stub (filled in per `up`) | baked |

No model server and no model weights are baked in (§6). The form is built
from the `[form]` table only: `[upstream]` settings are applied at `up` and do
not feed the form hash, so changing a model id never makes the form stale.

`prebake` writes a manifest at `$SPRINGFORM_HOME/base/base.json` (pinned versions,
image tag, `built_at`) alongside the rendered Dockerfile. The form is **stale**
when the hash of the current `base.toml` rendering differs from the manifest's,
or the tagged image is no longer in the VM's image store (it survives
`colima stop`/`start`; deleting the profile removes it). **`up` refuses to start from a stale or missing form unless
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
                  [--upstream URL] [--model ID]... [--github]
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
- `--github` — give the guest push access and relayed `gh issue`/`gh pr` on
  this one repo (§6.1).
- `--auto-prebake` — build the form if missing/stale instead of refusing.
- `--name N` — override the derived container id.

There is no `--net` flag: egress is open (§6).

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
- **No implicit credentials.** The host-side clone uses host `gh`/ssh auth and
  hands the guest a tree, not a key. The guest never receives the host's `gh`
  login, ssh keys, or agent.
- **No GitHub token in the guest, ever.** Under `--github` the guest holds a
  deploy key for one repo and a relay secret for one container; the host's
  `gh` login stays on the host behind the relay's allowlist (§6.1). Protect
  `main` on GitHub so a human still does the merge.
- **No Docker socket in the guest.** The container never gets
  `/var/run/docker.sock`; that would be a route back to every other container
  and to the VM.
- **The VM sees almost nothing.** The dedicated `springform` VM shares only
  `$SPRINGFORM_HOME` and explicitly added `--data` roots (§4) — not the home
  directory — so even a container escape into the VM does not reach the rest
  of the Mac's files.
- **Egress is open** (§6). The guardrail is what you put in `--env`, not the
  network.

---

## 10. State & lifecycle

Docker (inside colima) is the source of truth for containers and the form
image. **`$SPRINGFORM_HOME`** (default `~/.springform`) holds only what Docker
doesn't, and is the one directory the VM always shares:

```
$SPRINGFORM_HOME/
  base/                # rendered Dockerfile + base.json manifest for the form
  clone/<id>/          # host-side clone (gh/ssh), injected into the guest
  keys/<id>/           # per-container deploy keypair (--github only)
  relay/<id>.json      # relay pid, port (--github only)
```

- **`ps`** = `docker ps -a` filtered on the `springform.*` labels; repo, branch,
  form tag, mounts, and ports all come from `docker inspect`. No separate
  handle file to drift out of sync.
- **`exec`/`shell`/`logs`** are `docker exec` / `docker exec -it` / `docker logs`.
- **`down`** stops the container and its relay; **`down --rm`** and **`rm`**
  delete the container, its `clone/<id>/`, and — under `--github` — its deploy
  key, on GitHub and on disk. Neither touches the form image.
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
    github.py        # deploy-key lifecycle + relay server and policy (§6.1)
    guest/gh         # the stand-in `gh` baked into the form (§6.1)
    paths.py         # $SPRINGFORM_HOME layout (§10)
    state.py         # label-based ps + lifecycle verbs (§10)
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
- Scoped egress, and a full host-side GitHub proxy with richer policy
  (issue #12) — v1 has the `gh` relay only.
- A container registry or cross-machine push/pull of forms — the form is
  local-only and rebuilt by `prebake`.
- Changing a running container's mounts, ports, or upstream — `down --rm` +
  `up` for now.
- Unattended orchestration of many containers (a "fleet" mode) — one container
  per `up` is enough for v1.

---

## 13. Open questions for review

None blocking. Closed 2026-12-02:

- **Model server** — on the host; `springform` is agnostic (§6).
- **Engine** — colima, in a dedicated `springform` profile with narrow mounts (§4).
- **Host reachability** — colima's built-in `host.docker.internal`, verified
  against a loopback-bound Ollama (§6).
- **Egress** — open in v1, stated at `up` (§6).
- **GitHub access** — `up --github`: a per-container deploy key for git and a
  host-side `gh` relay for issues and PRs; no token in the guest (§6.1).
- **Model ids** — `base.toml` `[upstream] models`, overridable with `--model`;
  not part of the form hash (§7).
- **Stale form** — `up` refuses unless `--auto-prebake` (§7).
- **State dir** — `$SPRINGFORM_HOME`, default `~/.springform` (§10).

Not tested: that deleting the colima profile removes the form image (assumed).

---

*Sketch, not code. Every design question above is decided; what remains is the
build (issue #1).*
