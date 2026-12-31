# TXO Python skeleton

A small, working starting point for a TXO Python repo that calls APIs. Copy it, rename one package, and you
have the patterns in place before the first line of your own code:

- **`org_id` and `env_type`** are the two mandatory arguments of every script. They pick the config files and
  are on every line in the log file.
- **Configuration in layers, checked by schema.** A missing key or file stops the script with a message that
  names it. No value has a default in code.
- **A logger that will not run unredacted.** Without its redaction file it refuses to start. Redaction works
  by pattern (`config/log-redaction-patterns.json`), so it is as good as its patterns: do not log a secret on
  purpose, and add a pattern when you meet a new shape.
- **API behaviour included.** Timeouts, retries, backoff, jitter and a rate limit come from configuration. A
  client cannot be built without them.

The rules behind this live in `txo-ai` (the Python setup ADR and the Python hard rules). This repository holds
no AI material: a repo started from it gets `ai/` and `CLAUDE.md` from the latest `txo-ai`.

## Start a repo from this skeleton

Needs Python 3.14 or later, [uv](https://docs.astral.sh/uv/) and, for the binary file types in `.gitattributes`, git-lfs.

1. Copy what git tracks into the new repo — from a clean clone: `git archive HEAD | tar -x -C <new-repo>`.
   (A plain copy also brings `.venv/` and the tools' caches; leave those behind.)
2. Rename the example, everywhere it is named:
   - the directory `src/example_app/`;
   - `pyproject.toml`: `name`, and `packages` under `[tool.hatch.build.targets.wheel]`;
   - `src/<your_app>/__main__.py`: `APP`, the logger's name, the import and the docstring;
   - the imports in `tests/`;
   - `.idea/txo-python-template.iml` and its line in `.idea/modules.xml`.
3. Make the secrets file for the demo deployment (it is ignored by git):
   `cp config/templates/org-env-config-secrets_example.json config/demo-test-config-secrets.json`
4. `uv sync`, then `uv run pytest -q` and `uv run ruff check .` — both must be clean before you change anything.
5. `uv run python -m example_app demo test --dry-run` — builds config, logging and the client, calls nothing.
6. For AI-assisted work, bring in `ai/` and `CLAUDE.md` from `txo-ai` now.
7. If the repo will use beads, follow `txo-ai`'s new-repo runbook (`process-beads-new-repo`). The lines that keep
   the beads database and its machine-local files out of git are already in `.gitignore`; the runbook's hygiene
   step verifies them.

## What is where

```
pyproject.toml  .python-version  uv.lock
packages/txo-core/     the shared code and its tests — see below
src/example_app/       the example: one API worker, started through the runner
tests/                 smoke tests of the checked-in config and the example
config/
  global-config.json            what holds for this repo, checked in
  demo-test-config.json         one deployment: org "demo", environment "test"
  logging-config.json
  log-redaction-patterns.json
  templates/                    copy these to make a new deployment's files
schemas/               one schema per config file
data/  files/          tracked: input you keep
output/                tracked: results worth keeping
generated_payloads/    not tracked: what a run built to send
logs/  tmp/            not tracked
sidecars/              special cases to copy when needed (OData) — not part of the core
scripts/               tracked, on trial: loose scripts beside the app — here to see whether it gets used
code_inspection/       not tracked: PyCharm's inspection results, kept apart
```

**Tracked or not is decided inside the directory, never in the root `.gitignore`.** A directory whose contents
stay out of git holds a `.gitignore` of its own with two lines, `*` and `!.gitignore`. So every directory is in
git and visible on GitHub, and no line elsewhere can hide one. To make a new directory of that kind, copy the
file. `output/` has none: what a script saves there is kept, so save throwaway results to `tmp/`.

Add a directory when the repo needs it, not before.

## Configuration

Three files are merged, later over earlier, key by key:

| File | Holds | In git |
|---|---|---|
| `config/global-config.json` | what is the same for every deployment of this repo | yes |
| `config/{org}-{env}-config.json` | one deployment | yes, unless it holds a secret |
| `config/{org}-{env}-config-secrets.json` | secrets, flat | **never** |

Each secret reaches the code with an underscore in front: `example-api-key` is read as `config["_example-api-key"]`.

### API behaviour: a base with overrides

`script-behavior.api` in `global-config.json` is the base every API starts from. All eight settings are
required there. An API that behaves like the rest is not mentioned anywhere else. One that differs states only
its difference:

```json
"script-behavior": {
  "parallel-workers": 1,
  "api":  { "timeout-seconds": 60, "max-retries": 5, "backoff-seconds": 2.0, "backoff-max-seconds": 120,
            "jitter-min-factor": 0.7, "jitter-max-factor": 1.3, "requests-per-second": 5, "burst": 5 },
  "apis": { "clockify": { "requests-per-second": 10, "burst": 10 } }
}
```

A misspelled setting is refused, and so is a misspelled API name: a name under `apis` must be one the repo
declares under `endpoints`. When a client is built, one log line says which values it got and which of them
are overrides.

What the client does with them:

- GET, PUT and DELETE are retried on 429, 500, 502, 503, 504, timeouts and connection errors.
- **POST and PATCH are retried only on 429.** A POST that timed out may have succeeded; sending it again
  creates a duplicate. The error says the outcome is unknown; the caller decides.
- `Retry-After` is honoured, and one longer than `backoff-max-seconds` is an error rather than a long sleep.
- A client sends its credentials to its own host only. An absolute URL to another host — from a next-page
  link or a config value — is refused.
- One slow operation can have its own timeout: `client.post_json(url, payload, timeout_seconds=...)`, with the
  number read from configuration.

## Logging

A module asks for a logger the standard way and never sets anything up:

```python
import logging
log = logging.getLogger(__name__)
```

The runner sets logging up once. Every line in the log file then carries the app name and a context (the
console shows the context without the app name):

```
2026-12-29T14:03:07.123Z WARNING  example-app [demo-test → example] txo_core.http: GET items: HTTP 503 — retrying in 2.1s
```

- `demo-test` is where the run came from: `org_id` and `env_type`, set by the runner.
- `→ example` is where a call went: the client's `target`, there for as long as the call lasts. Give a client
  the label a reader of the log needs, for Business Central the environment and company.
- Your own code can add to it: `with log_context(batch=3): ...`, or `set_context(...)` for the rest of the run.

An error from a call names its target too (`[→ example] GET … HTTP 404`), because it is logged after the
call has ended.

The logger also works with none of this — a test or a small tool calls `setup_logging(paths, app="my-tool")`
and logs. Its `logging-config.json` then names its file with `{app}` only; the one shipped here uses
`{org_id}` and `{env_type}`, which the runner sets. What the logger never does is run without
`config/log-redaction-patterns.json`.

## Working over several environments at once

```python
from txo_core.parallel import run_parallel

outcomes = run_parallel(environments, work, max_workers=config["script-behavior"]["parallel-workers"])
```

Each worker keeps the run's context and its own target; lines from two environments never carry each other's
label. One environment failing does not stop the others — and does not pass unnoticed: when all are done and
any failed, `run_parallel` raises `PartialFailure` (it carries every outcome). A script that means to go on
after a failure catches it and says why.

## Files and directories

Load and save JSON and text by directory name and file name — never by a hand-built path:

```python
from txo_core.files import load_json, save_json
from txo_core.paths import Dir

customers = load_json(paths, Dir.DATA, "customers.json")
save_json(paths, Dir.OUTPUT, "report.json", report, utc_suffix=True)   # output/report_2026-12-29T143045Z.json
```

`utc_suffix` is always stated. `True` keeps every run's file apart; `False` means this name is the latest
result and replaces the one before. `Dir.OUTPUT` is tracked in git; `Dir.TMP` and `Dir.GENERATED_PAYLOADS` are not.

The standard directory names are in one place, `Dir` in `packages/txo-core/src/txo_core/paths.py`. **A repo
that needs a directory of its own does not edit the core.** It declares its names the same way in its own
code, and uses them wherever a `Dir` is used:

```python
# src/<your_app>/dirs.py
from enum import StrEnum

class AppDir(StrEnum):
    PAYLOADS = "payloads"

save_json(paths, AppDir.PAYLOADS, "order.json", order, utc_suffix=False)
```

A bare string (`"payloads"`) is refused, so every directory a repo uses is named in one of two places.

## Waiting for a long-running operation

Some APIs answer "accepted" and finish later. One small function, called only where a script needs it:

```python
from txo_core.wait import WaitPolicy, wait_until

def status() -> dict | None:
    reply = client.get_json(f"imports({import_id})")
    return reply if reply["state"] in ("Completed", "Failed") else None    # None = not yet

result = wait_until(status, what=f"import {import_id}",
                    policy=WaitPolicy.from_config(config["script-behavior"]["wait"]))
```

How often it asks and when it gives up come from `script-behavior.wait`. Giving up is an error, not a quiet
return. There is no `async`/`await` here: the code is synchronous, and several things at once go through
`run_parallel`.

## When something goes wrong

Every error says what went wrong, with the name or value at fault, and how to fix it:

```
CRITICAL example-app [demo-test] txo_core.runner: ConfigError: Missing mandatory file: …/config/demo-test-config-secrets.json
CRITICAL example-app [demo-test] txo_core.runner: How to fix: Copy the matching *_example.json from config/templates/ to config/demo-test-config-secrets.json and fill it in.
```

When you raise one yourself, say both: `raise ConfigError("what, with the value", fix="what to do")`.

## Sidecars: special cases, outside the core

`sidecars/` holds one file per special case, each with its instructions at the top. Nothing imports them. A
repo that needs one copies that file into its own `src/<your_app>/`, and from then on it is the repo's code.
They are tested here, so each is known to work with the current `txo-core`.

- `sidecars/odata.py` — for an OData API (Business Central, Dynamics 365): a `$filter` with values quoted
  correctly, paging by `@odata.nextLink`, and the `$metadata` document with its collections.

## txo-core

`packages/txo-core/` is the shared code. It raises and never exits or prints; only the runner turns an error
into an exit code (0 ok, 1 other, 2 config, 3 security, 4 API).

Each module does one thing, and depends only on modules above it in this list:

| Layer | Module | What it is for |
|---|---|---|
| 1 Foundation | `errors` | every error, each with how to fix it |
| | `paths` | the project's directories by name (`Dir`) |
| 2 Run | `context` | `org_id` and `env_type` from the command line |
| | `config` | the three config layers, checked by schema |
| | `logs` | logging set up once, redacted, with the context bag |
| 3 Work | `files` | load and save JSON and text |
| | `auth` | API key, OAuth client credentials |
| | `http` | the API client and its behaviour |
| | `wait` | waiting for a long-running operation |
| | `parallel` | the same work over several items at once |
| 4 Start | `runner` | the entrypoint: arguments, logging, config, exit code |
| 5 Yours | `src/<your_app>/` | uses any of the above; nothing above uses it |

```mermaid
graph TD
    app["src/&lt;your_app&gt;"] --> runner
    app --> http & auth & files & wait & parallel
    runner --> config & context & logs
    http --> logs
    wait --> logs
    files --> paths
    logs --> config
    config --> context & paths
    http & auth & wait & parallel & files & config & logs & paths --> errors
```

**This repository is its home.** A repo started from the skeleton holds a copy. Improve it here, with a test,
and carry the change to the copies — until it has stayed the same long enough to be promoted to an installed
package. Do not put code for one downstream system (Business Central formats, Excel output) into it.

## What is not here

Excel and CSV handling, SOAP, and helpers for one downstream system. A repo that needs them carries its own.
What several repos need but the core should not know becomes a sidecar.

## What PyCharm files are in git

Shared and tracked: `.idea/inspectionProfiles/`, `vcs.xml`, `modules.xml` and the `.iml` — and
`codeStyles/` and `runConfigurations/` when a repo makes them. Per person or per machine and ignored: `workspace.xml`, `shelf/`, `tasks.xml`,
`usage.statistics.xml`, `dictionaries/`, `dataSources/`, `httpRequests/`, and `misc.xml` (it holds the name of
the interpreter on your machine).
