# Claude ⇄ Codex

A local view of the handoff from Claude Code to Codex, the work in progress, the returned report and Claude’s follow-up checks. Requires Python 3.12 and a modern desktop browser.

## Run

From this folder, start the live dashboard with bytecode writes disabled.

~~~powershell
python -I -B server.py
~~~

Open the full URL printed in the terminal in a browser on this machine. That URL is the only way to sign in. Keep it private. The browser receives a session cookie and redirects to the page without the token. After a restart, open the newly printed URL.

The live dashboard reads the folder set by `CX_LAB`, which defaults to `%USERPROFILE%\codex-lab` when unset. To choose another lab or port, use `python -I -B server.py --lab "C:\example\lab" --port 5200`.

For an offline demonstration, run the command below and open the URL it prints.

~~~powershell
python -I -B server.py --demo
~~~

Demo mode reads the bundled fixtures. It replays the retry-window handoff in memory over 72 seconds. The demo clock starts on the fixture day. A long OpenAI wait counts down at six times real speed so the loop can show the report and Claude’s check. The final phase releases the steps of an invented resumed run from its recorded parent. The DEMO chip identifies this view. Both modes accept an explicit port, including zero to let the operating system choose. The server prints its address at startup. Press Ctrl+C to stop it.

## Read the channel

Claude and Codex sit inside two circular nuclei. Their halo rings breathe quickly just after an action and settle over half an hour. Claude responds to briefs, resumes and checks. Codex responds to steps. Each handoff grows a tendril. Resumes fork from their recorded parent, including parents from an earlier day. Earlier work fades towards a faint outline. Step buds use output characters for commands, file counts for edits and text length for messages and searches. Each bud identifies a distinct step. Its position carries no timestamp. Checks bud beside Claude. A returned report pulses back through the thread.

Hover over the channel or focus it with the keyboard. Left and right inspect runs. Up and down inspect their steps, waits and checks. Enter selects the conversation. Today fits the runs with twenty minutes on either side, up to the day boundary. Whole day shows midnight to midnight. Token-weighted roots carry amber wait knots, with check buds below. The root map and run cards also accept keyboard focus. Motion starts on. The header switch remembers your choice in this browser until the server restarts. Drawing pauses in a hidden tab.

Model usage places each run on a local time axis and shades four parts of its token count. Fresh input excludes cached tokens. The output band excludes reasoning tokens. Each model card shows its token and effort mixes, cache and success rings, reasoning share, wait pips and median duration against the day's longest run. Hover for the underlying values. Cache uses all input as its denominator. Reasoning uses all output. Success and median duration use finished runs. Weekly allowance readings use the end time when available and the start time otherwise.

The hand-back plot pairs whitespace-delimited word counts from the bounded brief and report reads. Hollow marks indicate reports still missing. The report median includes returned reports. Claude session counts use the recorded session on each brief or check. Missing session IDs appear as Unrecorded.

The pulse scrolls through completed event lines first observed during this server session, grouped into ten-second intervals. The initial scan supplies a baseline. Pale particles circulate through existing tendrils even at rest. Their speed and density rise with input plus output tokens recorded in the last hour. Each reading loses weight as it ages. A brighter stream on each live tendril follows the increase in event-log bytes between scans. A quiet live log produces an inner shimmer marked Thinking. A recorded rate-limit wait takes precedence. The demo uses the same visuals with scheduled step releases, their serialised sizes and staged token readings.

Run cards group follow-ups beneath the original brief. Their miniature branches show steps in order, with amber wait knots and a pale tip for a returned report. Length uses a logarithmic duration scale. Command dots follow execution order because the event files omit step timestamps. The conversation includes previews of other handoffs in the thread. Select a handoff to open its full detail. Tile bars mark the day’s median at their midpoint.

Expand a brief, the work timeline or command output for detail. Links in Markdown remain plain text. Findings appear as cards with severity labels, limited to 200 findings and 12 fields each.

## Lab inputs

| File | Use |
|---|---|
| runs/NAME/start.json and meta.json | Start, outcome, model, effort, session, usage, allowance and timing |
| runs/NAME/brief.md and last.md | Brief and returned report, each limited to the first 256 KiB |
| runs/NAME/events.jsonl | Codex steps, limited to the first 2 MiB. A completion updates the corresponding started item |
| runs/NAME/stderr.txt | Retry delay and status, scanned up to 1 MiB |
| runs/NAME/pid and wrapper.log | Modification times contribute to the last activity time |
| fenced.jsonl | Claude’s dated checks, assigned to the most recently ended run in the same job folder at the time of the check |
| selftest.json | Result, age and installed Codex version |

The server skips start.json, meta.json and selftest.json files larger than 1 MiB each. It reads the last 2 MiB of fenced.jsonl and keeps up to the newest 5,000 checks. The page flags capped reads and reports skipped malformed event lines. Incomplete event lines are skipped until the next file change. Waits without timestamps have approximate timeline positions. A live countdown uses a log timestamp or the wait log’s modification time, and ends if later event activity supersedes it.

A newly created empty folder appears as starting, using the directory modification time until the wrapper supplies a start timestamp. The brief moves it to running. An unfinished run stays live until its files have been quiet for 20 minutes. It then appears as stopped. A successful run has an exit outcome, a zero exit code and a completed turn. Daily totals use run metadata and available event usage. Input tokens already include cached input. Medians use finished runs. The dashboard does not need the duplicate rows in ledger.csv. See [DATA.md](DATA.md).

## Local operation

The server binds only to IPv4 loopback. It scans modification times once per second and pushes state changes over a single Server-Sent Events connection. The first event includes the detail needed to draw the page. The browser reconnects automatically. The JSON endpoints are /api/state and /api/run/NAME.

The server never launches a process, runs a displayed command, calls either AI system, sends a network request or writes to the lab. The page uses only bundled static assets, system fonts and this server. There are no package installs, builds or external services.

## Fixtures and tests

~~~powershell
python -I -B tools/make_fixtures.py
python -I -B -m unittest discover -s tests -v
~~~

The generator writes the whole invented lab from scratch, including the ledger, fenced checks and self-test. The fixture day is 1 January 2000. One parent run starts the previous day so its follow-up can show a branch across days. Regenerating the fixtures refreshes their file times, which matters when viewing the fixture folder in live mode.

The tests start loopback servers on temporary ports and stop them afterwards. File-change tests use temporary copies inside the project. The suite compares hashes of all fixture files before and after execution.
