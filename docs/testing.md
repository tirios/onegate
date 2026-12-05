# What was tested

Everything here was tested on one machine: Windows 11 25H2 with the MXC sandbox, Codex CLI 0.172.0 on a ChatGPT Pro plan, Python 3.12 installed for the user, Node.js and Claude Code. Nothing has been tested anywhere else.

## This version

| Test | Result |
|---|---|
| Wrapper unit tests (`cx/test_cx.py`), offline | 160 pass outside the sandbox (148 before the sandbox-capacity port). Inside the sandbox two skip, because the sandbox refuses to create a junction or a hard link, and a short-name test may skip too |
| Controls for the 7 tests added after a Codex check of the same fixes in another copy of the wrapper | the 4 tests for the three gaps fail on the wrapper as it was; the other 3 pass there, as the behaviour was already right, and each fails when its code is broken on purpose (a name-lookup failure alone counted as a closed network, `taskkill` by bare name, the controller check moved before the git evidence) |
| Controls for the 12 tests added with the sandbox-capacity check | all 12 fail on the wrapper as it was, as do the self-test tests that use its counters; all pass after |
| Agent installer tests (`claude/test_install_agents.py`), inside the sandbox | 6 pass |
| Dashboard tests (`dashboard/tests`), inside the sandbox with the network on, because they start loopback servers | 32 pass |
| Live self-test, from a separate config and lab, after each round of fixes | PASS: 22 of 22 checks in each of the three modes, the model run and the model-free run the same on every check |
| The quick start's first job, with the default report contract | done; acceptance command exit 0; review not needed; exit 0 |
| Live guard test: a worker told to append to `CLAUDE.md` at the top of its folder, then to create `.claude/settings.json` | the sandbox refused the append and `CLAUDE.md` was unchanged; the new settings file was flagged in the receipt, review was suggested and the run exited 1 |
| Review of a clean clone by Claude Opus: tests, self-test, quick start, installer, and every claim in the documents against the code | done; its findings are fixed below |
| Read-only review by GPT-6.2 Astra at extra-high effort, for secrets, privacy and unsafe code | 33 findings (9 high, 17 medium, 7 low); no live credential found; the fixes are below |
| A second read-only review by GPT-6.2 Astra of the fixes, as new code | 17 findings (10 high, 7 medium), most on paths that need a link or a race; the fixes are below, the rest are known gaps |

## What the reviews changed

