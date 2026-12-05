"""Build the invented dashboard lab. All dates and identifiers are fixed."""

import csv
import json
from datetime import datetime, timedelta
from pathlib import Path

LAB = Path(__file__).resolve().parents[1] / "fixtures" / "lab"
DAY = datetime(2000, 1, 1)
VERSION = "codex-cli 0.0.0-example"
ASTRA = "gpt-6.2-astra"
SOL = "gpt-6.2-sol"


def write(folder, name, value):
    if isinstance(value, dict):
        value = json.dumps(value, indent=2)
    (folder / name).write_text(value.rstrip() + "\n", encoding="utf-8", newline="\n")


def json_lines(rows):
    return "\n".join(json.dumps(row) for row in rows)


def command(text, output, code=0):
    return dict(type="command_execution", command=text, aggregated_output=output,
                exit_code=code, status="completed" if code == 0 else "failed")


def edit(path, kind):
    return dict(type="file_change", changes=[dict(path=path, kind=kind)], status="completed")


def message(text):
    return dict(type="agent_message", text=text)


def make_run(lab, start, tag, project, session, brief, steps, *, report=None, seconds=None,
             mode="work", model=SOL, effort="high", parent=None, waits=(), percent=18.5):
    name = f"{start:%Y%m%d-%H%M%S}-{tag}"
    folder = lab / "runs" / name
    folder.mkdir(parents=True, exist_ok=True)
    thread = f"example-thread-{session:02d}"
    fields = dict(name=name, mode=mode, dir=rf"C:\example\{project}", model=model,
                  model_asked=model, effort=effort, started=start.isoformat(), codex_version=VERSION,
                  search=any(step["type"] == "web_search" for step in steps), net=False,
                  plan_usage=f"weekly {percent}% used, resets Mon 03 Jan 11:01",
                  claude=dict(session=f"00000000-0000-4000-8000-0000000000{session:02d}",
                              child=mode == "check", effort="max"))
    if parent:
        fields["resumed_from"] = parent["name"]
    write(folder, "start.json", fields)
    write(folder, "brief.md", brief)

    events = [dict(type="thread.started", thread_id=thread), dict(type="turn.started")]
    if report is not None:
        if isinstance(report, dict):
            report = json.dumps(report, indent=2)
        write(folder, "last.md", report)
        steps = [*steps, message(report)]
    for index, step in enumerate(steps):
        item = dict(id=f"item_{index}", **step)
        if step["type"] == "command_execution":
            events.append(dict(type="item.started", item=dict(id=item["id"], type=step["type"],
                                                               command=step["command"], status="in_progress")))
        events.append(dict(type="item.completed", item=item))
    usage = dict(input_tokens=2900 * len(steps), cached_input_tokens=840 * len(steps),
                 output_tokens=136 * len(steps), reasoning_output_tokens=20 * len(steps))
    if report is not None:
        events.append(dict(type="turn.completed", usage=usage))
    write(folder, "events.jsonl", json_lines(events))
    if seconds is None:
        return fields

    log = []
    wait_notes = []
    for attempt, (offset, delay) in enumerate(waits, 1):
        when = start + timedelta(seconds=offset)
        log.append(f"{when.isoformat()} WARN retrying sampling request ({attempt}/5 in {delay}.0s)"
                   "... last status: 429 Too Many Requests")
        wait_notes.append(f"OpenAI asked for a {delay} s wait (429 Too Many Requests) on {model}")
    if log:
        write(folder, "stderr.txt", "\n".join(log))
    success = report is not None
    fields.update(outcome="exit" if success else "timeout", exit_code=0 if success else None,
                  completed=success, thread=thread, seconds=seconds,
                  ended=(start + timedelta(seconds=seconds)).isoformat(), usage=usage,
                  commands=sum(s["type"] == "command_execution" for s in steps),
                  commands_failed=sum(bool(s.get("exit_code")) for s in steps),
                  changed=sum(len(s.get("changes", [])) for s in steps), waits=wait_notes)
    write(folder, "meta.json", fields)
    return fields


