# Security & Trust Boundaries

ChemRefine is a workflow driver. Several of its inputs are **executed**, not
merely parsed — which is inherent to what the tool does, and the same is true of
a Makefile or a CI config. This page states the boundary explicitly so you know
what to trust and what is hardened.

## Inputs that run as code

| Input | How it executes |
| --- | --- |
| `*.slurm.header` templates | Shell fragments spliced into the generated job script and run by `bash` / `sbatch` |
| `step{N}.py` templates (`mlip`, `pyscf`) | Rendered, then executed by the backend Python interpreter |
| `step{N}.inp` templates (`orca`) | Passed to ORCA, which can invoke external programs (e.g. ExtOpt wrappers) |
| The YAML config | Selects engines and supplies the `executables:` paths that get invoked |

**Only run configs, templates, and example directories from a source you trust.**
A malicious workflow can do anything your user account can do. That is not a
vulnerability in ChemRefine — it is the nature of a job runner.

The practical rule: treat a downloaded ChemRefine project the way you would treat
a downloaded shell script, not the way you would treat a data file.

## What *is* hardened

These are boundaries ChemRefine actively defends. A way past any of them is a
bug worth reporting.

### The ExtOpt compute server

The `*-extopt` engines start a local HTTP server that ORCA drives for gradients.

- It binds **loopback only** (`127.0.0.1`) on a **kernel-assigned port**
  (`:0`), so concurrent jobs on one node never collide and nothing is exposed
  off-host.
- `/calculate` requires a **per-run bearer token** (`secrets.token_hex(32)`),
  compared with `secrets.compare_digest` — on the **encoded bytes**, because
  headers arrive latin-1-decoded and `compare_digest` refuses a `str` holding a
  non-ASCII character, which would answer a malformed token with a 500 instead of
  a 401. `/healthz` stays open for the run block's readiness probe.
- The token sidecar is written **`0600`** via `mkstemp` + rename, so it is never
  world-readable, even transiently.

The token is what matters on a shared HPC node: loopback is reachable by *any*
user on that node, so binding locally is not by itself access control.

### The workflow-builder GUI

The GUI can read local files, save workflows and start jobs. Anyone with a
valid session token has the access of the user running the GUI. Keep launch
links private and forward ports only to a trusted client.

- The server binds only to **127.0.0.1**. The desktop launcher asks the
  operating system for an available port. The browser CLI normally attempts
  a stable per-user port for SSH forwarding, then falls back to an available
  port if it is occupied. Use `chemrefine gui --port 0` to request an available
  port immediately.
- Every API request passes an authorization check before the handler runs.
  Ordinary API calls send a per-session secret from `secrets.token_urlsafe(32)`
  in `X-ChemRefine-Token`. Comparisons use `secrets.compare_digest` on encoded
  bytes. The page and static assets contain no session credentials.
- **Automatic launch** puts a separate random code in the URL fragment.
  The page removes the fragment and sends the code in `X-ChemRefine-Launch`
  on its initial `GET /api/bootstrap`. Only one request can redeem it, within
  120 seconds of startup. The server returns the actual session token in that
  response. The browser keeps it in tab session storage when available.
  API replies are marked `no-store`.
- **Manual launch** with `--no-browser` prints a private link containing the
  session token in its fragment. The CLI also prints a link over SSH or if
  no browser opens. Fragments stay out of HTTP request URLs. The link can
  remain in terminal scrollback, a clipboard or browser history. Avoid
  directing the terminal output into shared logs. The token expires when
  the server stops.
