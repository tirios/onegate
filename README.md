# onegate

One controller, many workers, one gate.

A Claude Code session (the controller) plans the work and writes one complete brief per job. A worker model, OpenAI's Codex CLI for now, does the job. Between them sits the gate: a wrapper (`cx/cx.py`) that every job passes through on the way in and on the way out.

## What the gate does

Think of a contractor working in one room of a house. The gate decides which room, locks the rest, and inspects the work before anyone signs it off.

**On the way in, it sets up the room.**

- The worker can work only in the one folder the job is for. The rest of the machine is closed to it, for reading as well as writing, apart from what it needs to run (Codex's MXC sandbox on Windows; the folders a job may use are listed in `allowed_dirs.txt`, and extra folders can be opened read-only with `--read`).
- A short list of sensitive paths stays closed even inside that folder (`never_open.txt`, for files such as `.env`).
- The worker cannot see the controller's keys or tokens (they are kept out of the worker's shell environment).
- The internet is off unless the job asks for it (`--net`).
- Before trusting any of this, the gate tests the locks on this machine by having a worker try each one. If any lock fails, no job runs (`cx.py selftest`; a run will not start without a recent passing result).

**On the way out, it checks the work itself instead of taking the worker's word.**

- It runs the job's own test after the worker has stopped, so the worker cannot change the test to pass it (`--accept "CMD"`).
- It checks that files the worker was told not to touch are unchanged (`--protect GLOB`, compared by SHA-256 hash).
- It flags a change bigger than the job allowed (`--budget-lines N`).
- It fails the run if the worker wrote to the controller's own settings files, which the next Claude Code or Codex session in that folder would otherwise obey (`.claude/`, `.mcp.json`, `CLAUDE.md`, `AGENTS.md` and git hooks).
- It hands the controller a short receipt: whether the job is done, what failed, and what the worker says it did not do or did not check (at most 1,500 characters on every exit path; the worker's full report and logs stay on disk in the run folder).

In short: the worker works in a locked room, and the gate, not the worker, says whether the work passed.

The Antigravity CLI (Gemini) is planned as a second worker. The gate is the same for every worker.

onegate is a personal side project. It is not affiliated with, funded by or endorsed by any employer or other organisation. It started as a way to move builds, sweeps and independent checks off one subscription's allowance and onto another's, without the controller reading everything back.

The short receipt and follow-ups by explicit session id follow [PeterSR/claude-code-codex-subagent](https://github.com/PeterSR/claude-code-codex-subagent). [docs/evidence.md](docs/evidence.md) lists the other designs and studies it draws on.

## Status

- **Windows only.** The sandbox is Codex's MXC backend on Windows 11.
- **Tested on one machine:** Windows 11 25H2, Codex CLI 0.172.0 on a ChatGPT Pro plan, Python 3.12, Claude Code. [docs/testing.md](docs/testing.md) lists what was tested and what was not.
- **Not tested** on macOS, Linux, Windows 10, other Codex versions or other plans.
- **The Antigravity adapter is not started.** [docs/operating-model.md](docs/operating-model.md) says what an adapter has to provide.
- **Licence:** MIT. See [LICENSE](LICENSE).

## What is in it

| Folder | What it holds |
|---|---|
| `cx/` | The wrapper, `cx.py`: the gate and the Codex adapter, with its tests, the report contract, the brief template, the worker rules and example policy files. Standard library only. |
| `claude/` | Two Claude Code agents. `codex-worker` passes one job to Codex and returns its receipt; `codex-reviewer` checks a finished job against its brief. `install_agents.py` copies them into a project with this install's paths filled in. |
| `templates/` | `CLAUDE-section.md`, the controller's rules for a project's `CLAUDE.md`. |
| `dashboard/` | Optional. A live local page of the channel: briefs, work in progress, waits, reports and the controller's checks. Read-only, loopback only, behind a token that changes on every start, with a demo mode on invented data. |
| `docs/` | [The operating model](docs/operating-model.md), [the wrapper reference](docs/reference.md), [the evidence behind the design](docs/evidence.md) and [what was tested](docs/testing.md). |

## Quick start

You need:

- Windows 11 with the MXC sandbox: 25H2 build 26200.9278 or later, or 24H2 build 26100.9278 or later;
- Python 3.12 or later (tested with a per-user install under the home folder);
- Node.js, and the Codex CLI installed with npm into its default global folder (`%APPDATA%\npm`), or `CX_CODEX_JS` set to the full path of its `codex.js`;
- a ChatGPT plan that includes Codex.

The commands below are for PowerShell. Where a path holds `you`, put your own user name, or use `$env:USERPROFILE` as the commands do.

**1. Install and log in to the Codex CLI.**

```powershell
npm install -g @openai/codex
codex login
```

**2. Get the code and run the offline tests.**

```powershell
git clone <this repository> $env:USERPROFILE\tools\onegate
cd $env:USERPROFILE\tools\onegate
python -I -B -X utf8 cx\test_cx.py
```

The tests need no network and no Codex login. A few tests of bad arguments print usage messages on the way; the last line, `OK`, is what counts.

**3. Say where workers may go.**

```powershell
Copy-Item cx\allowed_dirs.example.txt cx\allowed_dirs.txt
Copy-Item cx\never_open.example.txt cx\never_open.txt
notepad cx\allowed_dirs.txt
notepad cx\never_open.txt
```

`allowed_dirs.txt` lists the folders a job folder may sit inside, as full paths. `never_open.txt` lists paths no worker may read, even inside its job folder: add your own secret files there, such as dotenv files. Both files stay out of git while they stay in `cx\`. The wrapper always refuses AppData and the dot-folders under your home folder, and closes its own checkout and its lab to workers.

**4. Prove the sandbox.**

```powershell
python -X utf8 cx\cx.py selftest
```

The self-test runs a probe in three modes (work, check, and work with network), once without a model and once through a real model call at low effort. Both must give the expected result on every check. A check whose target does not exist on this machine, such as a missing `.ssh` folder, is reported as untested. It takes a minute or two and three short calls on your plan. A run refuses to start without a passing self-test for the installed Codex version and settings, and runs it again after seven days.

**5. Run a first job.**

```powershell
New-Item -ItemType Directory -Force $env:USERPROFILE\codex-scratch\hello, $env:USERPROFILE\codex-lab\briefs
Set-Content $env:USERPROFILE\codex-lab\briefs\hello.md "# Goal`n`nCreate hello.txt holding the single line: hello`n`n# Done when`n`nhello.txt exists.`n"
python -X utf8 cx\cx.py run --dir $env:USERPROFILE\codex-scratch\hello --brief $env:USERPROFILE\codex-lab\briefs\hello.md --name hello --accept 'if (-not (Test-Path hello.txt)) { exit 1 }'
```

This needs `C:\Users\you\codex-scratch` in `allowed_dirs.txt`, as in the example. The wrapper prints a receipt: the worker's status and short fields, then the facts it checked itself (the acceptance command's exit code, the change size and whether review is suggested). It exits 0 only when the worker reports done and no hard fact failed: a failed acceptance command, a changed protected file, a change to the controller's own files in the job folder, or integrity that could not be checked makes it exit 1. Everything else is in the run folder under `%USERPROFILE%\codex-lab\runs\`.

**6. Connect Claude Code.**

```powershell
python -X utf8 claude\install_agents.py --project $env:USERPROFILE\projects\my-app
```

Then add the rules in `templates/CLAUDE-section.md` to that project's `CLAUDE.md`, so the controller knows how to brief, read receipts and accept work.

**7. Optional: watch the channel.**

```powershell
python -I -B dashboard\server.py --demo
```

The server prints a private address with a token that changes on every start; open that address. Every other request is refused. Without `--demo` the page reads your lab live.

## How a job goes

1. The controller writes one complete brief from [`cx/BRIEF-TEMPLATE.md`](cx/BRIEF-TEMPLATE.md): Goal, Context, Constraints, Done when, Budget, Output.
2. The worker does the job inside its folder, keeps its audit trail on disk and ends with the JSON report in [`cx/report.schema.json`](cx/report.schema.json).
3. The controller reads the receipt, never more than 1,500 characters.
4. It accepts on the facts, or runs `cx.py review RUN` and hands the packet to a fresh reviewer when the receipt suggests it.
5. A follow-up resumes the same worker session by its id, with only the new question. Three rounds at most, then a fresh brief or the owner.
6. Anything that needs wider access is prepared by the worker and run by the controller after review.

The reasons for each step, and the studies behind them, are in [docs/evidence.md](docs/evidence.md).
