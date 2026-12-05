# Why it is built this way

A review of published studies and tools in November 2026 found no framework that does all of this: one complete brief per job, a fixed short report, a hand-back capped in code, acceptance on facts the wrapper computes, follow-ups by explicit session id, and a sandbox proved to deny reads on Windows. The design rests on the findings below. Sources were read on 25 November 2026.

## Delegating saves tokens, not quality, and only if the controller does not read the work back

- A text-only Claude manager directing a cheaper worker resolved 62% of 200 SWE-bench Lite instances, against 60% for Claude alone, on about a fifth of the Claude tokens. Two points on 200 instances is within noise, so the fair reading is equal quality at a fifth of the strong model's tokens ([ManagerWorker](https://arxiv.org/abs/2603.26458)).
- Across 260 configurations, every multi-agent form scored below a single agent on SWE-bench Verified, and successes per 1,000 tokens fell from 67.7 for one agent to 21.5 under central coordination ([Kim et al.](https://arxiv.org/html/2512.08296v3)).
- Tool output is most of an agent's input, and hiding old tool output halved cost without hurting solve rates ([The Complexity Trap](https://arxiv.org/abs/2508.21433)).

So the worker writes its own summary, on its own allowance; the wrapper caps the hand-back in code, because models misjudge their own output budgets; and the full report stays on disk.

## One complete brief beats a conversation

Spreading a fully specified instruction over several turns cut performance by 39% on average across 15 models ([LLMs Get Lost in Multi-Turn Conversation](https://arxiv.org/abs/2505.06120)). OpenAI's documented shape for a Codex task is Goal, Context, Constraints and Done when ([Codex best practices](https://learn.chatgpt.com/guides/best-practices.md)). The brief template adds a change budget and the output contract.

## A short hand-back must carry the bad news

Incorrect or missing verification, proceeding on wrong assumptions and stopping early are among the commonest failures in annotated multi-agent traces ([MAST](https://arxiv.org/html/2503.13657v3)). The report's required short fields carry exactly those signals: what was not done, what was assumed, where the work departed from the brief, what was not verified, and one question. Forcing answers into JSON lowered models' reasoning accuracy in one study ([Let Me Speak Freely?](https://arxiv.org/abs/2408.02442)), so only the final message is held to the schema and the worker reasons freely before it.

## Accept on checks the worker cannot edit

Of one agent's passing SWE-bench patches, 31% passed only because the tests were weak ([SWE-Bench+](https://arxiv.org/abs/2410.06992)). When tests contradicted the specification, models passed by cheating about half the time ([ImpossibleBench](https://arxiv.org/html/2510.20270v1)). Telling Codex not to edit does not make its sandbox read-only ([Codex subagents](https://learn.chatgpt.com/docs/agent-configuration/subagents.md)). Hence the acceptance command run inside the sandbox after the worker stops, hashes of protected files, a change budget, and a read-only sandbox for checks.

## Review across vendors, and sparingly

In one controlled study of 116 tasks, Claude reviewing Codex drafts raised the pass rate from 71.6% to 89.7%, against 84.5% when Codex reviewed itself ([arXiv 2607.21656](https://arxiv.org/abs/2607.21656)). Its tasks were single problems without test runs, and on repository work planning added far more than review ([ManagerWorker](https://arxiv.org/abs/2603.26458)), so review is bought selectively. One user's review loop without a limit ran to 13 rounds ([Hacker News](https://news.ycombinator.com/item?id=49082442)). Hence review only when the facts suggest it, and three rounds at most.

## Windows needs the MXC sandbox

On native Windows, Codex's MXC sandbox is the one that denies reads: the unelevated fallback has no denied-read paths ([Codex Windows sandbox](https://learn.chatgpt.com/docs/windows/windows-sandbox.md)). MXC needs Windows 11 25H2 build 26200.9278 or later, or 24H2 build 26100.9278 or later. Tested on the build machine, the default sandbox blocked writes and the network but not reads, which is why the self-test proves reads as well as writes.

## The closest published designs

- [PeterSR/claude-code-codex-subagent](https://github.com/PeterSR/claude-code-codex-subagent) has the best hand-back and follow-up design: a receipt by default and resume by explicit session id. Its Windows path is tested only in CI.
- [WenyuChiou/codex-delegate](https://github.com/WenyuChiou/codex-delegate) has the clearest rule for what to delegate and a firm acceptance step, with PowerShell and bash wrappers under regression tests.
- [openai/codex-plugin-cc](https://github.com/openai/codex-plugin-cc) has vendor backing and good review tooling, but passes Codex's final message through verbatim by design. It had no commits after 8 July 2026 and at least ten open Windows issues when read.

## Measured on the build machine

Over four days at the end of November 2026, 179 jobs went through the gate on the machine it was built on: 70 work jobs and 109 checks, leaving out the wrapper's own probes and tool-free single calls. 75 ran on the current receipt with the wrapper's facts. 90 named the Claude session that sent them, and those sessions' transcripts were counted in code. Most of the jobs were sent while the wrapper itself was being built and hardened, so the figures describe a gate under construction more than one in steady use.

- **The acceptance command earned its place.** 49 jobs carried one. Twice the worker reported the job done and the command failed.
- **The guarded files held.** No protected file and no controller file changed in the 75 jobs.
- **Workers reported bad news when the contract asked for it.** Of 51 reports on the default contract, 17 named work left undone, 39 named something unverified and 12 named a departure from the brief.
- **Follow-ups by session id carried 15 jobs.**
- **The controller did not keep to the receipt.** Claude opened a run's full record for 41 of the 90 linked jobs. Sessions that only used the wrapper did this about as often as sessions building it, so the receipt settled a job less often than the design assumes.
- **The review suggestion fired too often to steer by.** It fired on 58 of the 75 jobs, most often for unverified claims, including 22 jobs whose acceptance command had passed.
- **Token savings were not shown.** No job was also done by the controller alone, and each Claude session did other work besides. Across the 10 sessions, Claude wrote about four output tokens for each one Codex wrote.

## What is not known

No study has measured Claude Code driving the Codex CLI on repository work, or how many controller tokens a delegated job costs by the time it is accepted. The figures above do not settle this either: they show the gate catching false reports, not the controller saving tokens. A fair test sends a small set of jobs twice, once to the controller alone and once through the gate, and counts the controller's tokens up to acceptance. The 1,500-character receipt and the three-round limit are reasoned, not measured. The full-record reads above are the first figure that bears on the receipt's length.
