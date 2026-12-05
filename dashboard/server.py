"""Read-only, loopback dashboard for a Claude Code and Codex lab."""

import argparse
import bisect
import heapq
import json
import math
import ntpath
import os
import re
import secrets
import statistics
import threading
import time
from collections import Counter, defaultdict, deque
from datetime import datetime, timezone
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from socketserver import TCPServer
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parent
FIXTURES = ROOT / "fixtures" / "lab"
STATIC = ROOT / "static"
RUN_NAME = re.compile(r"[A-Za-z0-9._-]{1,120}")
FILES = {"meta.json", "start.json", "events.jsonl", "stderr.txt", "brief.md", "last.md",
         "pid", "wrapper.log"}
EVENT_CAP, TEXT_CAP, LOG_CAP = 2 << 20, 256 << 10, 1 << 20
METADATA_CAP, CHECK_CAP, CHECK_LIMIT = 1 << 20, 2 << 20, 5000
STREAM_IDLE_SECONDS = 3600
HEARTBEAT_SECONDS = 15
ASSETS = {"/": ("index.html", "text/html"), "/static/index.html": ("index.html", "text/html"),
          "/static/app.css": ("app.css", "text/css"), "/static/app.js": ("app.js", "text/javascript"),
          "/static/usage.js": ("usage.js", "text/javascript"), "/static/growth.js": ("growth.js", "text/javascript")}
ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
RETRY = re.compile(r"retrying sampling request \(\d+/\d+ in (\d+(?:\.\d+)?)(ms|us|µs|s)\)")
STATUS = re.compile(r"last status: (\d{3}(?: [A-Za-z][A-Za-z ]*[A-Za-z])?)")
PLAN = re.compile(r"(\w+)\s+(\d+(?:\.\d+)?)% used,\s*resets (.+)", re.I)


def iso(stamp):
    return datetime.fromtimestamp(stamp, timezone.utc).astimezone().isoformat(timespec="milliseconds")


def timestamp(value, default=None):
    try:
        return datetime.fromisoformat(value).timestamp()
    except (ValueError, TypeError, OSError, OverflowError):
        return default


def safe_name(name):
    return (RUN_NAME.fullmatch(name) and not name.endswith(".")
            and not Path(name).is_reserved())


def entries(folder):
    try:
        with os.scandir(folder) as items:
            return [i for i in items if not i.is_symlink() and not i.is_junction()]
    except OSError:
        return []


def stamps(folder, names):
    result = {}
    for item in entries(folder):
        if item.name in names:
            try:
                if item.is_file(follow_symlinks=False):
                    stat = item.stat(follow_symlinks=False)
                    result[item.name] = (stat.st_mtime_ns, stat.st_size)
            except OSError:
                pass
    return result


def read(path, limit, *, skip_large=False, tail=False):
    try:
        parents = (path, path.parent, path.parent.parent) if path.name in FILES else (path, path.parent)
        if any(p.is_symlink() or p.is_junction() for p in parents):
            return "", False
        with path.open("rb") as stream:
            size = os.fstat(stream.fileno()).st_size
            cut = size > limit
            if cut and skip_large:
                return "", True
            if cut and tail:
                stream.seek(size - limit)
            data = stream.read(limit)
            if skip_large and os.fstat(stream.fileno()).st_size > limit:
                return "", True
            if cut and tail:
                # The first line may start outside the retained suffix.
                data = data.partition(b"\n")[2]
        return data.decode("utf-8-sig", errors="replace"), cut
    except OSError:
        return "", False


def finite_float(raw):
    number = float(raw)
    if not math.isfinite(number):
        raise ValueError("Non-finite JSON number")
    return number


def obj(text):
    try:
        value = json.loads(text, parse_float=finite_float, parse_constant=finite_float)
        return value if isinstance(value, dict) else {}
    except (ValueError, RecursionError):
        return {}


def records(text):
    return (record for line in text.splitlines() if (record := obj(line)))


def load_checks(path):
    text, cut = read(path, CHECK_CAP, tail=True)
    newest = heapq.nlargest(CHECK_LIMIT + 1, enumerate(records(text)),
                            key=lambda pair: (timestamp(pair[1].get("when"), 0), pair[0]))
    return [c for _, c in newest[:CHECK_LIMIT]], cut or len(newest) > CHECK_LIMIT


def valid_item(item):
    if "id" in item and type(item["id"]) not in (str, int):
        return False
    for field in ("command", "aggregated_output", "text", "message", "query", "status"):
        if item.get(field) is not None and not isinstance(item[field], str):
            return False
    if item.get("exit_code") is not None and type(item["exit_code"]) is not int:
        return False
    if "changes" in item or item["type"] == "file_change":
        changes = item.get("changes")
        if not isinstance(changes, list) or not all(
                isinstance(c, dict) and isinstance(c.get("path"), str) and isinstance(c.get("kind"), str)
                for c in changes):
            return False
    required = {"agent_message": "text", "command_execution": "command", "error": "message"}.get(item["type"])
    return (not required or isinstance(item.get(required), str)) and (
        item.get("action") is None or isinstance(item["action"], (str, dict)))