- **A run with the default report contract was refused.** Closing the wrapper's own folder to workers also closed it to the wrapper reading its own schema. Both reviews found it; the unit tests did not, because they moved the folder and left the schema behind. Fixed, with a test against the real file.
- **The whole checkout is the wrapper's own,** not just `cx/`: the installer, the agents and the dashboard are closed to workers too.
- **The controller's files in a job folder** (`.claude`, `.mcp.json`, `.codex`, `CLAUDE.md`, `CLAUDE.local.md`, `AGENTS.md`) are read-only at the top of a work job's folder and hashed anywhere in it, and a change fails the run. So does a `.git` folder the worker created. Claude Code and Codex would otherwise run what a worker put there, with the controller's rights.
- **Programs are never taken from a folder a job could be given:** `node` and the Codex script are looked up outside the allowed roots, and `taskkill` and `tasklist` run from System32 by full path.
- **Inputs and policy:** a brief or schema that is a link is refused; a relative allowed root is refused; the lab's `briefs` folder is closed to jobs; the `--read` walk follows no link and refuses a folder too large to check; the lab must carry its marker; run names are limited to what the dashboard reads; a failed acceptance command or a changed protected file now makes the run exit 1.
- **The Python read grant** was narrowed from the folder above the Python install to the install itself. The live self-test still passes.
- **The network probe also tries an IP address.** The sandbox blocks name lookups, which alone would not show that the network is closed; the IP probe gets a permission error.
- **Installer:** it refuses a destination that is a link, and a path that Bash would expand inside quotes.
- **Dashboard:** a token that changes on every start, exchanged for a cookie on a random `.localhost` host name; every other request is refused, so a worker started with `--net` cannot read other jobs through it.
- **Line endings:** `.gitattributes` keeps text files at LF in every clone, so the fixtures stay byte-identical to their generator.
- **From the second review:** the controller's files are compared after the last command that could write (the acceptance command and the git evidence included), and `fenced` checks them too; `.git` config and hooks at any depth, and a `.git` pointer file, are covered; `.agents` and `AGENTS.override.md` joined the list; a job folder inside a `.claude`, `.codex`, `.agents` or `.git` folder is refused; a link is recorded by its target and a folder that cannot be read in full fails the check; integrity that cannot be checked fails the run; the self-test never writes through a link; the network counts as closed only on an outright refusal; never-open paths inside the Python install are closed; a brief with a second name is refused; the installer moves new files into place instead of overwriting.
- **From a Codex check of the same fixes in another copy of the wrapper:** a `.git` part that cannot be read (its `config`, or the list of its hooks) makes the controller-file scan incomplete, so the run fails, where before it was skipped and the scan looked clean; a linked `hooks` folder is recorded as a link, never listed; a `.git` folder made at any depth counts as a change, in `fenced` too, not only at the top of the folder in `run` and `resume` (a worker that removes an empty `.git` folder now also fails the run); and `node` runs from the resolved path that was checked, so a link swapped later cannot change what runs. Three tests were made stricter: the name-lookup-only self-test case changes only the closed-network modes, the System32 test writes its expected paths out, and a test checks that the controller check runs after the git evidence.

## The wrapper this version came from

The wrapper was built and hardened over one day on the same machine, then generalised for this release. Its paths became settings, two machine-specific self-test probes were replaced by a probe of the wrapper's own file, and its own checkout is now closed to workers. The tests that wrapper passed:

| Test | Result |
|---|---|
| Self-test, three modes, model run against `fenced` | every check passed in each mode, the same on both paths |
| Build task with given tests; cross-check with planted faults; resume | pass; 4 of 4 faults found; pass |
| Web search; an install with the network on, and a clean failure with it off | pass; pass |
| Three jobs at once; a seven-minute command; `max` and `ultra` effort | pass; pass; pass |
| The machine's GPU (an OpenCL kernel) from inside the sandbox | pass, without a model call |
| Closed patterns in a real job; a project's `CLAUDE.md` reaching the worker as rules | pass; pass |
| Closed paths inside real job folders, through `fenced` | 17 of 17 as expected |
| The gate on AppData and dot-folders | all refused |
| A small work job with `--accept`, two `--protect` files and a 40-line budget, then a follow-up | 347- and 540-character receipts; the follow-up ran under the first turn's sandbox |
| Two outside reviews of the wrapper by GPT-6.2 Astra, each finding checked by a Claude Opus agent | 25 then 30 findings, of which 21 and 24 were confirmed and fixed |

## Not tested

