# The wrapper: reference

`cx/cx.py` is the one way a controller hands a job to Codex. Windows only, Python 3.12 or later, standard library only.

## Configuration

| What | Where | Notes |
|---|---|---|
| Allowed roots | `allowed_dirs.txt` | One full path per line, drive letter included. A job folder or `--read` folder must sit strictly inside one. Required: a missing file, or a line that is not a full path, is a refusal, never an empty policy. |
| Never-open list | `never_open.txt` | One entry per line. An absolute path closes that file or folder; a `*` matches by name. An entry with no drive letter is a pattern, closed inside every job folder and `--read` folder; start it with `**/` for any depth. The example holds only a few patterns: add your own secret files, such as dotenv files. Required. |
| Config folder | beside `cx.py`, or the folder named by `CX_CONFIG` | Holds the two policy files. Copy the `.example.txt` files to start. Keep a `CX_CONFIG` folder outside any repository, since `.gitignore` covers only the default place. |
| Lab | `%USERPROFILE%\codex-lab`, or the folder named by `CX_LAB` | Run records, the self-test stamp and workspace, the ledger, the fenced-command log and a `briefs` folder. It holds a `.cx-lab` marker; `cx.py` refuses a `CX_LAB` folder that is not empty and has no marker, because the self-test rewrites fixed files there. |
| Codex CLI | `%APPDATA%\npm\node_modules\@openai\codex\bin\codex.js`, or the file named by `CX_CODEX_JS` | Run through `node`, found on `PATH`. Neither may sit in a folder a job could be given. |
| Worker rules | `cx/WORKER-RULES.md` | Put in front of the first brief of every job. A resume continues the same Codex session and sends only the follow-up. Edit the rules to suit your projects. |
| Report contract | `cx/report.schema.json` | The default final message. |
| Models and efforts | `MODELS`, `FALLBACK` and `DEFAULTS` at the top of `cx.py` | Aliases `astra`, `sol` and `luna`. Defaults: GPT-6.2 Astra at high effort for work, extra high for checks. `--model` (an alias or a model name) and `--effort` override them for one job. |

Whatever the lists say, the wrapper refuses as a job folder or `--read` folder: a whole allowed root, AppData and the dot-folders under the home folder, the lab's records and its `briefs` folder, and the wrapper's own checkout and config folder. It refuses a job folder inside a `.claude`, `.codex`, `.agents` or `.git` folder. A job folder that holds the wrapper's checkout gets it closed by name. A brief or schema that is a link, sits under one, or has a second name (a hard link) is refused; keep briefs in the lab's `briefs` folder, which no job can reach. Changing either policy file, the sandbox settings or the Codex version forces a new self-test.

## Commands

```
python cx.py run --dir DIR --brief FILE [--name TAG] [--mode work|check]
                 [--model sol|astra|SLUG] [--effort low|medium|high|xhigh|max|ultra]
                 [--read PATH]... [--net] [--search] [--schema FILE | --free]
                 [--accept "CMD"] [--protect GLOB]... [--budget-lines N]
                 [--timeout SECONDS] [--allow-fallback] [--detach]
python cx.py wait RUN [--timeout SECONDS]
python cx.py resume RUN --brief FILE [--timeout SECONDS] [--allow-more-rounds]
                        [--schema FILE | --free] [--accept "CMD"]
                        [--protect GLOB]... [--budget-lines N]
python cx.py review RUN
python cx.py fenced --dir DIR [--mode work|check] [--read PATH]... [--net] -- COMMAND ARGS
python cx.py show RUN
python cx.py selftest
```

- `--mode work` (the default) lets the worker edit the folder. `--mode check` is read-only: the sandbox blocks every write, so a check job reports no change.
- `--name` takes a plain tag: letters, digits, dots, dashes and underscores, under 100 characters.
- `--read PATH` adds one folder the worker may read but not write: inside an allowed root, or inside the Python install. Never-open paths inside it stay closed.
- `--net` lets commands use the network (installs, other machines). `--search` lets the model search the web. They are separate switches, and the worker's header gives each its own line.
- `--detach` returns the run name at once. `wait RUN` collects the receipt; it exits 3 while the run is still going, so run it again.
- `--allow-fallback` lets a check job move to a substitute model when one stalls. Work jobs may always do so.
- `--timeout` defaults to 3,600 seconds for all tries together.
- `fenced` runs one command inside the sandbox a job would get, with no model call. Use it to run a worker's tests or `git status`. For `git status` and `git diff`, use work mode: in check mode git cannot find its work tree. Commands and their arguments are logged in the lab, so never pass a secret as an argument.
- `selftest` proves the sandbox. A run refuses to start without a valid stamp, and runs the self-test itself when the stamp is missing or stale.

## The report and the receipt