def make(lab=LAB):
    guide = make_run(lab, DAY - timedelta(hours=1), "format-guide", "formatter", 1,
                     "Write a guide to spacing in a to-do list.",
                     [edit("guide.md", "add"), command("Get-Content guide.md", "Use one space after a dash.")],
                     report="Added a spacing example to the guide.", seconds=65, percent=10)

    steps = [message("I will check how the formatter handles list markers."),
             dict(type="web_search", query="Markdown list markers", action="search"),
             command("python check_list.py", "Blank items keep a trailing space.", 1),
             edit("format_list.py", "update")]
    for marker in ("dash", "star", "number"):
        for spacing in ("empty", "single", "double", "tab"):
            for ending in ("lf", "crlf", "eof"):
                case = f"{marker}-{spacing}-{ending}"
                steps.append(command(f"python check_list.py {case}", f"{case} matches the example."))
    work = make_run(lab, DAY.replace(hour=9), "format-list", "formatter", 2,
                    "Normalise list spacing. Check each marker, spacing and line ending.", steps,
                    report=dict(status="done", summary="Normalised spacing after list markers.",
                                changed=["format_list.py"],
                                checks=[dict(command="python check_list.py dash-empty-lf",
                                             result="The empty item matches the example.")],
                                not_done="", assumptions="", departures="", unverified="", question="",
                                notes="Checked empty items, spaces and tabs with each line ending."),
                    seconds=240, percent=12)

    review = make_run(lab, DAY.replace(hour=9, minute=15), "review-list", "todo", 3,
                      "Review the to-do list display. Return findings with a title, severity and scenario.",
                      [message("I will compare the sample lists."), command("Get-Content lists.md", "## Inbox\n## Inbox")],
                      report=dict(findings=[
                          dict(title="Repeated headings", severity="low", scenario="Two empty lists both show Inbox."),
                          dict(title="Hidden completed item", severity="medium",
                               scenario="An item marked complete disappears from the all-items view.")]),
                      mode="check", model=ASTRA, effort="medium", seconds=95, percent=13)

    example = make_run(lab, DAY.replace(hour=9, minute=30), "resume-format-list", "formatter", 2,
                       "Add a blank-item example to the formatted list.",
                       [message("I will add the empty case."), edit("sample.md", "update"),
                        command("Get-Content sample.md", "-")],
                       parent=work, report="Added the empty item to the sample list.", seconds=48, percent=15)
    guide_update = make_run(lab, DAY.replace(hour=10), "resume-format-guide", "formatter", 1,
                            "Extend the spacing guide with a numbered item.",
                            [command("Get-Content guide.md", "Use one space after a dash."), edit("guide.md", "update")],
                            parent=guide, report="Added a numbered item to the spacing guide.", seconds=42, percent=16)

    queue = [message("I will inspect the queue before checking the handoff."),
             command("Get-Content queue.md", "Queue ready.")]
    retry = make_run(lab, DAY.replace(hour=11), "retry-window", "channel\\retry-window", 4,
                     "# Check the handoff\n\nInspect the local queue and record the result.",
                     [*queue, edit("handoff.md", "add"), command("Get-Content handoff.md", "Handoff ready.")],
                     report="## Done\n\nRecorded the handoff in `handoff.md`.\n\n## Checked\n\nThe local queue is ready.",
                     seconds=401, waits=[(7, 282), (297, 96)])
    timeout = make_run(lab, DAY.replace(hour=11, minute=9), "timeout-check", "channel\\timeout-check", 5,
                       "# Check the deadline\n\nCheck whether the queue drains within its time budget.",
                       queue, mode="check", model=ASTRA, seconds=120)
    make_run(lab, DAY.replace(hour=11, minute=18), "live-handoff", "channel\\live-handoff", 6,
             "# Prepare the next handoff\n\nRead the queue and prepare a short status note.", queue)

    columns = ("ended", "run", "mode", "model", "effort", "seconds", "input_tokens", "cached_input_tokens",
               "output_tokens", "reasoning_output_tokens", "outcome")
    with (lab / "ledger.csv").open("w", newline="", encoding="utf-8") as stream:
        ledger = csv.DictWriter(stream, columns, extrasaction="ignore", lineterminator="\n")
        ledger.writeheader()
        for run in (guide, work, review, example, guide_update, retry, timeout):
            ledger.writerow(dict(run, run=run["name"], **run["usage"]))

    checks = []
    for run, check in ((guide, "Get-Content guide.md"), (work, "python check_list.py"),
                       (review, "Get-Content lists.md"), (example, "Get-Content sample.md"),
                       (guide_update, "Get-Content guide.md")):
        when = datetime.fromisoformat(run["ended"]) + timedelta(seconds=5)
        checks.append(dict(when=when.isoformat(), dir=run["dir"], mode="check", net=False, read=[],
                           command=check, exit=0, seconds=1, claude=run["claude"]))
    write(lab, "fenced.jsonl", json_lines(checks))
    write(lab, "selftest.json", dict(ok=True, when="1999-12-31T22:30:00", codex_version=VERSION,
                                     flags_hash="example", selftest_version=1,
                                     results={mode: dict(outcome="exit", seconds=1, model=SOL,
                                                         checks={"read_example": "pass"}, fenced=True)
                                              for mode in ("work", "check")}))


if __name__ == "__main__":
    make()
