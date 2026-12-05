# The operating model

One controller, many workers, one gate. It is modelled on how people cooperate: a technical lead who knows the methods but has no time to do every job, and capable workers who do the jobs, keep good notes and hand back a short report.

## The three parts

**The controller** is a Claude Code session. It holds the broad access and the owner's gates. It plans, writes each brief, reads the receipts, decides what is accepted, and carries out any step that needs more access than a worker has. Goals, public interfaces, data rules and scope stay with the owner.

**Workers** are other models: Codex today. A worker gets one folder, one brief and one way to answer. It holds no standing access. When a job needs more (another folder, a network call, a commit, a command on another machine), the worker prepares the step as a script, a command list or a change, and the controller reviews and runs it.

**The gate** is the wrapper, `cx.py`. Every worker sits behind the same one:

- one folder per job, with reads and writes outside it blocked by the sandbox;
- a never-open list, closed even inside the job folder;
- no keys: the worker's shell gets a minimal environment, not the controller's;
- network only when the job asks for it, and web search as a separate switch;
- the controller's own files in a job folder (Claude Code settings and hooks, MCP servers, rules files) read-only for the worker, and any change to them anywhere in the folder failing the run;
- a hand-back of at most 1,500 characters, enforced in code on every exit path;
- acceptance facts computed by the wrapper after the worker stops.

Why one controller rather than a team of equals: with ten models each holding full access, nobody could say who may do what. One controller with limited-access workers stays simple however many workers join.

## The cycle

1. **Brief.** One complete brief per self-contained job, given in one message: Goal, Context, Constraints, Done when, Budget, Output. Name the acceptance command, the protected files and the change budget, so the wrapper can check them.
2. **Work.** The worker works and reasons freely inside its folder. It keeps its full audit trail in the report's `notes` field, which goes to disk, and ends with the JSON report.
3. **Receipt.** The controller reads only the receipt: the report's short fields (summary, not done, assumed, departed, unverified, one question) and the facts the wrapper checked.
4. **Accept or look.** When the facts agree with the report, accept. When the receipt says `review: suggested`, write a review packet (`cx.py review RUN`) and give it to a fresh reviewer. For important work, use a reviewer from the other vendor.
5. **Follow up.** Resume the same worker session by its explicit id with only the new question. At most three rounds, the first job included. A change of direction gets a fresh brief.
6. **Carry out.** The controller does any step that needs wider access, after review.

## Rules for the controller

- Write the whole brief at once. Spreading an instruction over several turns costs accuracy.
- Keep the expected answer out of a check brief.
- Read the receipt, not the report. Open `notes.md` or the diff only when a receipt field needs it.
- A report is a claim. Accept on checks the worker cannot edit: the acceptance command's exit code, the hashes of protected files and the size of the change.
- Never run files a worker wrote, or git in a folder a worker could write to, outside the sandbox. Use `cx.py fenced --dir DIR -- COMMAND`. A worker-written `.git/config` can run code with the rights of whoever runs git there.
- When a receipt reports changed controller files or a `.git` folder the worker created, read the change before you start Claude Code or run git in that folder: both run what those files say, with your rights.
- Run long jobs detached and collect them with `wait` in one background command. Do not poll.
- Never weaken the gate to get a job through. The allowed roots, the never-open list and the self-test are the owner's to change.

`templates/CLAUDE-section.md` holds these rules in a form to paste into a project's `CLAUDE.md`.

## Rules for the worker

`cx/WORKER-RULES.md` goes in front of the first brief of every job; a follow-up continues the same session. In short: stay in the folder and treat a blocked path as a limit, not a puzzle; install nothing unless asked; never commit; leave nothing running; give evidence for every claim; do only what the brief asks and report anything else found on the way; ask instead of deciding what the brief left open; end with the JSON report.

## What to give a worker

Good fits are jobs heavy in tokens and light in judgement, with a check that can fail: a build against stated tests, a sweep across many files, a re-run, a clean-up, an independent read-only check. Keep with the controller the decisions about goals and design, and anything the owner must approve.

## Vendor-neutral by design

The gate's rules do not depend on Codex. A worker adapter has to provide five things:

1. **A sandbox that denies by default:** reads and writes outside one folder blocked, paths inside it closable by name or pattern, and the network off unless asked.
2. **A non-interactive run:** the brief on standard input, an event stream on standard output, and a final message that can be held to a JSON Schema.
3. **Resume by explicit id**, under the same sandbox.
4. **A model-free command in the same sandbox**, so the self-test can compare a real model run against a plain one, and the controller can run a worker's tests safely.
5. **Token usage** in the event stream, for the run record.

| Adapter | State |
|---|---|
| Codex CLI | Built and tested on Windows with the MXC sandbox: `codex exec` with `--output-schema`, `codex exec resume`, `codex sandbox`, and usage on `turn.completed`. |
| Antigravity CLI (Gemini) | Planned, not started. None of the five has been checked yet. The first question is whether its sandbox can hold reads to one folder on Windows. |

The split has not been made, and the Codex-specific code is spread through `cx.py`: the command line and sandbox settings (`codex_cmd`, `fence_table`, `common_flags`, `exec_argv`, `fenced_argv`, `run_fenced`), the event stream and its stalls (`run_codex`, `read_events`, `is_first_step`, `parse_retry`, `plan_usage`), the self-test's reading of the probe (`probe_results`), and the model tables. The gate is the rest: the path policy, the wrapper's own folders, the controller's files, the receipt, the report contract and its validator, the acceptance facts, review packets, run records and the round limit. A second adapter would separate the two.