- **Use `--no-browser` on a shared machine.** An automatic browser launcher
  can expose its single-use code in a process argument before the page
  redeems it. Use the [SSH forwarding instructions](../workflow/builder.md#from-a-cluster)
  and open the manual link on your own machine.
- The native desktop window starts in private mode and exposes no Python
  methods to the page. It disables local file URLs and closes if it detects
  a foreign document. External HTTPS links open in the system browser.
  Keep all workflow files, templates and local software trusted. These
  precautions do not isolate a calculation from the operating system.
- **Host details** describes the machine serving the GUI. The server also
  checks host capabilities before accepting execution actions. Installed
  tools alone do not establish account access, remote availability or
  permission to run a job.
- The desktop IBM and cloud setup routes accept credentials only from the
  authenticated local desktop origin. API keys stay out of browser storage,
  workflow files, profile JSON, process arguments and server responses.
  The operating system's credential store protects saved keys. IBM checks
  and optional DigitalOcean and RunPod region lookups use fixed TLS endpoints.
  Cloud worker launch identities are configured separately. Connecting a
  provider does not grant permission to launch resources.
- The chat panel's **API key is held in the page and nowhere else**. It is typed into
  the panel, sent with each agent request, and never written to `localStorage`, to a
  URL, or to a log — unlike the provider and model beside it, which are remembered.
  It dies with the tab; `CHEMREFINE_LLM_API_KEY` stays the way to avoid retyping it,
  and a blank field falls through to it. A key that could not be an HTTP header (a
  newline, a NUL) is refused before it becomes an `Authorization:` one.
- The chat and its preflight make **outbound requests to an endpoint the request
  names**, carrying that key. That is the point of the feature — it is how a model is
  reached — but it means the GUI is not purely local once the panel is used, and the
  scheme is constrained to HTTP(S) at the one place every caller resolves through.

### Data at rest

- The step cache is **JSON, never pickle** — loading a cache file cannot execute
  code. This is a deliberate choice, not an accident of format.
- A **model checkpoint is code.** Every MLIP backend loads `model_path` through its
  library's own reader, and those readers unpickle: a checkpoint can carry an object
  whose reconstruction runs arbitrary Python, and it runs with the job's identity on the
  node that loads it. ChemRefine adds no check here because none is possible — the
  library decides what a checkpoint contains. Load only a checkpoint you would run as a
  script: one you trained, or one from a source you would install a package from.
- The YAML config is read with `yaml.safe_load`, so tags cannot construct
  arbitrary Python objects.
- Caches, manifests, ledgers, and sidecars are written **atomically** (temp file
  + rename), so an interrupted run never leaves a half-written file that a later
  `resume` would misread.

### Generated job scripts

**Every config value that reaches the generated SLURM script is refused at
config-load time if it contains `"`, `$`, a backtick, a backslash, a newline,
or a tab.** The first five would terminate a quoted string or introduce a
command substitution the job would then run; the tab breaks the one delimited
format the values ride — the job-array manifest is tab-separated. The
manifest's own path is handed to the array script as its first argument
(`sbatch … script.slurm <manifest>`), a channel that reserves no character,
rather than through `--export`, which sbatch splits on commas.

The engine-supplied runlog rows are held to the same rule a second time at
the moment they become bash: `job_log.bash_header` refuses any extra-field
value carrying those characters, so a row added by a future engine cannot
reopen the heredoc as a code path.

The rule is asked **twice**: once on the values as written, and again on the
paths after they are resolved. The second pass is not belt-and-braces — a
relative `output_dir` is anchored to the config file's own directory, so a
*parent directory name* can carry every character the rule refuses while the YAML
itself contains none. A config holding only `output_dir: ./outputs`, placed in a
directory named `$(...)`, otherwise reaches the generated script as
`export OUTPUT_DIR="…/$(...)/outputs"` — and bash substitutes inside double
quotes. That matters most on exactly the shared filesystem this page is about.

And it is asked a third time where a path becomes bash: the script builders
refuse the *resolved* directory they are about to interpolate. Both load-time
passes see the path as written and as anchored, with symlinks intact, and the
directory the script exports is the resolved one — so a symlink whose target
carries the character passes both, and only this third ask keeps it out of the
script. The render-time ask is the same placement the runlog rows have, for the
same reason: on the exact string bash receives, no route around the loaders
reaches the script.

The rule is attached to that property, not to a list of fields — a value that
reaches bash by a new route inherits it automatically:

| Value | Why it needs the rule |
| --- | --- |
| `template_dir`, `output_dir`, `scratch_dir` | interpolated into `export WORK_DIR=…` |
| `executables` | embedded raw in the runlog heredoc, which must stay unquoted so `$(hostname)` and `${SLURM_JOB_ID:-$$}` still expand |
| `operation` | the same heredoc — asked of the declared value when the config loads, and of the one the step resolves, declared or inferred from its template, where the header is written |
| `options.tensor_folder` (pyscf) | reaches `cp -r "…"` — and bash substitutes *inside* double quotes, so the quoting there is not protection |

Other values in those same lines are safe by construction and need no check:
`engine` must be a registry key, `step.name` is matched against a character
allowlist, `step`/`cores` are integers, `structure_id` is minted by ChemRefine,
a job's name is the stem of a path ChemRefine minted (or the allowlist-checked
step label plus a literal suffix), and `output_globs` is an engine constant.

Quoting alone is not the fix, and neither is quoting the heredoc: the expansion
around those fields is load-bearing. Refusing the character at the boundary is.

## Supply chain

Every release carries two artifacts beyond the package itself. **Build provenance**
(PEP 740 plus a GitHub attestation) says the wheel was built by this workflow from this
commit — verify it with `gh attestation verify`. A **CycloneDX SBOM** says what the
package brings with it: the release run installs the wheel built from that commit into an
empty environment and lists what the resolver picked. Reconstructing that from the version
floors in `pyproject.toml` after the fact gives the wrong answer, because the floors are
not what the resolver actually picked.

The files that reach an index are the ones the build job made. That job records their
checksums where no other job of the release run can write, and each publish job compares
the artifact it downloaded against them before it uploads anything.

### Managed backend environments are not hash-pinned

`chemrefine backends install <extra>` runs an ordinary `pip install` into the managed
environment. A compromised index could therefore reach a backend env.

This is an accepted risk rather than an oversight. Closing it means a hash-pinned
lockfile per MLIP extra, and those extras track torch and CUDA builds that publish
frequently — every upstream release would break every lockfile until regenerated, which
is recurring work with no one to absorb it. Two things bound the exposure: a managed env
holds only the backend and its dependencies, never credentials or job data, and
`build_backend_env` installs the *same* ChemRefine source as the orchestrator driving it
(pinned by version for an index install, by URL or commit for a direct one, editably for
an editable one), and every run checks that it still does, so the package itself cannot
be substituted.

If you need the guarantee, provision the environment yourself with your own pinned
requirements and point the step at it with `options.backend_python`.

## Reporting

Report vulnerabilities privately via
[GitHub Security Advisories](https://github.com/sterling-group/ChemRefine/security/advisories/new).
See the [security policy](../security-policy.md) for supported versions.
