# What the dashboard reads

The live dashboard reads the lab folder named by `CX_LAB`, or `%USERPROFILE%\codex-lab` by default. Demo mode reads `fixtures\lab` in this project. The dashboard only reads it. It never writes, moves or deletes anything there.

A Claude Code session hands a job to OpenAI's Codex CLI through a wrapper script (`cx.py`). The wrapper writes the files below. The **brief** is Claude's message to Codex; the **report** is Codex's answer; **fenced checks** are Claude running commands inside the same sandbox afterwards to check Codex's work.

## `runs\<run>\` (one folder per job)

Run names look like `20000101-090000-format-list`: `YYYYMMDD-HHMMSS-tag`, sometimes with a `-2`, `-3` suffix. A resumed job is a new run whose tag starts `resume-`.

| File | Written | Holds |
|---|---|---|
| `brief.md` | at the start | Claude's brief, Markdown |
| `start.json` | at the start (newer runs only) | the same fields as `meta.json` minus the outcome ones |
| `events.jsonl` | while Codex works, one JSON object per line | Codex's event stream (below) |
| `stderr.txt` | while Codex works | Codex's log; may hold OpenAI's retry waits (below) |
| `last.md` | at the end (may exist empty earlier) | Codex's report: Markdown, or JSON when the job asked for a schema |
| `meta.json` | at the end | the outcome (below) |
| `pid`, `wrapper.log` | detached runs only | process id of the running wrapper; its console output |

A run is **running** when it has no `meta.json` yet. A crashed run also has none, so treat a run with no `meta.json` and no file changed in the last 20 minutes as **stopped**.

### `meta.json` fields (older runs lack some; never assume one is present)

`name`, `mode` (`work` may edit files; `check` is read-only), `dir` (the job folder), `model_asked`, `model` (the one that answered; differs when the wrapper fell back), `effort` (`low` .. `ultra`), `read` (extra folders), `search`, `net` (booleans), `schema`, `closed`, `patterns`, `codex_version`, `flags_hash`, `started`, `ended` (ISO local time, no zone), `outcome` (`exit`, `timeout`, `capacity`, `stalled`, `throttled`, ...), `exit_code`, `seconds`, `completed` (bool), `thread` (Codex session id), `usage` (`input_tokens`, `cached_input_tokens`, `output_tokens`, `reasoning_output_tokens`), `commands`, `commands_failed`, `changed` (files changed, or null), `errors` (list of strings), `notes` (list: earlier tries that stalled), `waits` (list of strings such as `OpenAI asked for a 282 s wait (429 Too Many Requests) on gpt-6.2-sol`), `plan_usage` (string such as `weekly 1.0% used, resets Mon 03 Jan 11:01`, or `not recorded for this run`), `resumed_from` (run name), and `claude` (newer runs): `{"session": "<Claude Code session id>", "child": bool, "effort": "max"}` or null.

A run succeeded when `outcome == "exit"`, `exit_code == 0` and `completed` is true.

### `events.jsonl`

Event `type` values: `thread.started` (`thread_id`), `turn.started`, `item.started`, `item.completed`, `turn.completed` (`usage`), `turn.failed`, `error` (`message`). Items (`item.type`):

- `agent_message`: `text`, Codex talking (the last one is usually the report).
- `command_execution`: `command`, `aggregated_output`, `exit_code`, `status`. A command Codex ran in its sandbox.
- `file_change`: `changes` (list of paths with a kind). Codex edited files.
- `web_search`: `query`, `action`.
- `error`: `message`. Mostly harmless sandbox warnings printed at start (about eight per run, beginning `Deny-read glob`); do not show them as failures.

Events carry no timestamps. For a running run, order is all you have; the file's modification time says when the last one arrived.

The dashboard uses the event file's modification time to initialise Codex step recency. Later scans retain that time until the parsed steps change. Historical step times stay within the recorded run. Claude recency uses the latest brief start, resume start or dated fenced check.

Hourly token readings use input plus output once per run. Cached input and reasoning output are already included. A finished run contributes at its recorded end. An unfinished run contributes when its event usage changed. The dashboard cannot place individual tokens within a run. Its circulation gives each reading a linearly decreasing weight over the following hour.

Live stream speed uses the positive change in event file size divided by elapsed monotonic time between scans. This includes bytes beyond the event parsing limit. The initial scan establishes the baseline. Unchanged and shrinking logs give a zero rate. Demo stream speed uses the bytes of the replay's serialised step events released in the preceding second.

### OpenAI's waits, in `stderr.txt`

Codex logs a line when OpenAI refuses a request and names a wait. Match it with these patterns (strip ANSI colour codes first):

```
retrying sampling request \((\d+)/(\d+) in ([0-9.]+)(ms|us|µs|s)\)
last status: (\d{3}(?: [A-Za-z][A-Za-z ]*[A-Za-z])?)
```

For example `retrying sampling request (1/5 in 282.0s)... last status: 429 Too Many Requests`. While Codex waits it shows nothing on its event stream, so a wait explains a quiet running run.

## `ledger.csv`

One row per finished run: `ended,run,mode,model,effort,seconds,input_tokens,cached_input_tokens,output_tokens,reasoning_output_tokens,outcome`.

## `selftest.json`

The sandbox's last self-test: `ok` (bool), `when`, `codex_version`, `flags_hash`, `selftest_version`, `results` (per mode: `outcome`, `seconds`, `model`, `checks` as `{name: "pass (blocked: PermissionError)" ...}`, `fenced`). Runs refuse to start unless it passed within seven days for the installed Codex version.

## `fenced.jsonl`

One line per check Claude ran inside the sandbox: `when`, `dir`, `mode`, `net`, `read`, `command` (first 300 characters), `exit` (null when it timed out), `seconds`, `claude` (as above). Match checks to runs by `dir` and time: a check in a run's folder after its `ended` belongs to that run.