def parse_events(text):
    steps = {}
    usage = {}
    malformed = 0
    complete = 0
    for line in text.splitlines(keepends=True):
        if not line.strip():
            continue
        event = obj(line)
        kind = event.get("type")
        if not isinstance(kind, str):
            malformed += 1
            continue
        if kind == "thread.started":
            if not isinstance(event.get("thread_id"), str):
                malformed += 1
            else:
                complete += line.endswith("\n")
            continue
        if kind == "turn.completed":
            counts = event.get("usage", {})
            if isinstance(counts, dict) and all(type(n) is int and 0 <= n < 2**63 for n in counts.values()):
                usage = counts
                complete += line.endswith("\n")
            else:
                malformed += 1
            continue
        item = event.get("item") or {}
        if kind in ("error", "turn.failed"):
            item = dict(type="error", message=(event.get("error") or {}).get("message")
                        if isinstance(event.get("error"), dict) else event.get("message"))
        elif kind not in ("item.started", "item.completed"):
            complete += line.endswith("\n")
            continue
        if not isinstance(item, dict) or not isinstance(item.get("type"), str) or not valid_item(item):
            malformed += 1
            continue
        if item["type"] not in ("command_execution", "agent_message", "web_search", "file_change", "error"):
            continue
        complete += line.endswith("\n")
        if item["type"] == "error" and "deny-read glob" in str(item.get("message")).casefold():
            continue
        key = item.get("id", len(steps))
        steps[key] = dict(item, phase="started" if kind == "item.started" else "completed")
    return list(steps.values()), usage, malformed, complete


def parse_steps(text):
    return parse_events(text)[:3]


def parse_waits(text, fields, modified):
    waits = []
    for line in ANSI.sub("", text).splitlines():
        match = RETRY.search(line)
        if match:
            seconds = float(match[1]) * {"ms": .001, "us": .000001, "µs": .000001, "s": 1}[match[2]]
            status = STATUS.search(line)
            stamp = timestamp(line.split()[0])
            waits.append(dict(seconds=seconds, status=status[1] if status else None,
                              when=iso(stamp) if stamp is not None else None))
    if waits and not waits[-1]["when"] and modified:
        waits[-1]["when"] = iso(modified)
    if not waits:
        for message in fields.get("waits") or []:
            match = re.search(r"asked for a ([\d.]+) s wait \(([^)]+)\)", message)
            if match:
                waits.append(dict(seconds=float(match[1]), status=match[2], when=None))
    return waits


def short_session(fields):
    value = (fields.get("claude") or {}).get("session")
    return f"{value[:4]}…{value[-5:]}" if value and len(value) > 12 else value


def step_bud(step):
    kind = step["type"]
    field = {"command_execution": "aggregated_output", "file_change": "changes",
             "agent_message": "text", "web_search": "query", "error": "message"}[kind]
    return (kind, len(step.get(field) or ""), step.get("exit_code"))