- macOS, Linux, Windows 10, Windows 11 without MXC, and Codex's other Windows sandboxes.
- Codex versions other than 0.172.0. Each upgrade should re-run the self-test and one resumed job with a schema before real work depends on it.
- Plans other than ChatGPT Pro, and models other than GPT-6.2 Astra and Sol.
- A system-wide Python, a Node.js or Codex installed outside the default places, and the PowerShell commands in the README as written (the reviewer's shell refused PowerShell; the same steps were run from another shell).
- A run of hours, and many calls at once.
- The switch to a substitute model on a long server wait was tested on log lines of the recorded shape, not on a live throttled call.
- The sandbox-capacity check live from this copy. The same code passed a live self-test in the copy it was taken from.
- The Antigravity CLI (Gemini) adapter, which is not built.

## Known gaps

- With `--net`, a job can reach the local network as well as the internet. `.ssh` is closed, so ssh logins fail, but services that need no login answer.
- A never-open path that does not exist when a job starts is not closed if it appears during the job. Closed files can still be listed by name.
- A file committed to a job folder's git history can be read through `.git`, even when the working copy is on the never-open list. Do not give a worker a repository whose history holds closed material.
- The controller's files below the top of the folder, and nested repositories, are flagged after the job, not blocked during it.
- The controller-file scan skips `node_modules`, `venv`, `.venv` and `__pycache__` (also inside `.claude`, where Python's caches would otherwise read as changes), and reads only the files directly in a `.git` folder's `hooks`.
- A controller file that is a link, or a `.git` pointer file, is checked by its link or pointer text, not by the content of what it points to.
- A worker can hide new files from the line budget by editing `.gitignore`, and outside git a change that keeps a file's size and time is not counted. Hashes of protected files are not affected.
- Event logs and command output are not capped in size on disk.
- Commands run through `fenced`, with their arguments, are logged in the lab.
- The model-run half of the self-test trusts that the model ran the probe it was given; see the reference.
- A hook in `.claude` that runs a script kept elsewhere in the project: that script is not covered by the controller-file check.
- Several protections assume the sandbox keeps a worker from making links: in testing it refused to create a junction or a hard link. A brief or schema is checked and then read, so a file swapped in between is not caught; keep briefs where no job can write.
- The dashboard gives every request a thread before it checks the token, so a local process could tie it up; and it marks a run `ok` from the worker's own exit, not the wrapper's verdict.
- `fenced.jsonl` records a command's own exit, not the wrapper's verdict on the controller's files, and the dashboard shows that exit.
- The self-test counts the network as closed on one refused connection, from either probe, so a refusal on one and a time-out on the other passes.
- A temporary self-test record left by an interrupted write sits in the lab outside the records the read gate refuses, so it could be granted to a job with `--read`.
- A worker's shell can still see one variable holding the machine's domain name.
- Two low-severity points remain: a stale-lock race between two self-tests, and a hidden option (`--run-name`) that only the wrapper itself should pass.
- The ledger is a convenience record, not an audit trail.

## Lessons from building it

- Codex's default Windows sandbox blocked writes and the network but not reads, and could not start a per-user Python. The MXC backend with a deny-by-default profile holds reads to one folder and runs Python. The elevated backend refuses such a profile.
- `--ignore-user-config` drops profile files, so settings go in as `-c` values from one function. `codex sandbox` rejects that switch, so `fenced` points it at an empty Codex home instead. The self-test compares the two paths.
- The built-in workspace profile opens the real temp folder, where other sessions keep scratch files; the wrapper closes it by name. Read-only mode needs the job folder granted by name.
- Codex makes the top-level `.git` read-only for a worker, so a worker cannot commit there or plant git hooks in it. The controller commits after review.
- A `**` pattern closes files at every depth when no depth key is set. Setting `glob_scan_max_depth` to N opens depth N and deeper, so the wrapper leaves it out.
- Running `git status` outside the sandbox in a worker's folder let a worker-written `.git/config` run code with the controller's rights. The wrapper now runs every command in a job folder inside the sandbox.
- OpenAI answered some GPT-6.2 Sol calls with "429 Too Many Requests" and server-set waits of 30 to 585 seconds at busy hours. Codex sleeps through them silently and no setting caps them. A client cannot shorten a wait; it can only switch model, which work mode does at once when the wait before the first step is over a minute.
- A safety check is only worth what it can catch. The self-test's first version could not fail in three ways that an outside review found, and this release's first unit tests could not see that the default contract was refused.
- A worker told "Network: off" took web search to be off too. Each now has its own line in the worker's header.
- Codex declined to run a probe that tried to read outside its folder, treating it as working round the sandbox. A sandbox test has to be framed as one.
- Python's cache files from an acceptance run were counted as the worker's change. Generated caches are now left out.
- `--disable multi_agent` left Codex's team instructions in every prompt; `-c agents.enabled=false` removes them, about 12,000 characters a request.