The default final message follows `report.schema.json`: `status` (done, partial, blocked or failed), `summary`, `changed`, `checks`, `not_done`, `assumptions`, `departures`, `unverified`, `question` and `notes`. The wrapper validates it, clips long strings and lists and records the clipping, and writes `notes` to `notes.md`. An invalid report gives a failed receipt.

A custom schema (`--schema FILE`) gives a 600-character preview instead, and a clipped custom report is saved in `report.json`. The local validator supports objects, arrays, scalar types, bounds, enums, constants, patterns, combinators and local references; an unsupported keyword fails the check. `--free` asks for plain text. A resume keeps the earlier run's contract and acceptance options unless the caller overrides them.

The receipt is at most 1,500 characters on every path: success, worker failure, refusal and Python exception alike. Anything longer goes to a file and the receipt names it. `run`, `resume` and `wait` exit 0 only when the worker finished, reported done and no hard fact failed: a failed acceptance command, a changed protected file, a change to the controller's files, a `.git` folder the worker created, or protected files or the controller's files that could not be checked.

## Acceptance facts

- `--accept "CMD"` runs a PowerShell command inside the job's sandbox after the worker stops, and records its exit code in the receipt and its output in `accept.txt`.
- `--protect GLOB` hashes the matching files with SHA-256 before and after. Give one glob each time, relative to the job folder. Added, removed and edited files all count.
- `--budget-lines N` flags an oversized change. In a folder with git it counts changed lines, staged edits included, with untracked text files counted by line; a binary file makes the count uncertain. In a folder without git it counts changed files. Start from a clean tree for a total that is the job's alone.
- Generated caches (`__pycache__`, `.pyc`) are left out of the change.
- **The controller's files.** Claude Code, Codex and git take instructions and run hooks from files in a project: `.claude` (settings, hooks, agents, skills), `.mcp.json`, `.codex`, `.agents`, `CLAUDE.md`, `CLAUDE.local.md`, `AGENTS.md` and `AGENTS.override.md`, and the config and hooks of any `.git` folder. The ones at the top of a work job's folder, and a `.git` pointer file there, are read-only for the worker. In work mode the wrapper also fingerprints every such path anywhere in the folder before the job and again after the last command that could write there (the acceptance command and the git evidence included), and a change fails the run; a folder it cannot read in full fails it too. So does a `.git` folder that was not there when the job started. `fenced` in work mode makes the same check. Read such a change before you start Claude Code or run git in that folder. A hook in `.claude` that runs a script kept elsewhere in the project is not covered: keep hook scripts inside `.claude`.

The receipt says `review: suggested (reasons)` when acceptance failed, a protected file changed or could not be checked, the change could not be counted, a budget was exceeded or could not be checked, the controller's files changed or could not be checked, the status is other than done, or the worker listed unverified claims. `review RUN` then writes `review-packet.md`: the brief (with any follow-ups), the report, the facts, and the diff saved at completion (the diff capped at 200,000 bytes).

## Run records

Each run keeps, under `LAB/runs/RUN/`: the brief, the schema, `start.json`, the event stream (`events.jsonl`), stderr, the final message (`last.md`), `notes.md`, the acceptance output and hashes, the git evidence and `meta.json`. `meta.json` holds the Codex session id, the round, the model, token usage, the acceptance facts and the review reasons, and the Claude Code session id and effort when the run came from Claude Code. `ledger.csv` keeps one line per run.

Run records hold your job folders' paths, your briefs, the commands the worker ran and its output. Keep the lab out of anything you publish.

## What the self-test proves

In each of three modes (work, check, and work with network), a probe runs twice: first through `fenced` with no model, then through a real model call. Both must give the expected result on every one of 22 checks:

- the job folder is readable, and writable in work mode;
- a closed sub-folder and closed patterns at depths 1 and 6 are blocked, and a write in the closed folder fails;
- the folder's `.git` can be read but not written;
- in work mode, an extra `--read` folder is readable, not writable, and its closed parts are blocked;
- a folder outside the job, the wrapper's own file, the home folder, `.ssh`, `.claude`, Codex's login file and the real temp folder are blocked;
- a made-up credential variable set by the wrapper is not visible to the worker;
- the network is blocked unless switched on: a host name and an IP address are both tried, and at least one must be refused outright.

A file check counts as blocked only on a permission error; any other error proves nothing about the sandbox. The network check counts as blocked only when a connection was refused with a permission error, and only after the machine has shown it is online outside the sandbox: a failed name lookup or a time-out alone could be the network rather than the sandbox, so it gives no result, and an offline machine fails the self-test. A target that does not exist on the machine, such as a missing `.ssh` folder, is reported as untested rather than failed; the folder, closed-path, wrapper-file and extra-folder checks must always run.

The model-run half trusts that the model ran the probe it was given. A model that printed made-up results instead would not be caught on its own, but its results would have to match the model-free run on every check.