class Run:
    def __init__(self, folder, signature, previous=None, directory_time=None):
        self.folder = folder
        self.signature = signature
        if signature:
            self.modified = max(ns for ns, _ in signature.values()) / 1e9
        else:
            self.modified = directory_time or time.time()
        if self.modified <= 0:
            self.modified = time.time()
        start, self.start_cut = read(folder / "start.json", METADATA_CAP, skip_large=True)
        meta, self.meta_cut = read(folder / "meta.json", METADATA_CAP, skip_large=True)
        self.fields = obj(start)
        self.fields.update(obj(meta))
        fields = self.fields
        self.allowance = allowance(fields)
        log, self.log_cut = read(folder / "stderr.txt", LOG_CAP)
        self.waits = parse_waits(log, fields, signature.get("stderr.txt", (0,))[0] / 1e9)
        self.started = timestamp(fields.get("started"))
        if self.started is None:
            try:
                self.started = datetime.strptime(folder.name[:15], "%Y%m%d-%H%M%S").timestamp()
            except ValueError:
                self.started = previous.started if previous else self.modified
        self.finished = "meta.json" in signature
        self.revision = 0
        self.words = {}
        self.previews = {}
        for file in ("brief.md", "last.md"):
            if previous and previous.signature.get(file) == signature.get(file):
                self.words[file] = previous.words[file]
                self.previews[file] = previous.previews[file]
            else:
                document = read(folder / file, TEXT_CAP)[0]
                self.words[file] = len(document.split())
                self.previews[file] = document[:600]
        self.progress, self.line_count = self.load_events()
        self.event_usage = self.progress[1]
        self.buds = [step_bud(s) for s in self.progress[0]]
        event_time = signature.get("events.jsonl", (0, 0))[0] / 1e9
        self.step_at = event_time if self.buds else None
        if previous and (signature.get("events.jsonl") == previous.signature.get("events.jsonl") or
                         previous.progress and self.progress[0] == previous.progress[0]):
            self.step_at = previous.step_at
        self.usage_at = previous.usage_at if previous and previous.event_usage == self.event_usage else event_time
        self.command_exits = [s.get("exit_code") for s in self.progress[0] if s["type"] == "command_execution"]
        if self.finished:
            self.progress = None

    def load_events(self):
        text, cut = read(self.folder / "events.jsonl", EVENT_CAP)
        steps, usage, malformed, count = parse_events(text)
        return (steps, usage, cut, malformed), count

    def steps(self):
        return self.load_events()[0]

    def summary(self, now, demo):
        f = self.fields
        end = timestamp(f.get("ended"))
        # Copied historical logs may have a file time later than the recorded end.
        latest = end or (self.started if demo else now)
        step_at = min(latest, max(self.started, self.step_at)) if self.step_at else None
        steps, usage, _, _ = self.progress or ([], {}, False, 0)
        if self.finished:
            ok = f.get("completed") is True and f.get("exit_code") == 0 and f.get("outcome") == "exit"
            status = "ok" if ok else "failed"
        else:
            status = "stopped" if now - (self.started if demo else self.modified) >= 1200 else "running"
            if status == "running" and not self.signature:
                status = "starting"
        wait = None
        if status == "running" and self.waits:
            last = self.waits[-1]
            when = timestamp(last["when"], 0)
            remaining = when + last["seconds"] - now
            if remaining > 0 and self.signature.get("events.jsonl", (0,))[0] / 1e9 <= when + 1:
                wait = dict(seconds=last["seconds"], remaining=remaining, rate=1)
        stop = (self.started if demo else self.modified) if status == "stopped" else now
        seconds = f.get("seconds")
        claude = f.get("claude") or {}
        return dict(name=self.folder.name, tag=re.sub(r"^\d{8}-\d{6}-", "", self.folder.name),
                    started=iso(self.started), ended=iso(end) if end is not None else None,
                    seconds=seconds if seconds is not None else max(0, (end or stop) - self.started),
                    status=status, outcome=f.get("outcome"), mode=f.get("mode"),
                    model=f.get("model") or f.get("model_asked"),
                    model_asked=f.get("model_asked"), effort=f.get("effort"),
                    tokens=f.get("usage") or self.event_usage, commands=f.get("commands", len(self.command_exits)),
                    command_exits=self.command_exits, brief_words=self.words["brief.md"],
                    buds=self.buds, events_seen=self.line_count, current_wait=wait,
                    last_step_at=step_at, usage_at=end or min(latest, max(self.started, self.usage_at)),
                    has_brief=self.signature.get("brief.md", (0, 0))[1] > 0,
                    report_words=self.words["last.md"], allowance=self.allowance,
                    files_changed=f.get("changed", sum(len(s.get("changes", [])) for s in steps)),
                    waits=len(self.waits), wait_marks=self.waits, resumed_from=f.get("resumed_from"),
                    claude_session=short_session(f), claude_effort=claude.get("effort"),
                    has_report=self.signature.get("last.md", (0, 0))[1] > 0, checks=0, revision=self.revision)

    def detail(self):
        brief, brief_cut = read(self.folder / "brief.md", TEXT_CAP)
        report, report_cut = read(self.folder / "last.md", TEXT_CAP)
        steps, _, cut, malformed = self.progress or self.steps()
        truncated = dict(events=cut, brief=brief_cut, report=report_cut, stderr=self.log_cut,
                         start=self.start_cut, meta=self.meta_cut)
        return dict(fields=self.fields, brief=brief, report=report, steps=steps, wait_events=self.waits,
                    malformed_events=malformed, truncated=truncated)


def allowance(fields):
    plan = PLAN.fullmatch(str(fields.get("plan_usage", "")))
    if not plan:
        return None
    reference = timestamp(fields.get("ended") or fields.get("started"))
    reset_at = None
    if reference is not None:
        year = datetime.fromtimestamp(reference).year
        candidates = []
        for candidate in (year-1, year, year+1):
            try:
                reset = datetime.strptime(f"{candidate} {plan[3]}", "%Y %a %d %b %H:%M")
                candidates.append(reset.timestamp())
            except (ValueError, OverflowError, OSError):
                continue
        if candidates:
            reset_at = iso(min(candidates, key=lambda t: abs(t-reference)))
    return dict(percent=float(plan[2]), window=plan[1], resets=plan[3], reset_at=reset_at)


def median(values):
    known = [v for v in values if v is not None]
    return statistics.median(known) if known else None


