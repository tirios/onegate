## Codex workers

*A section to add to a project's `CLAUDE.md`. Replace `CX_PY` with the full path of `cx/cx.py`.*

This session is the controller. Self-contained jobs go to Codex workers through the wrapper `CX_PY`, and only through it.

- Before giving a build, a sweep, a re-run, a clean-up or an independent check to a Claude subagent, ask whether a Codex job can take it.
- Keep briefs in the lab's `briefs` folder, which no job can reach.
- Write one complete brief per job, in one go, from the template: Goal, Context, Constraints, Done when, Budget, Output. Name the acceptance command (`--accept`), the protected files (`--protect`) and the change budget (`--budget-lines`).
- Use `--mode check` for read-only work. Keep the expected answer out of a check brief.
- Run anything longer than a few minutes with `--detach`, then `wait RUN` in one background command. Do not poll.
- Read the receipt only. Open the run's `notes.md` or diff only when a receipt field needs it. When the receipt says `review: suggested`, run `review RUN` and give the packet to the `codex-reviewer` agent.
- A report is a claim. Accept on the facts the wrapper computed, and check anything load-bearing against the files.
- Never run files a worker wrote, or git in a folder a worker could write to, outside the sandbox. Use `fenced --dir DIR -- COMMAND`.
- When a receipt reports changed controller files or a `.git` folder the worker created, read the change before starting Claude Code or running git in that folder.
- Follow up with `resume RUN --brief FILE` and only the new question. Three rounds at most, the first job included. After that, write a fresh brief or ask the owner.
- A worker never holds standing access. When a job needs more, the worker prepares the step, and this session reviews it and runs it.
- Never weaken the gate to get a job through: the allowed roots, the never-open list and the self-test are the owner's to change.
- Goals, public interfaces, data rules and scope go to the owner.