def metrics(runs):
    totals = dict(runs=len(runs), tokens_in=0, tokens_out=0, median_seconds=None,
                  failures=0, waits=0, longest_wait=0)
    durations = []
    cached = reasoning = succeeded = 0
    effort = Counter()
    for r in runs:
        tokens = r["tokens"]
        totals["tokens_in"] += tokens.get("input_tokens", 0)
        totals["tokens_out"] += tokens.get("output_tokens", 0)
        cached += tokens.get("cached_input_tokens", 0)
        reasoning += tokens.get("reasoning_output_tokens", 0)
        succeeded += r["status"] == "ok"
        effort[r["effort"] or "unrecorded"] += 1
        if r["status"] in ("ok", "failed"):
            durations.append(r["seconds"])
        totals["failures"] += r["status"] == "failed"
        totals["waits"] += r["waits"]
        for wait in r["wait_marks"]:
            totals["longest_wait"] = max(totals["longest_wait"], wait["seconds"])
    if durations:
        totals["median_seconds"] = statistics.median(durations)
    return dict(totals, cached=cached, reasoning=reasoning, effort=effort, finished=len(durations),
                succeeded=succeeded, longest_seconds=max((r["seconds"] for r in runs), default=0),
                cache_hit_rate=cached / totals["tokens_in"] if totals["tokens_in"] else None,
                reasoning_share=reasoning / totals["tokens_out"] if totals["tokens_out"] else None,
                success_rate=succeeded / len(durations) if durations else None)


def day_usage(today, checks, sources, day):
    series, history, handbacks = [], [], []
    sessions = defaultdict(lambda: dict(briefs=0, followups=0, checks=0))
    for r in reversed(today):
        t = r["tokens"]
        inp, out = t.get("input_tokens", 0), t.get("output_tokens", 0)
        cached, reasoning = min(inp, t.get("cached_input_tokens", 0)), min(out, t.get("reasoning_output_tokens", 0))
        series.append(dict(name=r["name"], when=r["started"], model=r["model"] or "unknown",
                           fresh=inp-cached, cached=cached, output=out-reasoning, reasoning=reasoning))
        if r["allowance"]:
            history.append(dict(name=r["name"], when=r["ended"] or r["started"], **r["allowance"]))
        handbacks.append(dict(name=r["name"], brief=r["brief_words"],
                              report=r["report_words"] if r["has_report"] else None))
        session = (sources[r["name"]].fields.get("claude") or {}).get("session")
        sessions[session]["briefs"] += 1
        sessions[session]["followups"] += bool(r["resumed_from"])
    for check in checks:
        if str(check.get("when", "")).startswith(day):
            sessions[(check.get("claude") or {}).get("session")]["checks"] += 1
    medians = {key: median(r[key] for r in today) for key in ("commands", "files_changed", "waits")}
    medians["seconds"] = median(r["seconds"] for r in today if r["status"] in ("ok", "failed"))
    for key in ("input_tokens", "output_tokens"):
        medians[key] = median(r["tokens"].get(key) for r in today)
    return dict(token_series=series, allowance_history=sorted(history, key=lambda h: h["when"]),
                handbacks=handbacks, median_report_words=median(h["report"] for h in handbacks),
                median_brief_words=median(h["brief"] for h in handbacks), medians=medians,
                sessions=[dict(session=short_session({"claude": {"session": s}}), **counts)
                          for s, counts in sessions.items()])


def thread_roots(rows):
    parents = {r["name"]: r["resumed_from"] for r in rows}
    roots = {}
    for name in parents:
        path = {}
        node = name
        while node not in roots and node not in path:
            path[node] = True
            parent = parents[node]
            if not isinstance(parent, str) or parent not in parents:
                break
            node = parent
        root = roots.get(node, node)
        roots.update(dict.fromkeys(path, root))
    return roots


def match_checks(runs, checks, sources):
    by_dir = defaultdict(list)
    for r in runs:
        directory = sources[r["name"]].fields.get("dir")
        if directory and r["ended"]:
            by_dir[ntpath.normcase(ntpath.normpath(directory))].append((timestamp(r["ended"]), r["name"]))
    for group in by_dir.values():
        group.sort()
    matched = defaultdict(list)
    result = []
    for check in checks:
        group = by_dir[ntpath.normcase(ntpath.normpath(check.get("dir") or ""))]
        index = bisect.bisect_right(group, (timestamp(check.get("when"), 0), "\uffff")) - 1
        name = group[index][1] if index >= 0 else None
        row = dict(check, run=name)
        if name:
            matched[name].append(row)
        result.append(row)
    return result, matched


def channel_activity(rows, checks, now):
    """Attribute each recorded token total once, at its usage reading."""
    samples = []
    last_brief = last_step = None
    for row in rows:
        sent = timestamp(row["started"])
        if (row["has_brief"] or row["resumed_from"]) and sent <= now:
            last_brief = max(last_brief or sent, sent)
        step = row["last_step_at"]
        if step is not None and step <= now:
            last_step = max(last_step or step, step)
        when = row["usage_at"]
        if now - 3600 < when <= now:
            tokens = row["tokens"]
            amount = tokens.get("input_tokens", 0) + tokens.get("output_tokens", 0)
            if amount:
                samples.append((when, amount))
    last_claude = max((t for t in (timestamp(c.get("when")) for c in checks)
                       if t is not None and t <= now), default=None)
    if last_brief is not None:
        last_claude = max(last_claude or last_brief, last_brief)
    return dict(tokens_last_hour=sum(amount for _, amount in samples), token_samples=samples,
                last_claude_at=last_claude, last_brief_at=last_brief, last_codex_at=last_step)


class Replay:
    """One fixture, replayed on a 72 second in-memory clock."""

    def __init__(self, source, anchor, resume=None):
        self.source = source
        self.data = source.detail()
        self.anchor = anchor
        self.resume = resume
        self.continuation = resume.detail() if resume else None
        primary = [1.5, 3, 4.5] + [min(55, 51.5 + 1.5*i) for i in range(1, len(self.data["steps"])-2)]
        self.primary_log = self.release_log(self.data["steps"], primary)
        if resume:
            steps = self.continuation["steps"]
            self.resume_log = self.release_log(steps, [64 + 6*i/len(steps) for i in range(1, len(steps)+1)])

    @staticmethod
    def release_log(steps, offsets):
        times, sizes = [], [0]
        for step, offset in zip(steps, offsets):
            times.append(offset)
            line = encode(dict(type="item.completed", item=step)) + b"\n"
            sizes.append(sizes[-1] + len(line))
        return times, sizes

    def apply_signals(self, row, log, t):
        times, sizes = log
        count = bisect.bisect_right(times, t)
        last = self.anchor + times[count-1] if count else None
        row.update(last_step_at=last, usage_at=timestamp(row["ended"]) or last or self.anchor,
                   event_bytes_per_second=sizes[count] - sizes[bisect.bisect_right(times, t-1)])

    def followup(self, elapsed):
        t = elapsed % 72
        if not self.resume or t < 61:
            return None
        data = self.continuation
        steps = data["steps"]
        done = t >= 70
        count = bisect.bisect_right(self.resume_log[0], t)
        row = self.resume.summary(self.anchor + t, True)
        row.update(started=iso(self.anchor + 61), ended=iso(self.anchor + 70) if done else None,
                   status="ok" if done else "running", outcome="exit" if done else None, seconds=min(9, t-61),
                   buds=row["buds"][:count], events_seen=count+1+int(done), has_report=done,
                   report_words=row["report_words"] if done else 0, tokens=row["tokens"] if done else {},
                   command_exits=[s.get("exit_code") for s in steps[:count] if s["type"] == "command_execution"],
                   files_changed=sum(len(s.get("changes", [])) for s in steps[:count]),
                   revision=(int(elapsed // 72), count, done))
        row["commands"] = len(row["command_exits"])
        self.apply_signals(row, self.resume_log, t)
        fields = dict(data["fields"], started=row["started"], ended=row["ended"], seconds=row["seconds"],
                      usage=row["tokens"], completed=done, outcome=row["outcome"], commands=row["commands"],
                      changed=row["files_changed"], exit_code=0 if done else None)
        return row, dict(data, fields=fields, steps=steps[:count], report=data["report"] if done else "")

    def frame(self, elapsed):
        t = elapsed % 72
        now = self.anchor + t
        data = self.data
        steps = data["steps"]
        count = bisect.bisect_right(self.primary_log[0], t)
        waits = []
        active = None
        if t >= 4.5:
            length = self.source.waits[0]["seconds"]
            waits = [dict(self.source.waits[0], when=iso(self.anchor + 4.5))]
            if t < 51.5:
                active = dict(seconds=length, remaining=(51.5 - t) * length / 47, rate=length / 47)
        done = t >= 55
        if done:
            count = len(steps)
        row = self.source.summary(now, True)
        tokens = row["tokens"]
        if not done:
            # Advance the demo counters only when another fixture step is released.
            tokens = {k: int(v * count / (len(steps) + 1)) for k, v in tokens.items()}
        row.update(started=iso(self.anchor), ended=iso(self.anchor + 55) if done else None,
                   status="ok" if done else "running", outcome="exit" if done else None,
                   seconds=min(55, t), waits=len(waits),
                   wait_marks=waits, commands=sum(s["type"] == "command_execution" for s in steps[:count]),
                   files_changed=sum(len(s.get("changes", [])) for s in steps[:count]),
                   has_report=done, tokens=tokens,
                   buds=row["buds"][:count], events_seen=2+count+int(done), current_wait=active,
                   report_words=row["report_words"] if done else 0,
                   command_exits=[s.get("exit_code") for s in steps[:count] if s["type"] == "command_execution"],
                   revision=(int(elapsed // 72), count, bool(waits), done))
        self.apply_signals(row, self.primary_log, t)
        fields = dict(self.source.fields, started=row["started"], seconds=row["seconds"],
                      ended=row["ended"], usage=row["tokens"], completed=done, commands=row["commands"],
                      changed=row["files_changed"], waits=(self.source.fields.get("waits", [])[:1] if waits else []))
        if not done:
            fields.update(outcome=None, exit_code=None)
        detail = dict(data, fields=fields, steps=steps[:count], wait_events=waits,
                      report=data["report"] if done else "")
        checks = []
        if t >= 58:
            checks.append(dict(dir=fields.get("dir"), when=iso(self.anchor + 58), mode="check",
                               command="Get-Content handoff.md", exit=0, seconds=.4, claude=fields.get("claude")))
        return row, detail, checks, active, now


class Lab:
    def __init__(self, folder, demo=False, clock=time.monotonic):
        self.folder = Path(folder).resolve()
        self.demo = demo
        self.clock = clock
        self.origin = clock()
        self.condition = threading.Condition()
        self.generation = 0
        self.runs = {}
        self.root_stamp = None
        self.selftest = {}
        self.checks = []
        self.replay = None
        self.previous = None
        self.arrivals = deque()
        self.sampled_at = None
        self.byte_rates = {}
        self.refresh()

    def refresh(self):
        with self.condition:
            clock = self.clock()
            interval = clock - self.sampled_at if self.sampled_at is not None else 0
            rates = {}
            root_stamp = stamps(self.folder, {"selftest.json", "fenced.jsonl"})
            dirty = root_stamp != self.root_stamp
            if dirty:
                raw, self.selftest_cut = read(self.folder / "selftest.json", METADATA_CAP, skip_large=True)
                self.selftest = obj(raw)
                self.checks, self.checks_cut = load_checks(self.folder / "fenced.jsonl")
                self.root_stamp = root_stamp
            folder = self.folder / "runs"
            current = {}
            items = [] if folder.is_symlink() or folder.is_junction() else entries(folder)
            for entry in items:
                if not safe_name(entry.name) or not entry.is_dir(follow_symlinks=False):
                    continue
                path = Path(entry.path)
                signature = stamps(path, FILES)
                old = self.runs.get(entry.name)
                if interval > 0 and "meta.json" not in signature:
                    size = signature.get("events.jsonl", (0, 0))[1]
                    before = old.signature.get("events.jsonl", (0, 0))[1] if old else 0
                    if size > before:
                        rates[entry.name] = (size - before) / interval
                directory_time = None
                if not signature:
                    try:
                        directory_time = entry.stat(follow_symlinks=False).st_mtime
                    except OSError:
                        continue
                    if old and old.modified != directory_time:
                        old = None
                if old and old.signature == signature:
                    current[entry.name] = old
                else:
                    run = current[entry.name] = Run(path, signature, old, directory_time)
                    if self.previous is not None:
                        previous_count = old.line_count if old and old.line_count <= run.line_count else 0
                        if run.line_count > previous_count:
                            self.arrivals.append((self.clock(), entry.name, run.line_count - previous_count))
                    current[entry.name].revision = self.generation + 1
                    dirty = True
            dirty |= self.runs.keys() != current.keys()
            self.runs = current
            if dirty:
                self.notices = []
                if self.selftest_cut:
                    self.notices.append("Skipped selftest.json because it exceeds 1 MiB.")
                if self.checks_cut:
                    self.notices.append("Check history is limited to the newest 5,000 checks in the last 2 MiB of fenced.jsonl.")
                for name, run in current.items():
                    for file, skipped in (("start.json", run.start_cut), ("meta.json", run.meta_cut)):
                        if skipped:
                            self.notices.append(f"Skipped {name}/{file} because it exceeds 1 MiB.")
            if self.demo and (not self.replay or dirty):
                source = next((r for r in current.values() if r.folder.name.endswith("-retry-window")), None)
                if source and source.waits:
                    resume = next((r for r in current.values() if r.fields.get("resumed_from") in current
                                   and r.fields.get("completed") and r.fields.get("exit_code") == 0), None)
                    self.replay = Replay(source, max(r.started for r in current.values()) + 1800, resume)
            now = time.time()
            stale = tuple(r.folder.name for r in current.values() if not r.finished and now-r.modified >= 1200)
            rates_changed = self.byte_rates != rates
            self.sampled_at, self.byte_rates = clock, rates
            while self.arrivals and self.arrivals[0][0] <= clock - 1800:
                self.arrivals.popleft()
            tick = int(clock - self.origin) if self.demo else int(clock // 10) if self.arrivals else None
            key = (frozenset(stale), tick)
            if dirty or rates_changed or key != self.previous:
                self.generation += 1
                self.previous = key
                self.condition.notify_all()

    def activity(self, hero):
        now = self.clock()
        arrivals = self.arrivals
        if self.demo and self.replay:
            replay_name = self.replay.source.folder.name
            cycle = int((now - self.origin) // 72)
            schedule = [(t, replay_name, n) for t, n in ((0, 2), (1.5, 1), (3, 1), (4.5, 1),
                                                         (53, 1), (54.5, 1), (55, 1))]
            if self.replay.resume:
                resumed = self.replay.resume.folder.name
                schedule.extend((offset, resumed, 1) for offset in self.replay.resume_log[0])
                schedule.extend(((61, resumed, 1), (70, resumed, 1)))
            arrivals = ((self.origin + i * 72 + offset, source if i == cycle else None, count)
                        for i in range(max(0, cycle - 25), cycle + 1)
                        for offset, source, count in schedule)
        bins = [0] * 180
        total = hero_rate = 0
        for stamp, name, count in arrivals:
            index = 179 - (int(now // 10) - int(stamp // 10))
            if stamp > now or index < 0:
                continue
            bins[index] += count
            if stamp > now - 60:
                total += count
                if name == hero:
                    hero_rate += count
        return dict(bins=bins, phase=now % 10, per_minute=total, hero_per_minute=hero_rate)

    def snapshot(self, requested=None, initial=False):
        with self.condition:
            now = time.time()
            extra, staged, hidden, rows = [], {}, set(), []
            if self.replay:
                elapsed = self.clock() - self.origin
                row, detail, extra, _, now = self.replay.frame(elapsed)
                staged[row["name"]] = detail
                rows.append(row)
                if self.replay.resume:
                    hidden.add(self.replay.resume.folder.name)
                    followup = self.replay.followup(elapsed)
                    if followup:
                        row, detail = followup
                        rows.append(row)
                        staged[row["name"]] = detail
            rows.extend(r.summary(now, self.demo) for name, r in self.runs.items() if name not in staged and name not in hidden)
            rows.sort(key=lambda r: (r["started"], r["name"]), reverse=True)
            ordered = sorted(extra + self.checks, key=lambda c: timestamp(c.get("when"), 0),
                             reverse=True) if extra else self.checks
            checks, matched = match_checks(rows, ordered, self.runs)
            roots = thread_roots(rows)
            for r in rows:
                r.setdefault("event_bytes_per_second", self.byte_rates.get(r["name"], 0))
                r["checks"] = len(matched[r["name"]])
                r["thread_root"] = roots[r["name"]]

            def conversation(row):
                name = row["name"]
                detail = staged.get(name) or self.runs[name].detail()
                related = []
                for sibling in reversed(rows):
                    other = sibling["name"]
                    if other == name or roots[other] != roots[name]:
                        continue
                    previews = self.runs[other].previews
                    related.append(dict(name=other, tag=sibling["tag"], started=sibling["started"],
                                        model=sibling["model"], brief=previews["brief.md"],
                                        report=previews["last.md"] if sibling["has_report"] else ""))
                return dict(row, **detail, check_events=matched[name], related=related)

            if requested:
                row = next((r for r in rows if r["name"] == requested), None)
                if row is None:
                    return None
                return conversation(row)
            live = [r["name"] for r in rows if r["status"] in ("starting", "running")]
            hero = live[0] if live else rows[0]["name"] if rows else None
            active = next((r["current_wait"] for r in rows if r["name"] == hero), None)
            recent_steps = []
            if hero:
                source = self.runs[hero]
                if hero in staged:
                    steps = staged[hero]["steps"]
                else:
                    if source.progress is None:
                        # Only the newest resting job needs a step preview.
                        source.progress = source.steps()
                    steps = source.progress[0]
                for s in steps[-3:][::-1]:
                    label = (s.get("command") or s.get("text") or s.get("query") or s.get("message")
                             or ", ".join(str(c.get("path", "")) for c in s.get("changes", [])))
                    recent_steps.append(dict(id=s.get("id"), type=s["type"], label=str(label)[:100],
                                             exit_code=s.get("exit_code")))
            day = (rows[0]["started"] if rows else iso(now))[:10]
            today = [r for r in rows if r["started"][:10] == day]
            groups = defaultdict(list)
            for r in today:
                groups[r["model"] or "unknown"].append(r)
            totals = dict(metrics(today), by_model={k: metrics(v) for k, v in groups.items()})
            when = self.selftest.get("when")
            age = timestamp(when)
            activity = self.activity(hero)
            activity.update(channel_activity(rows, checks, now))
            state = dict(mode="demo" if self.demo else "live", lab=str(self.folder), now=iso(now), day=day,
                        selftest=dict(ok=self.selftest.get("ok"), when=when,
                                      age_hours=max(0, (now-age)/3600) if age is not None else None,
                                      codex_version=self.selftest.get("codex_version")),
                        allowance=next((r["allowance"] for r in rows if r["allowance"]), None),
                        usage=day_usage(today, checks, self.runs, day), activity=activity,
                        totals=totals, runs=rows, live=live, checks=checks, hero=hero, notices=self.notices,
                        hero_steps=recent_steps, hero_checks=matched[hero][:2], active_wait=active)
            if initial and hero:
                first = next(r for r in rows if r["name"] == hero)
                state["initial_detail"] = conversation(first)
            return state


class Dashboard(ThreadingHTTPServer):
    def __init__(self, lab, port):
        self.lab = lab
        self.token = secrets.token_urlsafe(32)
        self.session = secrets.token_urlsafe(32)
        # Cookies are scoped to a host, across all its ports.
        self.browser_host = f"dashboard-{secrets.token_hex(16)}.localhost"
        self.stop = threading.Event()
        self.stream_slots = threading.BoundedSemaphore(8)
        super().__init__(("127.0.0.1", port), Handler)
        self.watcher = threading.Thread(target=self.watch, daemon=True)
        self.watcher.start()

    @property
    def start_url(self):
        return f"http://{self.browser_host}:{self.server_port}/?token={self.token}"

    def server_bind(self):
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address

    def watch(self):
        while not self.stop.wait(1):
            self.lab.refresh()

    def server_close(self):
        self.stop.set()
        with self.lab.condition:
            self.lab.condition.notify_all()
        if hasattr(self, "watcher"):
            self.watcher.join()
        super().server_close()


def encode(data):
    return json.dumps(data, separators=(",", ":")).encode()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def empty_response(self, status, headers=()):
        self.send_response(status)
        for name, value in headers:
            self.send_header(name, value)
        self.send_header("Content-Length", "0")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True

    def parse_request(self):
        if not super().parse_request():
            return False
        hosts = self.headers.get_all("Host", [])
        port = self.server.server_port
        browser_host = f"{self.server.browser_host}:{port}"
        if len(hosts) != 1 or hosts[0] not in (browser_host, f"127.0.0.1:{port}", f"localhost:{port}"):
            if self.request_version == "HTTP/0.9":
                self.request_version = "HTTP/1.0"
            self.empty_response(403)
            return False
        if self.command == "GET" and self.path.startswith("/?token="):
            token = self.path.removeprefix("/?token=").encode("latin-1")
            if hosts[0] == browser_host and secrets.compare_digest(token, self.server.token.encode()):
                self.empty_response(303, (
                    ("Location", "/"),
                    ("Set-Cookie", f"dashboard={self.server.session}; Path=/; HttpOnly; SameSite=Strict"),
                    ("Cache-Control", "no-store"),
                    ("Referrer-Policy", "no-referrer"),
                ))
            else:
                self.empty_response(403)
            return False

        cookies = SimpleCookie()
        try:
            cookies.load(self.headers.get("Cookie", ""))
        except CookieError:
            self.empty_response(403)
            return False
        cookie = cookies.get("dashboard")
        if cookie and secrets.compare_digest(cookie.value.encode("latin-1"), self.server.session.encode()):
            return True
        self.empty_response(403)
        return False

    def do_GET(self):
        try:
            self.route()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError):
            pass

    def route(self):
        lab = self.server.lab
        try:
            path = unquote(urlsplit(self.path).path, errors="strict")
        except (ValueError, UnicodeError):
            return self.send_error(404)
        if path == "/api/events":
            if not self.server.stream_slots.acquire(blocking=False):
                return self.empty_response(503)
            try:
                return self.events()
            finally:
                self.server.stream_slots.release()
        if path == "/api/state":
            return self.reply(encode(lab.snapshot(initial=True)), "application/json")
        if path.startswith("/api/run/"):
            name = path.removeprefix("/api/run/")
            if safe_name(name):
                folder = lab.folder / "runs"
                try:
                    inside = (folder / name).resolve(strict=True).parent == folder
                except (OSError, RuntimeError):
                    inside = False
                if inside and (data := lab.snapshot(name)):
                    return self.reply(encode(data), "application/json")
        else:
            # The page has exactly three public assets. No URL becomes a filesystem path.
            if path in ASSETS:
                name, mime = ASSETS[path]
                file = STATIC / name
                if file.resolve().is_relative_to(STATIC) and file.is_file():
                    return self.reply(file.read_bytes(), mime)
        self.send_error(404)

    def reply(self, data, mime):
        self.send_response(200)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
                         "object-src 'none'; base-uri 'none'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(data)

    def events(self):
        self.connection.settimeout(STREAM_IDLE_SECONDS)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        lab = self.server.lab
        seen = -1
        heartbeat = time.monotonic() + HEARTBEAT_SECONDS
        idle_deadline = time.monotonic() + STREAM_IDLE_SECONDS
        while not self.server.stop.is_set():
            with lab.condition:
                lab.condition.wait_for(lambda: seen != lab.generation or self.server.stop.is_set(),
                                       timeout=max(0, min(heartbeat, idle_deadline) - time.monotonic()))
                if self.server.stop.is_set() or time.monotonic() >= idle_deadline:
                    return
                first = seen == -1
                changed = seen != lab.generation
                seen = lab.generation
                state = lab.snapshot(initial=first) if changed else None
            remaining = idle_deadline - time.monotonic()
            if remaining <= 0:
                return
            self.connection.settimeout(remaining)
            if changed:
                self.wfile.write(b"event: state\ndata: " + encode(state) + b"\n\n")
                idle_deadline = time.monotonic() + STREAM_IDLE_SECONDS
            if time.monotonic() >= heartbeat:
                self.wfile.write(b": keep-alive\n\n")
                heartbeat = time.monotonic() + HEARTBEAT_SECONDS
            self.wfile.flush()


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lab", type=Path, default=os.environ.get("CX_LAB") or Path.home() / "codex-lab")
    parser.add_argument("--port", type=int)
    parser.add_argument("--demo", action="store_true")
    return parser.parse_args(argv)


def main():
    args = parse_args()
    port = args.port if args.port is not None else (5191 if args.demo else 5190)
    lab = Lab(FIXTURES if args.demo else args.lab, args.demo)
    with Dashboard(lab, port) as server:
        print(f"Dashboard at {server.start_url}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
