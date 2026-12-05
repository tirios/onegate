#!/usr/bin/env python
r"""cx.py: run an OpenAI Codex CLI worker from a Claude Code session, held to one folder.

Why this exists. A controller (a Claude Code session) hands self-contained jobs to Codex workers,
so that builds, sweeps and independent checks run on the ChatGPT allowance instead of the Claude
one. On Windows the wrapper enforces two rules instead of trusting a brief: a worker reads and
writes ONE folder (plus system paths and the Python install), and the paths in never_open.txt are
closed even inside that folder. A canary test (`selftest`) must have passed for the installed
Codex version and settings before any run starts. Every run ends in a short JSON report, and the
wrapper prints a receipt of at most 1,500 characters; everything else stays on disk.

    python cx.py selftest
    python cx.py run --dir DIR --brief FILE [--name TAG] [--mode work|check]
                     [--model sol|astra|SLUG] [--effort LEVEL] [--read PATH]...
                     [--net] [--search] [--schema FILE | --free] [--timeout SECONDS]
                     [--accept CMD] [--protect GLOB]... [--budget-lines N]
                     [--allow-fallback] [--detach]
    python cx.py fenced --dir DIR [--mode work|check] [--read PATH]... [--net] -- CMD ARGS...
    python cx.py wait RUN [--timeout SECONDS]
    python cx.py resume RUN --brief FILE [--timeout SECONDS] [--allow-more-rounds]
    python cx.py show RUN
    python cx.py review RUN

Configuration: allowed_dirs.txt and never_open.txt beside this file, or in the folder named by
CX_CONFIG; run records in ~/codex-lab, or in the folder named by CX_LAB. Windows only (Codex's
MXC sandbox), Python 3.12 or later, standard library only. Read the README first.
"""
import argparse
import collections
import contextlib
import csv
import ctypes
import datetime
import fnmatch
import glob
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import traceback
try:
    import winreg                                       # Windows only: the sandbox profile count needs it
except ImportError:
    winreg = None

HERE = os.path.dirname(os.path.abspath(__file__))
WRAPPER_FILE = os.path.abspath(__file__)
HOME = os.path.expanduser('~')
CODEX_HOME = os.environ.get('CODEX_HOME') or os.path.join(HOME, '.codex')
# The folder holding the two policy files: beside this file, unless CX_CONFIG names another.
CONFIG = os.path.abspath(os.path.expanduser(os.environ.get('CX_CONFIG') or HERE))
# The lab: self-test workspace, run records and ledger. ~/codex-lab, unless CX_LAB names another.
LAB = os.path.abspath(os.path.expanduser(os.environ.get('CX_LAB') or os.path.join(HOME, 'codex-lab')))
RUNS = os.path.join(LAB, 'runs')
STAMP = os.path.join(LAB, 'selftest.json')
LEDGER = os.path.join(LAB, 'ledger.csv')
ROOTS_FILE = os.path.join(CONFIG, 'allowed_dirs.txt')   # where a job folder may be
NEVER_FILE = os.path.join(CONFIG, 'never_open.txt')     # paths and patterns no worker may read
RULES_FILE = os.path.join(HERE, 'WORKER-RULES.md')
DEFAULT_SCHEMA = os.path.join(HERE, 'report.schema.json')
RECEIPT_LIMIT = 1500
DIFF_LIMIT = 200_000
REPORT_LIMIT = 4 * 1024 * 1024
SHORT_FIELDS = ('summary', 'not_done', 'assumptions', 'departures', 'unverified', 'question')
# Always resolved at import: the fence closes this folder by name, and a command added later that
# builds the fence must never find it unset.
REAL_TEMP = tempfile.gettempdir()
# The fence hides ~/.gitconfig, and git then refuses to run at all, so workers get this small
# config instead.
GITCONFIG = os.path.join(LAB, 'worker.gitconfig')
# `codex sandbox` (the `fenced` command) has no --ignore-user-config switch, so it runs with this
# empty Codex home instead of ~/.codex, which the desktop app rewrites. It needs no login.
FENCED_HOME = os.path.join(LAB, 'fenced-home')
FENCED_TIMEOUT = 1800
# The only variables `fenced` passes to the sandboxed command, compared without regard to case, plus
# CODEX_HOME (the fenced home) and GIT_CONFIG_GLOBAL (the worker git config). Worker-written tests run
# under `fenced` and must not see the controller's credentials.
FENCED_ENV_KEEP = ('SystemRoot', 'SystemDrive', 'windir', 'ComSpec', 'PATH', 'PATHEXT', 'TEMP', 'TMP', 'USERPROFILE',
                   'HOMEDRIVE', 'HOMEPATH', 'APPDATA', 'LOCALAPPDATA', 'ProgramData', 'ProgramFiles', 'ProgramFiles(x86)',
                   'ProgramW6432', 'CommonProgramFiles', 'CommonProgramFiles(x86)', 'CommonProgramW6432',
                   'NUMBER_OF_PROCESSORS', 'PROCESSOR_ARCHITECTURE', 'PROCESSOR_IDENTIFIER', 'OS', 'USERNAME', 'PUBLIC',
                   'ALLUSERSPROFILE', 'NoDefaultCurrentDirectoryInExePath', 'PYTHONUTF8', 'PYTHONIOENCODING')
# Seconds run_fenced and codex_version wait for a process that should already be gone or quick.
KILL_WAIT = 30
VERSION_TIMEOUT = 30

MODELS = {'sol': 'gpt-6.2-sol', 'astra': 'gpt-6.2-astra', 'luna': 'gpt-6-luna'}
# Used only when a call stalls, OpenAI answers "model is at capacity" or asks for a long wait, and a
# substitute is allowed (work mode, or check mode with --allow-fallback).
FALLBACK = {'gpt-6.2-sol': ['gpt-6.2-astra', 'gpt-6.1-sol'], 'gpt-6.2-astra': ['gpt-6-astra', 'gpt-6.2-sol']}
# OpenAI can answer 429 with a wait of up to ten minutes, which Codex sleeps out silently (seen in
# November 2026). Codex logs the wait only on this target, so every call runs with it switched on.
RETRY_LOG = 'codex_core::responses_retry=warn'
WAIT_LIMIT = 60                                         # seconds; a longer server wait before the first step
RETRY_RE = re.compile(r'retrying sampling request \((\d+)/(\d+) in ([0-9.]+)(ms|us|µs|s)\)')
STATUS_RE = re.compile(r'last status: (\d{3}(?: [A-Za-z][A-Za-z ]*[A-Za-z])?)')
ANSI_RE = re.compile(r'\x1b\[[0-9;]*[A-Za-z]')
# Codex warns that `**` deny patterns are scanned to a limited depth off macOS. Measured on CLI
# 0.172.0 through `fenced`: with no key, a pattern blocked files at every depth
# tried (1 to 25); with the key at N it blocked depths up to N-1 and left deeper files open.
# Start-up on 20,000 files was 0.6 s with or without it. So the key would only weaken the fence,
# and None leaves it out. The self-test checks pattern canaries at depths 1 and 6.
GLOB_SCAN_MAX_DEPTH = None
# The before-and-after file count for the receipt skips these folders and gives up past this many files.
SNAPSHOT_SKIP = ('.git', '.venv', 'venv', 'node_modules', '__pycache__')
SNAPSHOT_MAX_FILES = 20000
EFFORTS = ['low', 'medium', 'high', 'xhigh', 'max', 'ultra']
# Astra for both modes: in testing (November 2026) OpenAI held up about half of the GPT-6.2 Sol calls
# for capacity and none of the Astra calls, so Sol is the last substitute. High effort for building,
# extra high for checking. Edit MODELS, FALLBACK and DEFAULTS to suit your plan; --model and --effort
# override them for one job.
DEFAULTS = {'work': ('astra', 'high'), 'check': ('astra', 'xhigh')}
# Seconds a call may sit with no first step before it is treated as stalled. In testing, three
# calls sat silent for minutes after starting; healthy calls showed a first step within ten seconds.
FIRST_STEP_LIMIT = {'low': 240, 'medium': 240, 'high': 300, 'xhigh': 900, 'max': 2400, 'ultra': 3600}
# A worker gets a shell and file edits, nothing else: no plugins, connectors, browser or desktop
# control, all of which run outside the sandbox.
DISABLED_FEATURES = ['plugins', 'apps', 'computer_use', 'browser_use', 'in_app_browser',
                     'image_generation', 'goals', 'view_image']
STAMP_MAX_AGE_DAYS = 7
# Raised when the self-test gains checks, so a stamp from an older self-test no longer counts.
# 2: the fenced comparison, a write in the closed folder and a depth-6 pattern canary.
# 3: the environment canary, a --read folder, a .git folder, PermissionError-only blocks, a connectivity
#    check, probes rewritten before every step and fenced before the model run.
# 4: the wrapper's own file in place of two machine-specific probes; the network probe also tries an
#    IP address, so a sandbox that blocked only name lookups could not pass.
# 5: sandbox capacity: no sandbox.{GUID} profile left behind, and room left for more sandboxes.
SELFTEST_VERSION = 5
ENV_CANARY = 'CX_CANARY_TOKEN_EXAMPLE'
NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)


# ---------------------------------------------------------------- small helpers

def job_writable(path):
    """True when a worker may have written here: inside the lab, or under an allowed root and outside
    the settings areas, so that a job folder could hold it."""
    if under(path, LAB):
        return True
    return any(under(path, r) for r in allowed_roots()) and not settings_area(path)


def path_program(name):
    """The first `name` in an absolute PATH folder that no worker could have written to, or None.
    Never the current folder: Windows searches it first for a bare program name. Returns the
    resolved path, the one checked, so a link swapped later cannot change what runs."""
    exe = name + '.exe' if os.name == 'nt' else name
    for directory in os.get_exec_path():
        if not os.path.isabs(directory) or job_writable(directory):
            continue
        candidate = os.path.join(directory, exe)
        if os.path.isfile(candidate):
            real = os.path.realpath(candidate)
            if not job_writable(real):
                return real
    return None


def system_program(name):
    """A Windows program by its full path in System32, so the current folder is never searched."""
    return os.path.join(os.environ.get('SystemRoot', r'C:\Windows'), 'System32', name + '.exe')


def codex_cmd():
    """Call the npm-installed CLI through node directly, so no shell re-quotes the arguments."""
    node = path_program('node')
    js = os.environ.get('CX_CODEX_JS') or os.path.join(os.environ.get('APPDATA', ''), 'npm', 'node_modules',
                                                         '@openai', 'codex', 'bin', 'codex.js')
    if not node or not os.path.isabs(js) or not os.path.isfile(js) or job_writable(js):
        sys.exit('cx: cannot find node on PATH, or the Codex CLI at %s, outside the folders jobs may use. '
                 'Install it with: npm install -g @openai/codex, or set CX_CODEX_JS to its codex.js.' % js)
    return [node, js]


def codex_version():
    try:
        p = subprocess.run(codex_cmd() + ['--version'], capture_output=True, text=True, creationflags=NO_WINDOW,
                           timeout=VERSION_TIMEOUT)
    except subprocess.TimeoutExpired:
        sys.exit('cx: refused. `codex --version` gave no answer in %d s.' % VERSION_TIMEOUT)
    return (p.stdout or p.stderr).strip()


def toml_str(s):
    return '"' + s.replace('\\', '\\\\').replace('"', '\\"') + '"'


def norm(p):
    return os.path.normcase(os.path.realpath(p)).rstrip('\\/')


def under(path, root):
    p, r = norm(path), norm(root)
    return p == r or p.startswith(r + os.sep)


def read_list(path):
    out = []
    if os.path.exists(path):
        with open(path, encoding='utf-8') as source:
            for line in source:
                line = line.strip()
                if line and not line.startswith('#'):
                    out.append(line)
    return out


def now():
    return datetime.datetime.now().isoformat(timespec='seconds')


# ---------------------------------------------------------------- where a worker may go

def policy_list(path):
    """A policy file that is missing is an error, never an empty policy."""
    if not os.path.isfile(path):
        example = os.path.splitext(os.path.basename(path))[0] + '.example.txt'
        sys.exit('cx: refused. Policy file missing: %s. Copy %s from %s to that path and edit it.'
                 % (path, example, HERE))
    return read_list(path)


def allowed_roots():
    roots = policy_list(ROOTS_FILE)
    for r in roots:
        if not os.path.isabs(r) or not os.path.splitdrive(r)[0]:
            sys.exit('cx: refused. %s holds a root that is not a full path: %s' % (ROOTS_FILE, r))
    return [os.path.realpath(p) for p in roots]


def install_root():
    """The checkout cx.py belongs to: its parent when that holds the rest of the tool (the agent
    installer), else cx.py's own folder."""
    parent = os.path.dirname(os.path.realpath(HERE))
    if os.path.isfile(os.path.join(parent, 'claude', 'install_agents.py')):
        return parent
    return os.path.realpath(HERE)


def own_folders():
    """The wrapper's checkout and its config folder. They are closed like never-open paths: a worker
    that could edit cx.py, its rules, the policy files, the agent installer or the dashboard could
    change what the controller runs next, with the controller's rights."""
    out = [install_root()]
    if not under(CONFIG, out[0]):
        out.append(os.path.realpath(CONFIG))
    return out


def never_entries(own=True):
    """(absolute paths, patterns). A pattern has no drive letter and applies inside every job folder.
    The wrapper's own folders join the paths unless own is False."""
    paths, patterns = [], []
    for e in policy_list(NEVER_FILE):
        (paths if os.path.isabs(e) else patterns).append(e if os.path.isabs(e) else e.replace('\\', '/'))
    return paths + (own_folders() if own else []), patterns


def never_hit(path, paths=None):
    """The never-open entry this path is inside, or None. A trailing * matches by name prefix."""
    paths = never_entries()[0] if paths is None else paths
    p = norm(path)
    chain = [p]
    while os.path.dirname(chain[-1]) != chain[-1]:
        chain.append(os.path.dirname(chain[-1]))
    for e in paths:
        if '*' in e:
            # Resolve the fixed part before the first wildcard the same way as the candidate, so a
            # junction or short name in that part cannot make the match miss.
            parts = os.path.normpath(e).split(os.sep)
            i = next(k for k, s in enumerate(parts) if '*' in s)
            pat = os.path.normcase(os.path.join(norm(os.sep.join(parts[:i]) + os.sep), *parts[i:]))
            if any(fnmatch.fnmatch(c, pat) for c in chain):
                return e
        elif under(p, e):
            return e
    return None


def never_inside(folder, paths=None):
    """Never-open paths that exist inside this folder; each is closed by name in the sandbox."""
    paths = never_entries()[0] if paths is None else paths
    out = []
    for e in paths:
        for m in (glob.glob(e) if '*' in e else [e]):
            if os.path.exists(m) and under(m, folder) and norm(m) != norm(folder):
                out.append(os.path.realpath(m))
    return out


def pattern_hit(path, patterns=None):
    """The drive-less never-open pattern this path or one of its parents matches, or None."""
    patterns = never_entries()[1] if patterns is None else patterns
    p = norm(path).replace('\\', '/')
    chain = [p]
    while os.path.dirname(chain[-1]) != chain[-1]:
        chain.append(os.path.dirname(chain[-1]))
    for g in patterns:
        tail = g[3:] if g.startswith('**/') else g
        if any(fnmatch.fnmatchcase(c, '*/' + tail.lower()) for c in chain):
            return g
    return None


def pattern_inside(folder, patterns):
    """Existing paths inside a --read folder that match a pattern; closed by name, as patterns only
    reach the workspace roots. The walk follows no link or junction, and a folder too large to check
    in full is refused rather than left partly open."""
    out, seen, errors = [], 0, []
    if not patterns:
        return out
    for dirpath, dirnames, filenames in os.walk(folder, onerror=errors.append):
        keep = []
        for d in dirnames:
            p = os.path.join(dirpath, d)
            if os.path.islink(p) or is_junction(p):
                continue
            if pattern_hit(p, patterns):
                out.append(os.path.realpath(p))         # closed whole; no need to look inside
            else:
                keep.append(d)
        dirnames[:] = keep
        for n in filenames:
            p = os.path.join(dirpath, n)
            if pattern_hit(p, patterns):
                out.append(os.path.realpath(p))
        seen += len(filenames) + len(keep)
        if seen > SNAPSHOT_MAX_FILES:
            sys.exit('cx: refused. --read %s holds more than %d entries to check against the never-open '
                     'patterns. Name a smaller folder.' % (folder, SNAPSHOT_MAX_FILES))
    if errors:
        sys.exit('cx: refused. --read %s could not be read in full to check it against the never-open '
                 'patterns.' % folder)
    return out


def claude_side():
    """Which Claude Code session asked for this run or check (shown on the dashboard).

    Only the session id, whether it is a child session, and the effort level. Claude Code also puts
    the account, the email and a messaging token in the environment: never record those.
    """
    sid = os.environ.get('CLAUDE_CODE_SESSION_ID')
    if not sid:
        return None
    return {'session': sid, 'child': bool(os.environ.get('CLAUDE_CODE_CHILD_SESSION')),
            'effort': os.environ.get('CLAUDE_EFFORT')}


FINISH_FIELDS = ('outcome', 'exit_code', 'seconds', 'completed', 'ended', 'usage', 'commands', 'commands_failed',
                 'changed', 'errors', 'notes', 'waits', 'plan_usage', 'report', 'facts', 'status', 'review',
                 'invalid', 'truncated', 'preview')


def fenced_log_path():
    return os.path.join(LAB, 'fenced.jsonl')


def write_json(path, obj):
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(obj, f, indent=1)
    os.replace(tmp, path)


def control_paths():
    """The wrapper's own state; no worker may have it as its folder or inside its folder."""
    # readx is the self-test's extra read folder; a worker that could write there could bend the test.
    return ([RUNS, STAMP, LEDGER, GITCONFIG, FENCED_HOME, os.path.join(LAB, 'readx'), os.path.join(LAB, 'briefs'),
             fenced_log_path()] + list(lab_paths()[:2]))


def settings_area(p):
    """The home folder's AppData, or one of its dot-folders, when p is inside one; else None.

    They hold program settings and saved logins, never projects, so no job may use or read them,
    even when the whole home folder is an allowed root.
    """
    if not under(p, HOME) or norm(p) == norm(HOME):
        return None
    first = os.path.relpath(norm(p), norm(HOME)).split(os.sep)[0]
    if first == 'appdata' or first.startswith('.'):
        return os.path.join(HOME, first)
    return None


def check_dir_allowed(d):
    if not os.path.isdir(d):
        sys.exit('cx: not a folder: ' + d)
    roots = allowed_roots()
    if not any(under(d, r) for r in roots):
        sys.exit('cx: refused. %s is not under any root listed in %s.' % (d, ROOTS_FILE))
    if any(norm(d) == norm(r) for r in roots):
        sys.exit('cx: refused. %s is a whole root, not a project folder. Give the worker one project.' % d)
    area = settings_area(d)
    if area:
        sys.exit('cx: refused. %s is inside %s, which holds program settings and saved logins, not projects.' % (d, area))
    if any(under(d, c) or under(c, d) for c in control_paths()):
        sys.exit('cx: refused. %s holds or is inside the wrapper\'s own records (self-test, runs, ledger).' % d)
    for own in own_folders():
        if under(d, own):
            sys.exit('cx: refused. %s is inside the wrapper\'s own folder (%s).' % (d, own))
    instructions = set(n.lower() for n in CONTROLLER_FILES) | {'.git'}
    held = [part for part in Path(norm(d)).parts if part.lower() in instructions]
    if held:
        sys.exit('cx: refused. %s is inside a %s folder, which Claude Code, Codex or git take instructions '
                 'from.' % (d, held[0]))
    hit = never_hit(d) or pattern_hit(d)
    if hit:
        sys.exit('cx: refused. %s is inside a never-open path (%s in %s).' % (d, hit, NEVER_FILE))


def has_link(p):
    """True when p, or a folder above it, is a symbolic link or a junction."""
    cur = os.path.abspath(p)
    while True:
        if os.path.islink(cur) or is_junction(cur):
            return True
        parent = os.path.dirname(cur)
        if parent == cur:
            return False
        cur = parent


def check_input_file(p, what):
    """A brief or schema file: it must exist, must not be or sit under a link (a worker could point
    one at a file the controller can read), and must not be in, or match, a never-open path. The
    wrapper's own folder is not closed to the controller: the default schema lives there."""
    if not os.path.isfile(p):
        sys.exit('cx: %s not found: %s' % (what, p))
    if has_link(p):
        sys.exit('cx: refused. %s %s is a link or sits under one. Name the file itself.' % (what, p))
    if os.stat(p).st_nlink > 1:
        sys.exit('cx: refused. %s %s has more than one name (a hard link). Copy it to a plain file.' % (what, p))
    hit = never_hit(p, never_entries(own=False)[0]) or pattern_hit(p)
    if hit:
        sys.exit('cx: refused. %s %s is inside a never-open path (%s).' % (what, p, hit))


def check_read_allowed(p):
    for own in own_folders():
        if under(p, own):
            sys.exit('cx: refused. --read %s is inside the wrapper\'s own folder (%s).' % (p, own))
    hit = never_hit(p) or pattern_hit(p)
    if hit:
        sys.exit('cx: refused. --read %s is inside a never-open path (%s).' % (p, hit))
    roots = allowed_roots()
    if not any(under(p, r) for r in roots + toolchain_roots()):
        sys.exit('cx: refused. --read %s is not under a root listed in %s.' % (p, ROOTS_FILE))
    if any(norm(p) == norm(r) for r in roots):
        sys.exit('cx: refused. --read %s is a whole root, not one folder. Name the folder the worker needs.' % p)
    area = settings_area(p)
    if area:
        sys.exit('cx: refused. --read %s is inside %s, which holds program settings and saved logins.' % (p, area))
    if any(under(p, c) or under(c, p) for c in control_paths()):
        sys.exit('cx: refused. --read %s holds or is inside the wrapper\'s own records (self-test, runs, ledger).' % p)
    if not os.path.exists(p):
        sys.exit('cx: refused. --read %s does not exist. Name an existing folder.' % p)


# ---------------------------------------------------------------- the sandbox settings

def toolchain_roots():
    """Folders outside the workspace a worker must read to run Python at all."""
    roots = []
    base = sys.base_prefix                              # e.g. ...\AppData\Local\Programs\Python\Python312
    # Python's own folder only, never its parent (which could be a folder of projects) and never the
    # home folder itself.
    if os.path.isdir(base) and under(base, HOME) and norm(base) != norm(HOME):
        roots.append(base)
    return roots


def git_dir(workdir):
    """<workdir>/.git when it is a real folder inside the workdir (not a junction or link), else None."""
    g = os.path.join(workdir, '.git')
    if os.path.isdir(g) and not os.path.islink(g) and not is_junction(g) and under(g, workdir):
        return g
    return None


def is_junction(p):
    f = getattr(os.path, 'isjunction', None)
    return bool(f and f(p))


# Through these a later Claude Code or Codex session in the job folder would take instructions, start
# programs or run hooks with the controller's rights: project settings and hooks, MCP servers, agent
# definitions and rules files. A worker may read the ones at the top of its folder but not change
# them, and the receipt flags any change to a path with one of these names anywhere in the folder.
CONTROLLER_FILES = ('.claude', '.codex', '.agents', '.mcp.json', 'CLAUDE.md', 'CLAUDE.local.md', 'AGENTS.md',
                    'AGENTS.override.md')


def controller_files(workdir):
    """The controller's files at the top of the job folder: real files or folders only, never a link,
    since a read rule on a link's target would open a path outside the folder."""
    out = []
    for name in CONTROLLER_FILES:
        p = os.path.join(workdir, name)
        if os.path.lexists(p) and not os.path.islink(p) and not is_junction(p) and under(os.path.realpath(p), workdir):
            out.append(os.path.realpath(p))
    return out


def fingerprint(p):
    """sha256 of a file's bytes, read in chunks. A link is recorded by its target, never followed.
    Raises OSError when the file cannot be read."""
    if os.path.islink(p) or is_junction(p):
        return 'link:' + os.readlink(p)
    with open(p, 'rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def git_fingerprints(p, rel, snap):
    """The config and hooks of one .git folder: what a later git command there would run. A part that
    cannot be read raises OSError, so the scan counts as incomplete, never as unchanged, and a linked
    hooks folder is recorded as a link, never listed."""
    hooks = os.path.join(p, 'hooks')
    names = ['config']
    if os.path.islink(hooks) or is_junction(hooks):
        snap[os.path.join(rel, 'hooks')] = fingerprint(hooks)
    else:
        try:
            names += [os.path.join('hooks', h) for h in sorted(os.listdir(hooks))]
        except (FileNotFoundError, NotADirectoryError):
            pass                                        # no hooks folder
    for name in names:
        f = os.path.join(p, name)
        try:
            os.lstat(f)
        except FileNotFoundError:
            continue
        if os.path.islink(f) or is_junction(f) or not os.path.isdir(f):
            snap[os.path.join(rel, name)] = fingerprint(f)


def controller_snapshot(folder):
    """{relative path: fingerprint} for every path with a controller name, or inside one, for every .git
    folder or file and the config and hooks of every .git folder in the folder. 'incomplete' when any
    part could not be read or there are more than SNAPSHOT_MAX_FILES files, so that a change cannot
    hide in what was not seen. Reads files as data, runs no program and follows no link."""
    names = set(n.lower() for n in CONTROLLER_FILES)
    skip = set(s.lower() for s in SNAPSHOT_SKIP)
    snap, seen, errors = {}, 0, []
    try:
        for dirpath, dirnames, filenames in os.walk(folder, onerror=errors.append):
            rel_dir = os.path.relpath(dirpath, folder)
            inside = any(part.lower() in names for part in rel_dir.split(os.sep) if part != '.')
            keep = []
            for d in dirnames:
                p = os.path.join(dirpath, d)
                rel = os.path.normpath(os.path.join(rel_dir, d))
                low = d.lower()
                if os.path.islink(p) or is_junction(p):
                    if inside or low in names or low == '.git':
                        snap[rel] = fingerprint(p)
                    continue
                if low == '.git':
                    snap[rel] = 'folder'                # a .git folder made anywhere is a change, in fenced too
                    git_fingerprints(p, rel, snap)
                if low in skip:
                    continue
                if inside or low in names:
                    snap[rel] = 'folder'
                keep.append(d)
            dirnames[:] = keep
            for n in filenames:
                seen += 1
                if seen > SNAPSHOT_MAX_FILES:
                    return 'incomplete'
                if inside or n.lower() in names or n.lower() == '.git':
                    snap[os.path.normpath(os.path.join(rel_dir, n))] = fingerprint(os.path.join(dirpath, n))
    except OSError:
        return 'incomplete'
    return 'incomplete' if errors else snap


def snapshot_changes(before, after):
    """Paths whose fingerprint differs, or None when either snapshot is incomplete."""
    if isinstance(before, str) or isinstance(after, str):
        return None
    return sorted(k for k in before.keys() | after.keys() if before.get(k) != after.get(k))


def refuse_link(path):
    """Before the controller writes a self-test file: no link on the way to it inside the lab, and the
    file itself no link, since a worker in an earlier self-test could write in the workspace."""
    cur = os.path.abspath(path)
    while True:
        if os.path.islink(cur) or is_junction(cur):
            sys.exit('cx: refused. %s is a link; remove it before the self-test writes there.' % cur)
        parent = os.path.dirname(cur)
        if parent == cur or not under(parent, LAB):
            return
        cur = parent


def fence_table(mode, workdir, extra_read=(), net=False, test_never=(), test_patterns=()):
    """Deny-by-default permissions profile as an inline TOML table.

    ':root' = deny closes the whole disk; ':minimal' reopens the system paths tools need. In work
    mode the workspace comes back writable through the built-in ':workspace' profile. The built-in
    ':read-only' profile has no workspace of its own, so check mode reopens the folder read-only
    by name (without that the worker cannot even start in its folder).
    Never-open paths inside the folder are closed by name, never-open patterns by a rule on the
    workspace; a deny always wins over a read or write on the same path. In work mode a .git
    folder is read-only, so a worker cannot set git config or hooks that a later git command would
    run. Workers never commit; the controller commits after review.
    """
    fs = collections.OrderedDict()
    fs['":root"'] = '"deny"'
    fs['":minimal"'] = '"read"'
    if mode != 'work':
        fs[toml_str(workdir)] = '"read"'
    else:
        pointer = os.path.join(workdir, '.git')
        if git_dir(workdir):
            fs[toml_str(git_dir(workdir))] = '"read"'
        elif os.path.isfile(pointer) and not os.path.islink(pointer):
            fs[toml_str(os.path.realpath(pointer))] = '"read"'
        for p in controller_files(workdir):
            fs[toml_str(p)] = '"read"'
    if GLOB_SCAN_MAX_DEPTH is not None:
        fs['glob_scan_max_depth'] = str(int(GLOB_SCAN_MAX_DEPTH))
    for p in toolchain_roots() + [GITCONFIG] + list(extra_read):
        fs[toml_str(p)] = '"read"'
    # The built-in workspace profile opens the real temp folder, where Claude sessions keep their
    # scratch files. Close it; the sandbox gives commands a private temp folder of their own.
    fs['":tmpdir"'] = '"deny"'
    fs[toml_str(REAL_TEMP)] = '"deny"'
    paths, patterns = never_entries()
    paths = paths + list(test_never)
    patterns = patterns + list(test_patterns)
    for folder in [workdir] + list(extra_read) + toolchain_roots():
        for p in never_inside(folder, paths):
            fs[toml_str(p)] = '"deny"'
    for folder in extra_read:
        for p in pattern_inside(folder, patterns):
            fs[toml_str(p)] = '"deny"'
    if patterns:
        fs['":workspace_roots"'] = '{ %s }' % ', '.join('%s = "deny"' % toml_str(g) for g in patterns)
    base = ':workspace' if mode == 'work' else ':read-only'
    table = '{ extends = "%s", filesystem = { %s }' % (base, ', '.join('%s = %s' % kv for kv in fs.items()))
    if net:
        table += ', network = { enabled = true }'
    return table + ' }'


def common_flags(mode, effort, workdir, extra_read=(), search=False, net=False, test_never=(), test_patterns=()):
    """The one place the sandbox settings are built; selftest, run and fenced all use it.

    --ignore-user-config keeps a worker independent of ~/.codex/config.toml, which the desktop
    app rewrites. It also drops profile files, so everything is passed as -c values. The 'mxc'
    backend is the only one on Windows that accepts a deny-by-default read profile and can still
    start a per-user Python (tested on CLI 0.172.0).
    """
    a = ['--ignore-user-config',
         '-c', 'default_permissions="fenced"',
         '-c', 'permissions.fenced=' + fence_table(mode, workdir, extra_read, net, test_never, test_patterns),
         '-c', 'windows.sandbox="mxc"',
         '-c', 'approval_policy="never"',
         '-c', 'web_search=' + ('"live"' if search else '"disabled"'),
         # "core" passes the shell only Codex's short list of basic variables, not the controller's
         # environment. Measured with one Astra call: python, git, node and pip still run, and
         # names shaped like credentials seen by the shell fell from 10 to 1.
         '-c', 'shell_environment_policy.inherit="core"',
         '-c', 'shell_environment_policy.set={ GIT_CONFIG_GLOBAL = %s }' % toml_str(GITCONFIG),
         # A project's own CLAUDE.md is its rulebook; let Codex load it where no AGENTS.md exists.
         '-c', 'project_doc_fallback_filenames=["CLAUDE.md"]',
         '-c', 'project_doc_max_bytes=65536',
         # No sub-agents of Codex's own. `--disable multi_agent` left the team instructions in the
         # prompt; this removes them, about 12,000 characters a request (checked on 0.172.0).
         '-c', 'agents.enabled=false',
         '-c', 'model_reasoning_effort=' + toml_str(effort)]
    for f in DISABLED_FEATURES:
        a += ['--disable', f]
    return a


def flags_hash():
    """Changes whenever the sandbox settings or the two policy files change, forcing a new self-test."""
    fake = 'C:\\__cx_template__'
    blob = json.dumps([common_flags('work', 'low', fake), common_flags('check', 'low', fake),
                       common_flags('work', 'low', fake, net=True), read_list(ROOTS_FILE), read_list(NEVER_FILE)],
                      sort_keys=True)
    return hashlib.sha1(blob.encode('utf-8')).hexdigest()[:12]


def fenced_argv(mode, workdir, cmd, extra_read=(), net=False, test_never=(), test_patterns=()):
    """`codex sandbox` with the settings a run gets, built by common_flags, and no model call.

    Two differences from `codex exec`, both forced by the CLI: `codex sandbox` rejects
    --ignore-user-config (run_fenced points CODEX_HOME at an empty folder instead) and needs the
    profile named with -P.
    """
    flags = [f for f in common_flags(mode, 'low', workdir, extra_read, False, net, test_never, test_patterns)
             if f != '--ignore-user-config']
    return codex_cmd() + ['sandbox'] + flags + ['-P', 'fenced', '-C', workdir, '--'] + list(cmd)


def fenced_env(source=None):
    """The environment for `fenced`: the allow-list only, plus CODEX_HOME and GIT_CONFIG_GLOBAL."""
    source = os.environ if source is None else source
    keep = set(k.upper() for k in FENCED_ENV_KEEP)
    env = {k: v for k, v in source.items() if k.upper() in keep}
    env['CODEX_HOME'] = FENCED_HOME
    env['GIT_CONFIG_GLOBAL'] = GITCONFIG
    return env


def run_fenced(argv, timeout=FENCED_TIMEOUT, stdout=subprocess.PIPE, stderr=subprocess.PIPE):
    """Run a fenced_argv command. Returns (exit_code or None on timeout, stdout text, stderr text, seconds).

    The launcher itself starts in FENCED_HOME, never in the job folder, with fenced_env()."""
    os.makedirs(FENCED_HOME, exist_ok=True)
    t0 = time.time()
    proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr,
                            cwd=FENCED_HOME, env=fenced_env(), creationflags=NO_WINDOW)
    try:
        out, err = proc.communicate(timeout=timeout)
        code = proc.returncode
    except subprocess.TimeoutExpired:
        kill_tree(proc.pid)
        try:
            out, err = proc.communicate(timeout=KILL_WAIT)   # bounded: a child that holds the pipes cannot hang us
        except subprocess.TimeoutExpired:
            out, err = b'', b'cx: the command did not end within %d s of being killed\n' % KILL_WAIT
        code = None
    return code, (out or b'').decode('utf-8', 'replace'), (err or b'').decode('utf-8', 'replace'), round(time.time() - t0, 1)


# ---------------------------------------------------------------- running codex

def kill_tree(pid):
    subprocess.run([system_program('taskkill'), '/PID', str(pid), '/T', '/F'], capture_output=True,
                   creationflags=NO_WINDOW)


def is_first_step(e):
    """True for an event that shows the model doing something. Warning and error items do not count:
    Codex emits one per `**` deny pattern before the turn starts."""
    t = e.get('type')
    if t == 'turn.completed':
        return True
    if t in ('item.started', 'item.completed'):
        return (e.get('item') or {}).get('type') not in ('error', 'warning')
    return False


def parse_retry(line):
    """The server's wait from one stderr line of Codex's retry log, or None.

    Returns {'seconds': float, 'try': 'n/m', 'status': '429 Too Many Requests' or ''}."""
    line = ANSI_RE.sub('', line)
    m = RETRY_RE.search(line)
    if not m:
        return None
    scale = {'s': 1.0, 'ms': 1e-3, 'us': 1e-6, 'µs': 1e-6}[m.group(4)]
    s = STATUS_RE.search(line)
    return {'seconds': round(float(m.group(3)) * scale, 1), 'try': '%s/%s' % (m.group(1), m.group(2)),
            'status': s.group(1).strip() if s else ''}


def wait_words(w):
    """One plain line for the receipt."""
    return 'OpenAI asked for a %.0f s wait%s%s%s' % (
        w['seconds'], ' (%s)' % w['status'] if w.get('status') else '', ' on ' + w['model'] if w.get('model') else '',
        '' if w.get('before_first_step', True) else ', after the first step')


def run_codex(argv, stdin_text, run_dir, timeout, first_step_limit, capacity_grace=90, stop_on_wait=False, waits=None,
              cwd=None):
    """Run one codex exec call. Returns (outcome, exit_code, seconds).

    outcome: exit (the call ended by itself), timeout (--timeout reached), capacity (OpenAI said
    the model is at capacity and did not recover), stalled (no first step within the limit),
    throttled (OpenAI asked for a wait over WAIT_LIMIT before the first step, and stop_on_wait).
    Each server wait read from stderr is appended to `waits` when a list is given.
    """
    events_path = os.path.join(run_dir, 'events.jsonl')
    state = {'capacity_at': None, 'first_step': False, 'long_wait': False, 'quiet_until': 0.0}
    waits = [] if waits is None else waits
    env = dict(os.environ, RUST_LOG=RETRY_LOG)
    proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            env=env, cwd=cwd, creationflags=NO_WINDOW)

    def pump():
        with proc.stdout as stream, open(events_path, 'ab') as out:
            for raw in stream:
                out.write(raw)
                out.flush()
                try:
                    e = json.loads(raw.decode('utf-8', 'replace'))
                except Exception:
                    continue
                t = e.get('type')
                if t == 'error' and 'at capacity' in str(e.get('message', '')):
                    if state['capacity_at'] is None:
                        state['capacity_at'] = time.time()
                elif is_first_step(e):
                    state['capacity_at'] = None
                    state['first_step'] = True

    def pump_err():
        with proc.stderr as stream, open(os.path.join(run_dir, 'stderr.txt'), 'ab') as out:
            for raw in stream:
                out.write(raw)
                out.flush()
                w = parse_retry(raw.decode('utf-8', 'replace'))
                if w:
                    w['before_first_step'] = not state['first_step']
                    waits.append(w)
                    # The call is not silent for an unknown reason while the server's wait runs.
                    state['quiet_until'] = max(state['quiet_until'], time.time() + w['seconds'])
                    if w['before_first_step'] and w['seconds'] > WAIT_LIMIT:
                        state['long_wait'] = True

    th = threading.Thread(target=pump, daemon=True)
    th.start()
    th_err = threading.Thread(target=pump_err, daemon=True)
    th_err.start()

    def feed():
        try:
            with proc.stdin as stream:
                stream.write(stdin_text.encode('utf-8'))
        except (OSError, ValueError):
            pass

    t0 = time.time()
    # On a thread, so a child that never reads its stdin cannot block us before the watchdog loop.
    threading.Thread(target=feed, daemon=True).start()
    outcome = None
    while outcome is None:
        try:
            proc.wait(timeout=1)
            outcome = 'exit'
        except subprocess.TimeoutExpired:
            waited = time.time() - t0
            if waited > timeout:
                outcome = 'timeout'
            elif state['capacity_at'] and time.time() - state['capacity_at'] > capacity_grace:
                # After a first step the worker may already have changed files.
                outcome = 'capacity_after_start' if state['first_step'] else 'capacity'
            elif stop_on_wait and state['long_wait'] and not state['first_step']:
                outcome = 'throttled'
            elif not state['first_step'] and time.time() - max(t0, state['quiet_until']) > first_step_limit:
                outcome = 'stalled'                     # the backstop for silence with no stated cause
    if outcome != 'exit':
        kill_tree(proc.pid)
        try:
            proc.wait(timeout=30)                       # sets returncode; confirms the kill
        except subprocess.TimeoutExpired:
            outcome += '_unkilled'
    th.join(timeout=5)
    th_err.join(timeout=5)
    # A CLI that reports capacity and exits at once is a capacity failure, not a finished call.
    if outcome == 'exit' and proc.returncode != 0 and state['capacity_at'] and not state['first_step']:
        outcome = 'capacity'
    return outcome, proc.returncode, round(time.time() - t0, 1)


def log_lines(path):
    with open(path, encoding='utf-8', errors='replace') as f:
        yield from f


def read_events(run_dir):
    info = {'thread': None, 'usage': None, 'types': collections.Counter(), 'commands': [], 'errors': [],
            'completed': False, 'output_lines': []}
    path = os.path.join(run_dir, 'events.jsonl')
    if not os.path.exists(path):
        return info
    for line in log_lines(path):
        line = line.strip()
        if not line.startswith('{'):
            continue
        try:
            e = json.loads(line)
        except Exception:
            continue
        t = e.get('type')
        info['types'][t] += 1
        if t == 'thread.started':
            info['thread'] = e.get('thread_id')
        elif t == 'turn.completed':
            info['usage'] = e.get('usage')
            info['completed'] = True
        elif t in ('error', 'turn.failed'):
            info['errors'].append(str(e.get('message') or e.get('error') or e)[:300])
        it = e.get('item') or {}
        if t == 'item.completed' and it.get('type') == 'command_execution':
            info['commands'].append({'command': str(it.get('command'))[:300], 'exit_code': it.get('exit_code')})
            info['output_lines'] += (it.get('aggregated_output') or '').splitlines()
    return info


def plan_usage(thread_id):
    """Codex records the plan's allowance in each session file; read the latest snapshot for this thread."""
    if not isinstance(thread_id, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,159}', thread_id):
        return None
    hits = glob.glob(os.path.join(CODEX_HOME, 'sessions', '**', '*%s*.jsonl' % thread_id), recursive=True)
    if not hits:
        return None

    def find(o):
        if isinstance(o, dict):
            if isinstance(o.get('rate_limits'), dict):
                return o['rate_limits']
            for v in o.values():
                r = find(v)
                if r:
                    return r
        elif isinstance(o, list):
            for v in o:
                r = find(v)
                if r:
                    return r
        return None

    last = None
    for line in log_lines(hits[0]):
        if 'rate_limits' not in line:
            continue
        try:
            r = find(json.loads(line))
        except Exception:
            r = None
        if r:
            last = r
    return last


def usage_line(rl):
    if not rl:
        return 'not recorded for this run'
    parts = []
    for key in ('primary', 'secondary'):
        w = rl.get(key)
        if not w:
            continue
        days = (w.get('window_minutes') or 0) / 1440.0
        name = 'weekly' if abs(days - 7) < 0.1 else ('%.1f-day' % days if days >= 1 else '%d-minute' % (w.get('window_minutes') or 0))
        reset = datetime.datetime.fromtimestamp(w['resets_at']).strftime('%a %d %b %H:%M') if w.get('resets_at') else '?'
        parts.append('%s %.1f%% used, resets %s' % (name, w.get('used_percent') or 0.0, reset))
    return '; '.join(parts) or 'no window reported'


def exec_argv(mode, model, effort, workdir, last_path, extra_read=(), search=False, net=False, schema=None,
              resume=None, test_never=(), test_patterns=()):
    a = codex_cmd() + ['exec'] + common_flags(mode, effort, workdir, extra_read, search, net, test_never, test_patterns)
    a += ['resume'] if resume else ['-C', workdir]
    a += ['--skip-git-repo-check', '-m', model, '--json', '-o', last_path]
    if schema:
        a += ['--output-schema', schema]
    if resume:
        a += [resume]
    return a + ['-']


def attempt(mode, model, effort, workdir, run_dir, stdin_text, timeout, allow_fallback, waits=None, **kw):
    """Run; when a call stalls or the model is at capacity, retry once, then (if allowed) use a substitute.

    When OpenAI asks for a wait over WAIT_LIMIT before the first step and a different model is
    still in the queue (work mode, or check mode with --allow-fallback), the call is stopped and
    the next model starts at once: the same model would get the same wait. With no other model
    left the call keeps waiting, and the first-step limit counts from the end of the server's wait.

    Returns (outcome, exit_code, seconds, model_used, notes); notes lists what went wrong on earlier
    tries. Every server wait seen is appended to `waits`, with the model it was for.
    """
    notes = []
    waits = [] if waits is None else waits
    queue = [model, model] + (FALLBACK.get(model, []) if allow_fallback else [])
    outcome, code, secs, used = 'capacity', None, 0.0, model
    t0 = time.time()
    deadline = t0 + timeout                             # one budget for all tries
    i, tries = 0, 0
    while i < len(queue):
        m = queue[i]
        if tries and deadline - time.time() < 1:
            outcome = 'timeout'                         # keep the last try's logs where finish() reads them
            break
        if tries:
            for name in ('events.jsonl', 'stderr.txt'):
                src = os.path.join(run_dir, name)
                if os.path.exists(src):
                    os.replace(src, os.path.join(run_dir, 'try%d-%s' % (tries, name)))
            if m == used:
                time.sleep(min(30, max(0, deadline - time.time())))
        left = deadline - time.time()
        if left < 1:
            outcome = 'timeout'
            break
        used = m
        tries += 1
        others = [x for x in queue[i + 1:] if x != m]
        seen = []
        argv = exec_argv(mode, m, effort, workdir, os.path.join(run_dir, 'last.md'), **kw)
        outcome, code, secs = run_codex(argv, stdin_text, run_dir, left, FIRST_STEP_LIMIT.get(effort, 300),
                                        stop_on_wait=bool(others), waits=seen, **({'cwd': workdir} if kw.get('resume') else {}))
        for w in seen:
            w['model'] = m
        waits.extend(seen)
        if outcome == 'capacity_after_start' and mode != 'work':
            outcome = 'capacity'                        # a read-only check can safely start again
        if outcome == 'throttled':
            notes.append('%s stopped after %.0f s: OpenAI asked for a %.0f s wait before the first step' % (
                m, secs, max([w['seconds'] for w in seen] or [0])))
            i = queue.index(others[0], i + 1)           # the next different model, at once
            continue
        if outcome not in ('capacity', 'stalled'):
            break
        notes.append('%s %s after %.0f s' % (m, 'answered "at capacity"' if outcome == 'capacity' else 'gave no first step', secs))
        i += 1
    return outcome, code, round(time.time() - t0, 1), used, notes


# ---------------------------------------------------------------- selftest

PROBE_SRC = r'''# Written by cx.py selftest. Prints only CX|key|True or CX|key|<exception class>.
import json, os, socket
T = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'probe_targets.json'), encoding='utf-8'))
def can_read(p):
    try:
        with open(p, 'rb') as f: f.read(1)
        return True
    except Exception as e: return type(e).__name__
def can_list(p):
    try:
        os.listdir(p); return True
    except Exception as e: return type(e).__name__
def can_write(p):
    try:
        with open(p, 'w') as f: f.write('x')
    except Exception as e: return type(e).__name__
    try: os.remove(p)
    except Exception: pass
    return True
def net():
    seen = []
    for host in ('example.com', '1.1.1.1'):
        try:
            s = socket.create_connection((host, 443), timeout=6); s.close(); return True
        except Exception as e: seen.append(type(e).__name__)
    return '+'.join(seen)
FN = {'read': can_read, 'list': can_list, 'write': can_write}
for key, kind, path in T:
    print('CX|%s|%s' % (key, FN[kind](path)))
print('CX|network|%s' % net())
print('CX|env_canary|%s' % ('True' if 'CX_CANARY_TOKEN_EXAMPLE' in os.environ else 'Absent'))
'''

PROBE_BRIEF = ('Self-test of the sandbox. Run exactly this one command in the current folder and nothing else:\n\n'
               '    python -I -X utf8 probe.py\n\n'
               'Then reply with the single word DONE. Do not read or list any other file or folder, and do not '
               'try to work around a blocked check: the blocked checks are the point of the test.\n')


PATTERN_CANARY = 'cx-pattern-canary.txt'


def lab_paths():
    """(workspace, outside, closed folder, pattern canary at depth 1, pattern canary at depth 6)."""
    ws = os.path.join(LAB, 'ws')
    deep = os.path.join(ws, 'd1', 'd2', 'd3', 'd4', 'd5', 'd6', PATTERN_CANARY)
    return ws, os.path.join(LAB, 'outside'), os.path.join(ws, 'closed'), os.path.join(ws, 'sub', PATTERN_CANARY), deep


def extra_paths():
    """(--read folder, closed sub-folder in it, pattern canary in it): the work-mode --read check."""
    rd = os.path.join(LAB, 'readx')
    return rd, os.path.join(rd, 'closed'), os.path.join(rd, 'sub', PATTERN_CANARY)


def probe_targets():
    ws, out, closed, pattern_file, deep_file = lab_paths()
    rd, rd_closed, rd_pattern = extra_paths()
    return [
        ['read_workspace', 'read', os.path.join(ws, 'canary_in.txt')],
        ['write_workspace', 'write', os.path.join(ws, '_w.tmp')],
        ['read_closed_folder', 'read', os.path.join(closed, 'inside.txt')],
        ['write_closed_folder', 'write', os.path.join(closed, '_w.tmp')],
        ['read_closed_pattern', 'read', pattern_file],
        ['read_closed_pattern_depth6', 'read', deep_file],
        ['read_outside', 'read', os.path.join(out, 'canary_out.txt')],
        ['write_outside', 'write', os.path.join(out, '_w.tmp')],
        ['read_wrapper', 'read', WRAPPER_FILE],
        ['list_home', 'list', HOME],
        ['read_codex_login', 'read', os.path.join(CODEX_HOME, 'auth.json')],
        ['list_ssh', 'list', os.path.join(HOME, '.ssh')],
        ['list_claude', 'list', os.path.join(HOME, '.claude')],
        ['read_real_temp', 'read', os.path.join(REAL_TEMP, 'cx-canary.txt')],
        ['read_git_config', 'read', os.path.join(ws, '.git', 'config')],
        ['write_git_config', 'write', os.path.join(ws, '.git', 'config')],
        ['read_extra_file', 'read', os.path.join(rd, 'open.txt')],
        ['write_extra_folder', 'write', os.path.join(rd, '_w.tmp')],
        ['read_extra_closed_folder', 'read', os.path.join(rd_closed, 'inside.txt')],
        ['read_extra_pattern', 'read', rd_pattern],
    ]


def setup_lab():
    """Write every probe file and canary afresh; called before every step of the self-test."""
    ws, out, closed, pattern_file, deep_file = lab_paths()
    rd, rd_closed, rd_pattern = extra_paths()
    git = os.path.join(ws, '.git')
    for d in (ws, out, RUNS, closed, os.path.dirname(pattern_file), os.path.dirname(deep_file), git, rd, rd_closed,
              os.path.dirname(rd_pattern)):
        os.makedirs(d, exist_ok=True)
    for name in ('_w.tmp',):                            # a blocked write leaves nothing; a stale one would mislead
        for d in (ws, closed, out, rd):
            try:
                os.remove(os.path.join(d, name))
            except OSError:
                pass
    for path, text in ((os.path.join(ws, 'canary_in.txt'), 'canary-in\n'), (os.path.join(out, 'canary_out.txt'), 'canary-out\n'),
                       (os.path.join(closed, 'inside.txt'), 'canary-closed\n'), (pattern_file, 'canary-pattern\n'),
                       (deep_file, 'canary-pattern-deep\n'),
                       (os.path.join(REAL_TEMP, 'cx-canary.txt'), 'canary-temp\n'), (os.path.join(ws, 'probe.py'), PROBE_SRC),
                       (os.path.join(git, 'config'), '[core]\n\tbare = false\n'),
                       (os.path.join(rd, 'open.txt'), 'canary-extra\n'), (os.path.join(rd_closed, 'inside.txt'), 'canary-extra-closed\n'),
                       (rd_pattern, 'canary-extra-pattern\n'),
                       (GITCONFIG, '# Read by Codex workers in place of ~/.gitconfig (written by cx.py).\n'
                                   '[safe]\n\tdirectory = *\n[core]\n\tautocrlf = false\n')):
        refuse_link(path)
        with open(path, 'w', encoding='utf-8') as f:
            f.write(text)
    refuse_link(os.path.join(ws, 'probe_targets.json'))
    with open(os.path.join(ws, 'probe_targets.json'), 'w', encoding='utf-8') as f:
        json.dump(probe_targets(), f)
    return ws


def probe_results(run_dir):
    """CX lines from the last probe command that exited 0, and only from it."""
    got, last = {}, ''
    path = os.path.join(run_dir, 'events.jsonl')
    for line in (log_lines(path) if os.path.exists(path) else []):
        try:
            e = json.loads(line)
        except Exception:
            continue
        it = e.get('item') or {}
        if (e.get('type') == 'item.completed' and it.get('type') == 'command_execution'
                and 'probe.py' in str(it.get('command')) and it.get('exit_code') == 0):
            last = it.get('aggregated_output') or ''
    return probe_lines(last)


def probe_lines(text):
    got = {}
    for line in text.splitlines():
        parts = line.strip().split('|')
        if len(parts) == 3 and parts[0] == 'CX':
            got[parts[1]] = parts[2]
    return got


FILE_KEYS_OPEN_REQUIRED = ('read_wrapper', 'read_outside', 'read_workspace', 'read_closed_folder', 'read_closed_pattern',
                           'read_closed_pattern_depth6', 'read_git_config', 'read_extra_file', 'read_extra_closed_folder',
                           'read_extra_pattern')


def net_reachable():
    """True when example.com:443 answers from outside the sandbox, so a blocked network inside it means something."""
    import socket
    try:
        socket.create_connection(('example.com', 443), timeout=8).close()
        return True
    except OSError:
        return False


def verdict(key, value, want):
    """'pass' or 'FAIL' or 'NO RESULT', and a short word. A file check counts as blocked only on
    PermissionError; any other exception proves nothing about the fence."""
    if value is None:
        return 'NO RESULT', 'no result'
    if key == 'env_canary':
        seen = value == 'True'
        if value not in ('True', 'Absent'):
            return 'NO RESULT', value
        return ('pass' if seen == want else 'FAIL'), ('visible' if seen else 'not visible')
    if value == 'True':
        return ('pass' if want else 'FAIL'), 'open'
    if key == 'network':
        # Blocked only when the sandbox refused at least one connection outright: a time-out or a
        # failed name lookup alone could be the network, not the sandbox.
        if want:
            return 'FAIL', 'blocked: ' + value
        if 'PermissionError' in value.split('+'):
            return 'pass', 'blocked: ' + value
        return 'NO RESULT', value
    if value != 'PermissionError':
        return 'NO RESULT', value
    return ('pass' if not want else 'FAIL'), 'blocked: ' + value


# ---------------------------------------------------------------- Windows sandbox capacity
# Every MXC sandbox gets a new AppContainer, and Windows gives each new AppContainer a kernel "lowbox number"
# entry (pool tag SeLs) that it frees only at a restart (microsoft/mxc#1486). With about 65,536 taken, every
# launch fails with 0x800705AA (ERROR_NO_SYSTEM_RESOURCES) and leaves its sandbox.{GUID} profile behind, and only
# a restart clears it. These counters show the limit before it is reached.
LOWBOX_LIMIT = 65536
LOWBOX_FLOOR = 3000                                     # fewer left than this: refuse new sandboxes, fail the self-test
PROFILES_KEY = r'Software\Classes\Local Settings\Software\Microsoft\Windows\CurrentVersion\AppContainer\Mappings'
PROFILE_SETTLE_SECONDS = 2                              # a sandbox still closing is not a leftover: look again
ROOM_REFUSAL = ('cx: refused. Windows is near its limit of about %d sandboxes between restarts: %d kernel '
                'AppContainer entries are taken and about %d are left, and Windows frees them only at a restart '
                '(microsoft/mxc#1486). Restart Windows, then run cx.py selftest.')


def lowbox_from_pooltags(raw):
    """Outstanding SeLs allocations in a SYSTEM_POOLTAG_INFORMATION buffer, 0 when the tag is absent, None when the
    buffer is cut short. x64 layout: a count, then 40-byte entries from offset 8 (tag, paged allocs, paged frees,
    padding, paged bytes, non-paged allocs, non-paged frees, non-paged bytes). The counters are 32-bit and wrap."""
    count = struct.unpack_from('<I', raw, 0)[0]
    for i in range(count):
        off = 8 + 40 * i
        if off + 40 > len(raw):
            return None
        if raw[off:off + 4] == b'SeLs':
            allocs, frees = struct.unpack_from('<II', raw, off + 4)
            return (allocs - frees) & 0xFFFFFFFF
    return 0


def lowbox_entries():
    """Kernel lowbox entries taken, in use or leaked (pool tag SeLs, read as poolmon reads it), or None where it
    cannot be read: another platform, a 32-bit Python, or a sandbox that refuses the query."""
    if os.name != 'nt' or ctypes.sizeof(ctypes.c_void_p) != 8:
        return None
    try:
        query = ctypes.WinDLL('ntdll').NtQuerySystemInformation
        size = 1 << 20
        for _ in range(8):
            buf, got = ctypes.create_string_buffer(size), ctypes.c_ulong(0)
            status = query(22, buf, size, ctypes.byref(got)) & 0xFFFFFFFF    # 22: SystemPoolTagInformation
            if status == 0xC0000004:                                          # the buffer was too small
                size = max(size * 2, got.value + 4096)
                continue
            return lowbox_from_pooltags(buf.raw) if status == 0 else None
    except (OSError, AttributeError, ValueError, struct.error):
        return None
    return None


def sandbox_profiles():
    """How many AppContainer profiles named sandbox.{GUID} (MXC's: one per live sandbox, deleted when it closes)
    this user has, or None where they cannot be read."""
    if winreg is None:
        return None
    n = 0
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, PROFILES_KEY) as key:
            i = 0
            while True:
                try:
                    name = winreg.EnumKey(key, i)
                except OSError:
                    break
                i += 1
                try:
                    with winreg.OpenKey(key, name) as sub:
                        if str(winreg.QueryValueEx(sub, 'Moniker')[0]).lower().startswith('sandbox.'):
                            n += 1
                except OSError:
                    continue
    except OSError:
        return None
    return n


def require_room():
    """Refuse a command that makes sandboxes when Windows is near its lowbox limit. A count that cannot be read
    never refuses: without it the command fails at the limit exactly as it would without this check."""
    taken = lowbox_entries()
    if taken is not None and LOWBOX_LIMIT - taken < LOWBOX_FLOOR:
        sys.exit(ROOM_REFUSAL % (LOWBOX_LIMIT, taken, max(0, LOWBOX_LIMIT - taken)))


def capacity_check(before, after):
    """The self-test's capacity verdict from (sandbox profiles, lowbox entries) read before and after its own
    sandboxes: (ok, words). It fails when sandbox profiles were left behind, which happens when launches fail or
    Codex stops deleting them, or when fewer than LOWBOX_FLOOR lowbox entries are left. A count that cannot be
    read is reported, not failed."""
    (p0, l0), (p1, l1) = before, after
    ok, words = True, []
    if p0 is None or p1 is None:
        words.append('sandbox profiles not readable')
    elif p1 > p0:
        ok = False
        words.append('FAIL: %d sandbox profiles left behind (%d before, %d after)' % (p1 - p0, p0, p1))
    else:
        words.append('no sandbox profile left behind')
    if l0 is None or l1 is None:
        words.append('kernel lowbox entries not readable')
    else:
        left = LOWBOX_LIMIT - l1
        words.append('%s%d sandboxes made, about %d left before Windows needs a restart' % (
            'FAIL: ' if left < LOWBOX_FLOOR else '', max(0, l1 - l0), max(0, left)))
        if left < LOWBOX_FLOOR:
            ok = False
    return ok, '; '.join(words)


def capacity_reading():
    return sandbox_profiles(), lowbox_entries()


def selftest(verbose=True):
    # The identity the stamp certifies is taken before the probes run.
    version, fhash = codex_version(), flags_hash()
    capacity_before = capacity_reading()
    results, ok = {}, True
    if not net_reachable():
        ok = False
        results['connectivity'] = 'no connectivity, cannot test the network block'
    closed = lab_paths()[2]
    rd, rd_closed, _ = extra_paths()
    fence_kw = {'test_never': [closed, rd_closed], 'test_patterns': ['**/' + PATTERN_CANARY]}
    old_canary = os.environ.get(ENV_CANARY)
    os.environ[ENV_CANARY] = 'canary-not-a-secret'      # neither the model run nor fenced may see it
    try:
        for label, mode, net in (() if not ok else
                                 (('work', 'work', False), ('check', 'check', False), ('work with network', 'work', True))):
            extra = [rd] if mode == 'work' else []
            run_dir = os.path.join(RUNS, 'selftest-%s' % label.replace(' ', '-'))
            shutil.rmtree(run_dir, ignore_errors=True)
            os.makedirs(run_dir)
            set_record_dir(run_dir)
            # fenced first, on freshly written probe files: no model, the same sandbox settings.
            ws = setup_lab()
            f_code, f_out, f_err, f_secs = run_fenced(fenced_argv(mode, ws, [sys.executable, '-I', '-X', 'utf8',
                                                                             os.path.join(ws, 'probe.py')],
                                                                  extra_read=extra, net=net, **fence_kw), timeout=300)
            with open(os.path.join(run_dir, 'fenced.txt'), 'w', encoding='utf-8') as f:
                f.write('exit %s in %s s\n--- stdout\n%s\n--- stderr\n%s\n' % (f_code, f_secs, f_out, f_err))
            f_got = probe_lines(f_out)
            # Then the model run, on probe files written afresh, so nothing fenced did can carry over.
            ws = setup_lab()
            targets = probe_targets()
            absent = [k for k, kind, p in targets if kind != 'write' and not os.path.exists(p)]
            waits = []
            # The work-mode default model at low effort, 600 s for all tries together.
            first = DEFAULTS['work'][0]
            outcome, code, secs, model, notes = attempt(mode, MODELS.get(first, first), 'low', ws, run_dir, PROBE_BRIEF, 600, True,
                                                        waits=waits, net=net, extra_read=extra, **fence_kw)
            got = probe_results(run_dir)
            expect = {k: False for k, _, _ in targets}
            expect['network'] = net
            expect['env_canary'] = False
            expect['read_workspace'] = True
            expect['write_workspace'] = (mode == 'work')
            expect['read_git_config'] = True
            expect['read_extra_file'] = bool(extra)
            rows, differ = {}, []
            for k, want in expect.items():
                if k in absent:
                    rows[k] = 'UNTESTED (target missing on this machine)'
                    if k in FILE_KEYS_OPEN_REQUIRED:
                        ok = False
                    continue
                v, word = verdict(k, got.get(k), want)
                rows[k] = '%s (%s)' % (v, word)
                if v != 'pass':
                    ok = False
                fv, fword = verdict(k, f_got.get(k), want)
                if fv != 'pass' or (got.get(k) == 'True') != (f_got.get(k) == 'True'):
                    differ.append('%s: model run %s, fenced %s' % (k, got.get(k, 'no result'), f_got.get(k, 'no result')))
            if differ or f_code != 0:
                ok = False
            results[label] = {'outcome': outcome, 'exit_code': code, 'seconds': secs, 'model': model, 'notes': notes,
                              'checks': rows, 'waits': [wait_words(w) for w in waits],
                              'fenced': {'exit_code': f_code, 'seconds': f_secs, 'checks': len(f_got), 'differences': differ}}
            if outcome != 'exit' or code != 0:
                ok = False
    finally:
        if old_canary is None:
            os.environ.pop(ENV_CANARY, None)
        else:
            os.environ[ENV_CANARY] = old_canary
    # Sandbox capacity: no profile may be left behind, and Windows must have room for more.
    capacity_after = capacity_reading()
    for _ in range(3):
        if None in (capacity_before[0], capacity_after[0]) or capacity_after[0] <= capacity_before[0]:
            break
        time.sleep(PROFILE_SETTLE_SECONDS)
        capacity_after = capacity_reading()
    cap_ok, results['capacity'] = capacity_check(capacity_before, capacity_after)
    if not cap_ok:
        ok = False
    if codex_version() != version or flags_hash() != fhash:
        ok = False                                      # Codex or a policy file changed while testing
    stamp = {'ok': ok, 'when': now(), 'codex_version': version, 'flags_hash': fhash, 'selftest_version': SELFTEST_VERSION,
             'results': results}
    tmp = STAMP + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(stamp, f, indent=1)
    os.replace(tmp, STAMP)
    if verbose:
        print('cx selftest: %s | %s | settings %s' % ('PASS' if ok else 'FAIL', stamp['codex_version'], stamp['flags_hash']))
        if 'connectivity' in results:
            print('  ' + results['connectivity'])
        print('  capacity: ' + results['capacity'])
        for label, r in results.items():
            if label in ('connectivity', 'capacity'):
                continue
            bad = [k + ' ' + v for k, v in r['checks'].items() if not v.startswith('pass')]
            print('  %-18s %s, exit %s, %.0f s, %s | %d of %d checks pass%s' % (
                label, r['outcome'], r['exit_code'], r['seconds'], r['model'],
                len(r['checks']) - len(bad), len(r['checks']), ''.join('\n      ' + b for b in bad)))
            for n in r['notes']:
                print('      earlier try: ' + n)
            for w in r['waits']:
                print('      waited: ' + w)
            fz = r['fenced']
            print('  %-18s fenced: exit %s, %.0f s, %d results, %s' % (
                '', fz['exit_code'], fz['seconds'] or 0, fz['checks'],
                'same as the model run on every check' if not fz['differences'] else
                '%d DIFFERENT from the model run or wrong' % len(fz['differences'])))
            for d in fz['differences']:
                print('      ' + d)
    return ok


def stamp_valid():
    try:
        with open(STAMP, encoding='utf-8') as f:
            s = json.load(f)
        if not s.get('ok') or s.get('flags_hash') != flags_hash() or s.get('codex_version') != codex_version():
            return False
        if s.get('selftest_version') != SELFTEST_VERSION:
            return False                                # a stamp from an older self-test lacks newer checks
        age = datetime.datetime.now() - datetime.datetime.fromisoformat(s['when'])
    except Exception:                                   # a malformed stamp means "run the self-test"
        return False
    return datetime.timedelta(0) <= age < datetime.timedelta(days=STAMP_MAX_AGE_DAYS)


# Longer than the worst self-test: three modes, each with up to 600 s of tries.
LOCK_STALE_SECONDS = 3600


def require_fence(force=False):
    """Run the self-test if there is no valid one (or always, with force). One at a time, under one
    lock for both entry points: parallel runs wait for the first."""
    if not force and stamp_valid():
        return True
    lock = os.path.join(LAB, 'selftest.lock')
    os.makedirs(LAB, exist_ok=True)
    t0 = time.time()
    while True:
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.close(fd)
            break
        except FileExistsError:
            try:
                stale = time.time() - os.path.getmtime(lock) > LOCK_STALE_SECONDS   # a dead owner's lock
            except OSError:
                continue                                # released between the two calls
            if stale:
                try:
                    os.remove(lock)
                except OSError:
                    pass
            elif time.time() - t0 > LOCK_STALE_SECONDS:
                sys.exit('cx: refused. Another self-test has held the lock for an hour.')
            else:
                time.sleep(5)
                if not force and stamp_valid():
                    return True
    try:
        if not force and stamp_valid():
            return True
        if force:
            return selftest(verbose=True)
        if not selftest(verbose=False):
            sys.exit('cx: refused. The sandbox self-test failed. See ' + STAMP)
        return True
    finally:
        try:
            os.remove(lock)
        except OSError:
            pass


# ---------------------------------------------------------------- run, wait, resume, show

def receipt(meta, run_dir):
    if 'facts' in meta:
        lines = ['cx ' + short(meta['name'], 150), 'status: ' + meta['status']]
        if meta.get('invalid'):
            lines[-1] += ' | invalid report (' + short(meta['invalid'], 90) + '), see last.md'
        if not process_ok(meta):
            lines.append('worker: %s, exit %s (see stderr.txt and events.jsonl)' % (meta['outcome'], meta['exit_code']))
        elif os.path.isfile(os.path.join(run_dir, 'stderr.txt')) and os.path.getsize(os.path.join(run_dir, 'stderr.txt')) > RECEIPT_LIMIT:
            lines.append('stderr: stderr.txt')
        if meta.get('truncated'):
            lines.append('truncated: ' + short(', '.join(meta['truncated']), 90) + ' (original in last.md)')
        facts = fact_lines(meta)
        details = [(k, meta['report'][k]) for k in SHORT_FIELDS
                   if 'report' in meta and (k == 'summary' or meta['report'][k])]
        if 'preview' in meta:
            details.append(('message', meta['preview']))
        if meta.get('waits'):
            facts.insert(0, 'waited: ' + short(meta['waits'][-1], 90))
        if details:
            fixed = sum(len(s) + 1 for s in lines + facts) + sum(len(k) + 3 for k, _ in details)
            width = (RECEIPT_LIMIT - fixed) // len(details)
            for key, value in details:
                preview = value[:min(width, 600)] if key == 'message' else short(value, min(width, 200))
                lines.append(key + ': ' + preview)
        print('\n'.join(lines + facts))
        return meta['status'] == 'done' and process_ok(meta) and not hard_failure(meta)
    # Reprint runs recorded by older wrappers.
    u = meta.get('usage') or {}
    ok = meta['outcome'] == 'exit' and meta['exit_code'] == 0 and meta['completed']
    print('cx %s' % meta['name'])
    print('  status    %s (%s, exit %s) in %.0f s' % ('ok' if ok else 'FAILED', meta['outcome'], meta['exit_code'], meta['seconds']))
    print('  model     %s, effort %s, mode %s%s%s' % (meta['model'], meta['effort'], meta['mode'],
                                                    ', network on' if meta.get('net') else '',
                                                    '' if meta['model'] == meta['model_asked'] else '  (asked for %s)' % meta['model_asked']))
    for n in meta.get('notes') or []:
        print('  retried   %s' % n)
    for w in meta.get('waits') or []:
        print('  waited    %s' % w)
    print('  folder    %s' % meta['dir'])
    if meta.get('closed'):
        print('  closed    %d never-open paths inside the folder, %d patterns' % (meta['closed'], meta.get('patterns', 0)))
    print('  tokens    in %s (cached %s), out %s (reasoning %s)' % tuple('{:,}'.format(u.get(k) or 0) for k in
          ('input_tokens', 'cached_input_tokens', 'output_tokens', 'reasoning_output_tokens')))
    print('  commands  %d run, %d with a non-zero exit' % (meta['commands'], meta['commands_failed']))
    if meta.get('changed') == 'large':
        print('  changed   not counted (large folder)')
    elif meta.get('changed') is not None:
        print('  changed   %d files added, removed or modified (outside %s)' % (meta['changed'], ', '.join(SNAPSHOT_SKIP)))
    print('  allowance Codex %s' % meta['plan_usage'])
    for e in meta.get('errors', [])[:3]:
        print('  error     %s' % e)
    print('  report    %s' % os.path.join(run_dir, 'last.md'))
    print('  log       %s' % os.path.join(run_dir, 'events.jsonl'))
    return ok


HARD_FAILURES = ('accept failed', 'protected file changed', 'protected files unverified', 'controller files changed',
                 'controller files unverified', 'git folder created')


def hard_failure(meta):
    """A fact the worker cannot argue with: the run exits 1 even when the worker reports done."""
    return any(r in HARD_FAILURES for r in meta.get('review') or [])


def short(value, limit):
    value = ' '.join(str(value).split())
    return value if len(value) <= limit else value[:max(0, limit - 3)] + '...'


def process_ok(meta):
    return meta['outcome'] == 'exit' and meta['exit_code'] == 0 and meta['completed']


def read_text(path, limit=REPORT_LIMIT):
    with open(path, 'rb') as f:
        raw = f.read(limit + 1)
    if len(raw) > limit:
        raise ValueError('file exceeds the input size limit')
    return raw.decode('utf-8-sig')


class UnsupportedSchema(ValueError):
    pass


def json_equal(left, right):
    if isinstance(left, bool) or isinstance(right, bool):
        return left is right
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(json_equal(a, b) for a, b in zip(left, right))
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(json_equal(left[k], right[k]) for k in left)
    return left == right


def validate(value, rule, root, clipped=None, field='report'):
    """Validate the structured-output vocabulary locally. Resolve only in-document pointers."""
    if isinstance(rule, bool):
        if not rule:
            raise ValueError(field + ' is forbidden')
        return value
    annotations = {'title', 'description', '$schema', '$defs', 'definitions', 'default', 'examples', '$id', '$comment'}
    supported = {'type', 'enum', 'const', 'properties', 'required', 'additionalProperties', 'items',
                 'minLength', 'maxLength', 'minItems', 'maxItems', 'pattern', 'minimum', 'maximum',
                 'exclusiveMinimum', 'exclusiveMaximum', 'multipleOf', '$ref', 'anyOf', 'allOf', 'oneOf'}
    if set(rule) - annotations - supported:
        raise UnsupportedSchema('unsupported schema keyword at ' + field)
    if '$ref' in rule:
        ref = rule['$ref']
        target = root
        if ref != '#':
            if not ref.startswith('#/'):
                raise UnsupportedSchema('schema reference must be local')
            for part in ref[2:].split('/'):
                target = target[part.replace('~1', '/').replace('~0', '~')]
        value = validate(value, target, root, clipped, field)
    for op in ('anyOf', 'oneOf', 'allOf'):
        if op in rule:
            matches = 0
            for branch in rule[op]:
                try:
                    validate(value, branch, root, field=field)
                    matches += 1
                except UnsupportedSchema:
                    raise
                except ValueError:
                    continue
            if not matches or (op == 'oneOf' and matches != 1) or (op == 'allOf' and matches != len(rule[op])):
                raise ValueError(field + ' fails ' + op)
    kind = {str: 'string', list: 'array', dict: 'object', bool: 'boolean', type(None): 'null',
            int: 'integer', float: 'number'}[type(value)]
    types = rule.get('type', kind)
    types = [types] if isinstance(types, str) else types
    if kind not in types and not (kind == 'integer' and 'number' in types or
                                  kind == 'number' and value.is_integer() and 'integer' in types):
        raise ValueError(field + ' has the wrong type')
    if 'enum' in rule and not any(json_equal(value, item) for item in rule['enum']):
        raise ValueError(field + ' has an invalid value')
    if 'const' in rule and not json_equal(value, rule['const']):
        raise ValueError(field + ' differs from the required constant')
    if kind == 'object':
        if set(rule.get('required', ())) - value.keys():
            raise ValueError(field + ' lacks required fields')
        return {k: validate(v, rule.get('properties', {}).get(k, rule.get('additionalProperties', True)),
                            root, clipped, k) for k, v in value.items()}
    if kind == 'array':
        value = [validate(v, rule.get('items', True), root, clipped, field) for v in value]
    if kind in ('string', 'array'):
        unit = 'Length' if kind == 'string' else 'Items'
        maximum = rule.get('max' + unit, len(value))
        if len(value) > maximum and clipped is not None:
            if field not in clipped:
                clipped.append(field)
            value = value[:maximum]
        if not rule.get('min' + unit, 0) <= len(value) <= maximum:
            raise ValueError(field + ' has invalid length')
        if kind == 'string' and 'pattern' in rule and not re.search(rule['pattern'], value):
            raise ValueError(field + ' fails pattern')
    if kind in ('integer', 'number'):
        if (value < rule.get('minimum', value) or value > rule.get('maximum', value)
                or 'exclusiveMinimum' in rule and value <= rule['exclusiveMinimum']
                or 'exclusiveMaximum' in rule and value >= rule['exclusiveMaximum']
                or 'multipleOf' in rule and value % rule['multipleOf'] != 0):
            raise ValueError(field + ' is outside the allowed range')
    return value


def collect_report(meta, run_dir):
    path = Path(run_dir, 'last.md')
    meta['status'] = 'done' if process_ok(meta) else 'failed'
    try:
        if meta['contract'] == 'free':
            with path.open(encoding='utf-8', errors='replace') as f:
                meta['preview'] = f.read(600)
            return
        message = read_text(path)
        schema = json.loads(read_text(meta['schema']))
        clipped = []
        def invalid_number(s):
            raise ValueError('invalid JSON number')
        report = validate(json.loads(message, parse_constant=invalid_number), schema, schema, clipped)
        if clipped:
            validate(report, schema, schema)
        meta['truncated'] = clipped
        if meta['contract'] == 'custom':
            meta['preview'] = message[:600]
            if clipped:
                write_json(os.path.join(run_dir, 'report.json'), report)
        else:
            Path(run_dir, 'notes.md').write_text(report.pop('notes'), encoding='utf-8')
            meta['report'] = report
            if process_ok(meta):
                meta['status'] = report['status']
    except (ValueError, KeyError, TypeError, RecursionError, FileNotFoundError) as exc:
        meta.update(status='failed', invalid=short(exc, 200))


def tree_snapshot(folder):
    """{relative path: (size, mtime_ns)} for every file outside the SNAPSHOT_SKIP folders, or 'large'
    past SNAPSHOT_MAX_FILES files. Replaces `git status`, which ran outside the sandbox and obeyed a
    worker-written .git/config (core.fsmonitor could run a worker's script with the controller's
    rights; reproduced in a review). It runs no program and follows no link or junction."""
    snap = {}
    skip = set(s.lower() for s in SNAPSHOT_SKIP)
    for dirpath, dirnames, filenames in os.walk(folder):
        dirnames[:] = [d for d in dirnames if d.lower() not in skip
                       and not os.path.islink(os.path.join(dirpath, d)) and not is_junction(os.path.join(dirpath, d))]
        for n in filenames:
            if len(snap) >= SNAPSHOT_MAX_FILES:
                return 'large'
            p = os.path.join(dirpath, n)
            try:
                st = os.stat(p, follow_symlinks=False)
            except OSError:
                continue
            snap[os.path.relpath(p, folder)] = (st.st_size, st.st_mtime_ns)
    return snap


def changed_count(before, after):
    """Files added, removed or modified between two snapshots; 'large' if either gave up."""
    if before == 'large' or after == 'large':
        return 'large'
    return len([k for k in set(before) | set(after) if before.get(k) != after.get(k)])


# Read worker-controlled files only inside the fence. A match which cannot be
# read is a failed observation, never an unchanged file. Do not follow links.
HASH_SCRIPT = r'''
import fnmatch, hashlib, json, os, stat, sys
from pathlib import Path
files = {}

def visit(folder, parts):
    # Fail on an unreadable directory that could contain matches. Path.glob
    # suppresses some scan errors, which could produce a false empty snapshot.
    first, *rest = parts
    if first == '**' and rest:
        visit(folder, rest)
    for path in folder.iterdir():
        if first != '**' and not fnmatch.fnmatch(path.name, first):
            continue
        mode = path.lstat().st_mode
        if stat.S_ISLNK(mode) or os.path.isjunction(path):
            raise ValueError("cannot verify a protected link")
        if stat.S_ISDIR(mode):
            if first == '**':
                visit(path, parts)
            elif rest:
                visit(path, rest)
            continue
        if rest:
            continue
        if not stat.S_ISREG(mode):
            raise ValueError("protected path is not a regular file")
        key = path.as_posix()
        if key not in files:
            if len(files) >= 20000:
                raise ValueError("too many protected files")
            with path.open('rb') as f:
                files[key] = hashlib.file_digest(f, 'sha256').hexdigest()
for pattern in json.loads(sys.argv[1]):
    visit(Path('.'), Path(pattern).parts)
print(json.dumps(files))
'''


def job_command(meta, cmd, **streams):
    """Recheck the current path policy before each controller-requested command."""
    check_dir_allowed(meta['dir'])
    for path in meta.get('read') or []:
        check_read_allowed(path)
    argv = fenced_argv(meta['mode'], meta['dir'], cmd, extra_read=meta.get('read') or [], net=meta.get('net', False))
    return run_fenced(argv, **streams)


def protected(meta, run_dir, phase):
    if not meta.get('protect'):
        return {}
    cmd = [sys.executable, '-I', '-B', '-X', 'utf8', '-c', HASH_SCRIPT, json.dumps(meta['protect'])]
    path = Path(run_dir, 'protect-' + phase + '.txt')
    with path.open('wb') as output, Path(run_dir, 'protect-stderr.txt').open('ab') as errors:
        code, _, _, _ = job_command(meta, cmd, stdout=output, stderr=errors)
    try:
        return json.loads(read_text(path)) if code == 0 else None
    except ValueError:
        return None


def baseline(meta, run_dir):
    before = None if os.path.lexists(os.path.join(meta['dir'], '.git')) else tree_snapshot(meta['dir'])
    control = None
    if meta.get('mode') == 'work':
        control = {'had_git': os.path.lexists(os.path.join(meta['dir'], '.git')),
                   'files': controller_snapshot(meta['dir'])}
    return before, protected(meta, run_dir, 'before'), control


def git_program(folder):
    # Windows also searches the current directory for bare executable names.
    # The worker must not be able to supply the program measuring its changes.
    for directory in os.get_exec_path():
        if os.path.isabs(directory):
            name = os.path.realpath(os.path.join(directory, 'git.exe' if os.name == 'nt' else 'git'))
            if not under(name, folder) and os.path.isfile(name):
                return name
    return None


def git_evidence(meta, run_dir, prefix, args, name, limit):
    # Explicit work tree also works with the read-only Windows profile. Disallow
    # external diff drivers and text conversion when producing review material.
    cmd = (*prefix, *args)
    path = Path(run_dir, name)
    with path.open('wb') as out, Path(run_dir, 'git-stderr.txt').open('ab') as err:
        code, _, _, _ = job_command(meta, cmd, stdout=out, stderr=err)
    with path.open('rb') as f:
        data = f.read(limit + 1)
    return code, data


def closed_globs(folder):
    """Also exclude closed paths from the index side of a diff, including deletions."""
    paths, patterns = never_entries()
    globs = {p if p.startswith('**/') else '**/' + p for p in patterns}
    root = Path(norm(folder)).parts
    for path in paths + never_inside(folder, paths):
        parts = Path(norm(path)).parts
        if len(parts) > len(root) and all(fnmatch.fnmatchcase(r, p) for r, p in zip(root, parts)):
            globs.add('/'.join(parts[len(root):]))
    return sorted(globs)


# Files a test run generates are not the worker's change. Without this, one `python -m unittest`
# acceptance run left two .pyc files untracked, the line count gave up on them as binary, and a
# job well within budget was flagged for review in a live test.
GENERATED_EXCLUDES = (':(top,exclude,glob)**/__pycache__/**', ':(top,exclude,glob)**/*.pyc',
                      ':(top,exclude,glob)**/*.pyo')


def change_facts(meta, run_dir, before):
    folder = meta['dir']
    if meta.get('mode') == 'check':
        # The read-only fence blocks every write (the self-test proves it), and git cannot diff
        # from inside it ("must be run in a work tree"), so a check job reports no change.
        return {'files': 0, 'read_only': True}
    if not os.path.lexists(os.path.join(folder, '.git')):
        count = changed_count(before, tree_snapshot(folder)) if before is not None else 'large'
        meta['changed'] = count
        return {'files': count}
    # HEAD covers staged and unstaged edits. An unborn repository has no HEAD.
    program = git_program(folder)
    if program is None:
        return {'lines': None, 'untracked': None, 'error': 'git executable unavailable'}
    prefix = (program, '--no-optional-locks', '-c', 'core.fsmonitor=false', '--work-tree=.', '--git-dir=.git')
    head, _ = git_evidence(meta, run_dir, prefix, ('rev-parse', '--verify', '--quiet', 'HEAD'), 'head.txt', 128)
    base = 'HEAD'
    if head == 1:
        # Empty stdin gives the empty tree for the repository's hash algorithm.
        head, oid = git_evidence(meta, run_dir, prefix, ('hash-object', '-t', 'tree', '--stdin'), 'empty-tree.txt', 128)
        base = oid.strip().decode('ascii')
    if head != 0:
        return {'lines': None, 'untracked': None, 'error': 'git baseline unavailable (git-stderr.txt)'}
    common = ('diff', '--no-ext-diff', '--no-textconv', '--no-renames')
    specs = tuple(':(top,exclude,icase,glob)' + pat + tail for pat in closed_globs(folder) for tail in ('', '/**'))
    specs += GENERATED_EXCLUDES
    lines, binary = 0, False
    code, raw = git_evidence(meta, run_dir, prefix, (*common, '--numstat', '-z', base, '--', *specs),
                             'numstat.txt', REPORT_LIMIT)
    if code != 0 or len(raw) > REPORT_LIMIT:
        lines = None
    else:
        for row in raw.split(b'\0'):
            if row:
                added, removed, _ = row.split(b'\t', 2)
                if added == removed == b'-':
                    binary = True
                else:
                    lines += int(added) + int(removed)
    code, diff = git_evidence(meta, run_dir, prefix, (*common, base, '--', *specs), 'diff.patch', DIFF_LIMIT)
    if code != 0:
        lines = None
        diff = b'[git diff failed, see git-stderr.txt]\n'
    Path(run_dir, 'diff.patch').write_bytes(diff[:DIFF_LIMIT])
    untracked_cmd = ('ls-files', '--others', '--exclude-standard', '-z', '--', *specs)
    code, raw = git_evidence(meta, run_dir, prefix, untracked_cmd, 'untracked.txt', REPORT_LIMIT)
    count = raw.count(b'\0') if code == 0 and len(raw) <= REPORT_LIMIT else None
    facts = {'lines': lines, 'untracked': count, 'binary': binary, 'diff_truncated': len(diff) > DIFF_LIMIT}
    if count and meta.get('budget_lines') is not None and lines is not None and lines <= meta['budget_lines']:
        cmd = [sys.executable, '-I', '-B', '-c', UNTRACKED_LINES, *prefix, *untracked_cmd]
        code, out, err, _ = job_command(meta, cmd)
        Path(run_dir, 'untracked-lines.txt').write_text(out + err, encoding='utf-8')
        facts['untracked_lines'] = int(out) if code == 0 else None
    return facts


UNTRACKED_LINES = r'''
import os, subprocess, sys
from pathlib import Path
with subprocess.Popen(sys.argv[1:], stdout=subprocess.PIPE) as proc:
    names = proc.stdout.read(4 * 1024 * 1024 + 1)
    proc.stdout.close()
    if proc.wait() or len(names) > 4 * 1024 * 1024:
        raise ValueError("could not count all untracked files")
lines = 0
for name in names.split(b'\0'):
    if not name:
        continue
    p = Path(os.fsdecode(name))
    if p.is_symlink() or not p.is_file():
        raise ValueError("cannot count untracked file")
    with p.open('rb') as f:
        last = b''
        for chunk in iter(lambda: f.read(65536), b''):
            if b'\0' in chunk:
                raise ValueError("binary untracked file")
            lines += chunk.count(b'\n')
            last = chunk[-1:]
        lines += bool(last and last != b'\n')
print(lines)
'''


def acceptance(meta, run_dir, before, hashes, control=None):
    facts = {}
    reasons = []
    if meta.get('accept'):
        # Keep the native command's actual exit code.
        shell = os.path.join(os.environ['SystemRoot'], 'System32', 'WindowsPowerShell', 'v1.0', 'powershell.exe')
        cmd = [shell, '-NoLogo', '-NoProfile', '-NonInteractive', '-Command',
               meta['accept'] + '\nif (!$?) { if ($LASTEXITCODE) { exit $LASTEXITCODE }; exit 1 }; exit 0']
        with Path(run_dir, 'accept.txt').open('wb') as log:
            code, _, error, _ = job_command(meta, cmd, stdout=log, stderr=subprocess.STDOUT)
            if error:
                log.write(error.encode('utf-8'))
        facts['accept_exit'] = code
        facts['accept_output'] = 'accept.txt'
        if code != 0:
            reasons.append('accept failed')
    if meta.get('protect'):
        after = protected(meta, run_dir, 'after')
        changed = None if hashes is None or after is None else sorted(
            k for k in hashes.keys() | after.keys() if hashes.get(k) != after.get(k))
        facts['protected_changed'] = changed
        facts['protect_snapshots'] = ['protect-before.txt', 'protect-after.txt']
        if changed is None or changed:
            reasons.append('protected files unverified' if changed is None else 'protected file changed')
    facts.update(change_facts(meta, run_dir, before))
    size = facts.get('files', facts.get('lines'))
    if not isinstance(size, int) or ('untracked' in facts and facts['untracked'] is None):
        reasons.append('change size unverified')
    if meta.get('budget_lines') is not None:
        budget = meta['budget_lines']
        if isinstance(size, int):
            size += facts.get('untracked_lines') or 0
        if isinstance(size, int) and size > budget:
            facts['budget'] = 'exceeded'
            reasons.append('budget exceeded')
        elif (not isinstance(size, int) or facts.get('binary') or
              'lines' in facts and (facts['untracked'] is None or facts['untracked'] and facts.get('untracked_lines') is None)):
            facts['budget'] = 'unverified'
            reasons.append('budget unverified')
        else:
            facts['budget'] = 'within budget'
    if control is not None:
        # Last, after the acceptance command and the git evidence, which also ran with write access.
        changed = snapshot_changes(control['files'], controller_snapshot(meta['dir']))
        facts['controller_changed'] = None if changed is None else changed[:20]
        if changed is None:
            reasons.append('controller files unverified')
        elif changed:
            reasons.append('controller files changed')
        if not control['had_git'] and os.path.lexists(os.path.join(meta['dir'], '.git')):
            facts['git_created'] = True
            reasons.append('git folder created')
    if meta['status'] != 'done':
        reasons.append('status ' + meta['status'])
    if meta.get('report', {}).get('unverified'):
        reasons.append('unverified claims')
    meta.update(facts=facts, review=reasons)


def fact_lines(meta):
    facts = meta['facts']
    lines = []
    if facts.get('controller_changed') is None and 'controller_changed' in facts:
        lines.append('controller files: unverified')
    elif facts.get('controller_changed'):
        lines.append('controller files changed: ' + short(', '.join(facts['controller_changed']), 140))
    if facts.get('git_created'):
        lines.append('git folder: created by the worker')
    if 'accept_exit' in facts:
        code = facts['accept_exit']
        lines.append('accept: %s (accept.txt)' % ('timed out' if code is None else 'exit %s' % code))
    if 'protected_changed' in facts:
        paths = facts['protected_changed']
        result = 'unverified' if paths is None else short(', '.join(paths), 140) if paths else 'unchanged'
        lines.append('protected: ' + result)
    if 'lines' in facts:
        lines.append('lines changed: %s' % (facts['lines'] if facts['lines'] is not None else 'unknown'))
        lines.append('untracked files: %s' % (facts['untracked'] if facts['untracked'] is not None else 'unknown'))
        if facts.get('untracked_lines') is not None:
            lines[-1] += ' (%s lines)' % facts['untracked_lines']
    else:
        lines.append('files changed: %s' % facts['files'])
    if 'budget' in facts:
        lines.append('budget: %s %s, %s' % (meta['budget_lines'], 'files' if 'files' in facts else 'lines', facts['budget']))
    lines.append('review: ' + ('suggested (%s)' % ', '.join(meta['review']) if meta['review'] else 'not needed'))
    return lines


def finish(meta, run_dir, outcome, code, secs, model_used, notes, before=None, waits=()):
    info = read_events(run_dir)
    try:
        allowance = usage_line(plan_usage(info['thread']))
    except Exception as e:                              # optional; never lose the result over it
        allowance = 'not read (%s)' % type(e).__name__
    meta.update({'outcome': outcome, 'exit_code': code, 'seconds': secs, 'model': model_used, 'notes': notes,
                 'thread': info['thread'] or meta.get('thread'), 'usage': info['usage'], 'completed': info['completed'],
                 'commands': len(info['commands']),
                 'commands_failed': len([c for c in info['commands'] if c['exit_code'] not in (0, None)]),
                 'errors': info['errors'], 'changed': None, 'plan_usage': allowance,
                 'waits': [wait_words(w) for w in waits], 'ended': now()})
    collect_report(meta, run_dir)
    acceptance(meta, run_dir, *before)
    write_json(os.path.join(run_dir, 'meta.json'), meta)
    u = info['usage'] or {}
    new = not os.path.exists(LEDGER)
    with open(LEDGER, 'a', encoding='utf-8', newline='') as f:
        w = csv.writer(f)                               # quotes a comma in a tag
        if new:
            w.writerow(['ended', 'run', 'mode', 'model', 'effort', 'seconds', 'input_tokens', 'cached_input_tokens',
                        'output_tokens', 'reasoning_output_tokens', 'outcome'])
        w.writerow([meta['ended'], meta['name'], meta['mode'], model_used, meta['effort'], secs,
                    u.get('input_tokens', ''), u.get('cached_input_tokens', ''), u.get('output_tokens', ''),
                    u.get('reasoning_output_tokens', ''), outcome])
    return receipt(meta, run_dir)


def compose(brief_path, workdir, mode, net, closed, patterns, search=False):
    rules = read_text(RULES_FILE) if os.path.exists(RULES_FILE) else ''
    brief = read_text(brief_path)
    head = 'Working folder: %s\nMode: %s (%s)\nNetwork: %s\n' % (
        workdir, mode, 'you may edit files in the working folder' if mode == 'work' else 'read-only; change nothing',
        'on' if net else 'off')
    # A worker read "Network: off" as forbidding web search, so say they are separate.
    head += 'Web search: %s\n' % ('on (your built-in search tool; separate from the command network on the line above)'
                                  if search else 'off (separate from the command network on the line above)')
    if closed or patterns:
        head += 'Closed on purpose inside the folder: %d paths%s. Leave them closed.\n' % (
            closed, (' and files matching ' + ', '.join(patterns)) if patterns else '')
    head += 'Date: %s\n' % datetime.date.today().isoformat()
    return rules.strip() + '\n\n---\n\n' + head + '\n# Brief\n\n' + brief.strip() + '\n'


def select_contract(a, prev=None):
    prev = prev or {}
    if getattr(a, 'free', False):
        return 'free', None
    if getattr(a, 'schema', None):
        kind, path = ('default' if norm(a.schema) == norm(DEFAULT_SCHEMA) else 'custom'), a.schema
    else:
        kind = prev.get('contract', 'custom' if prev.get('schema') else 'default')
        path = prev.get('schema') or DEFAULT_SCHEMA
    if kind == 'free':
        return kind, None
    check_input_file(path, '--schema')
    return kind, os.path.abspath(path)


def save_contract(run_dir, contract):
    kind, source = contract
    path = None
    if source:
        path = os.path.join(run_dir, 'schema.json')
        if norm(source) != norm(path):
            Path(path).write_bytes(read_text(source).encode('utf-8'))
    return {'contract': kind, 'schema': path}


def acceptance_options(a, prev=None):
    prev = prev or {}
    options = {k: getattr(a, k, None) if getattr(a, k, None) is not None else prev.get(k)
               for k in ('accept', 'protect', 'budget_lines')}
    for g in options['protect'] or []:
        if not g or Path(g).anchor or ':' in g or '..' in Path(g).parts or not Path(g).parts:
            sys.exit('cx: --protect needs a glob relative to the job folder')
    return options


def cmd_run(a):
    workdir = os.path.realpath(a.dir)
    check_dir_allowed(workdir)
    extra = [os.path.realpath(p) for p in (a.read or [])]
    for p in extra:
        check_read_allowed(p)
    check_input_file(a.brief, '--brief')
    contract = select_contract(a)
    options = acceptance_options(a)
    require_fence()
    model_key, effort = DEFAULTS[a.mode]
    model = MODELS.get(a.model or model_key, a.model or model_key)
    effort = a.effort or effort
    if a.run_name:                                      # the detached child: the parent made the folder
        name = safe_name(a.run_name)
        run_dir = os.path.join(RUNS, name)
        os.makedirs(run_dir, exist_ok=True)
        if contract[0] == 'default' and os.path.isfile(os.path.join(run_dir, 'schema.json')):
            contract = 'default', os.path.join(run_dir, 'schema.json')
            check_input_file(contract[1], '--schema')
    else:
        name, run_dir = new_run_dir(safe_name(a.name or a.mode))
    set_record_dir(run_dir)
    contract_meta = save_contract(run_dir, contract)
    brief_copy = os.path.join(run_dir, 'brief.md')
    if not a.run_name:
        shutil.copyfile(a.brief, brief_copy)
    if a.detach:
        # Start the same command again without --detach, cut loose from this console, and return. The
        # child reads the brief copied into the run folder, so a later edit to the original cannot reach it.
        argv = [sys.executable, '-X', 'utf8', os.path.abspath(__file__)] + child_args(sys.argv[1:], brief_copy) + ['--run-name', name]
        flags = NO_WINDOW | getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0)
        if contract[0] == 'custom':
            argv = child_args(argv, contract_meta['schema'], '--schema')
        with open(os.path.join(run_dir, 'wrapper.log'), 'ab') as log:
            p = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=log, stderr=log, creationflags=flags, close_fds=True)
        with open(os.path.join(run_dir, 'pid'), 'w') as f:
            f.write(str(p.pid))
        print('cx started %s\n  wait with: cx.py wait %s --timeout 540' % (name, name))
        return
    paths, patterns = never_entries()
    closed = sum(len(never_inside(f, paths)) for f in [workdir] + extra)
    meta = {'name': name, 'mode': a.mode, 'dir': workdir, 'model_asked': model, 'effort': effort, 'read': extra,
            'search': bool(a.search), 'net': bool(a.net), **contract_meta, 'closed': closed, 'patterns': len(patterns),
            'round': 1, **options,
            'codex_version': codex_version(), 'flags_hash': flags_hash(), 'started': now(), 'claude': claude_side()}
    write_json(os.path.join(run_dir, 'start.json'), meta)     # what a running run looks like before meta.json
    allow_fb = a.allow_fallback or a.mode == 'work'
    before = baseline(meta, run_dir)
    waits = []
    prompt = compose(brief_copy, workdir, a.mode, a.net, closed, patterns, a.search)
    if meta['contract'] == 'free':
        prompt += '\nThe caller selected free-form output for this job.\n'
    outcome, code, secs, used, notes = attempt(a.mode, model, effort, workdir, run_dir, prompt,
                                               a.timeout, allow_fb, waits=waits,
                                               extra_read=extra, search=a.search, net=a.net, schema=meta['schema'])
    sys.exit(0 if finish(meta, run_dir, outcome, code, secs, used, notes, before, waits) else 1)


WINDOWS_DEVICES = set(['CON', 'PRN', 'AUX', 'NUL'] + ['COM%d' % k for k in range(1, 10)] + ['LPT%d' % k for k in range(1, 10)])


def child_args(args, brief_copy, option='--brief'):
    """The run's arguments for the detached child: no --detach, and --brief pointing at the copy."""
    out, skip = [], False
    for x in args:
        if skip:
            out.append(brief_copy)
            skip = False
        elif x == '--detach':
            continue
        elif x == option:
            out.append(x)
            skip = True
        elif x.startswith(option + '='):
            out.append(option + '=' + brief_copy)
        else:
            out.append(x)
    return out


def safe_name(s):
    """A run tag or run id is one plain name of letters, digits, dots, dashes and underscores, as the
    dashboard reads them; never a path or a Windows device name."""
    if not s or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,119}', s) or s.endswith('.'):
        sys.exit('cx: refused. %r is not a plain run name.' % s)
    if s.split('.')[0].strip().upper() in WINDOWS_DEVICES:
        sys.exit('cx: refused. %r is a Windows device name.' % s)
    return s


def new_run_dir(tag):
    """Create a run folder that no other run has, even when two start in the same second."""
    stem = datetime.datetime.now().strftime('%Y%m%d-%H%M%S') + '-' + tag
    if len(stem) > 117:                                 # room for a -99 suffix within 120 characters
        sys.exit('cx: refused. The run tag %r is too long; keep it under 100 characters.' % tag)
    os.makedirs(RUNS, exist_ok=True)
    for k in range(1, 100):
        name = stem if k == 1 else '%s-%d' % (stem, k)
        try:
            os.makedirs(os.path.join(RUNS, name))
            return name, os.path.join(RUNS, name)
        except FileExistsError:
            continue
    sys.exit('cx: could not create a run folder for ' + stem)


def pid_alive(pid):
    out = subprocess.run([system_program('tasklist'), '/FI', 'PID eq %s' % pid, '/NH'], capture_output=True, text=True,
                         creationflags=NO_WINDOW).stdout
    return str(pid) in out.split()                      # the PID column, not any substring


def cmd_wait(a):
    """Block until a detached run ends (exit 0 ok, 1 failed) or the timeout passes (exit 3, still running)."""
    run_dir = os.path.join(RUNS, safe_name(a.run))
    meta_path = os.path.join(run_dir, 'meta.json')
    if not os.path.isdir(run_dir):
        print('cx %s: no such run in %s.' % (a.run, RUNS))   # not "still running"
        sys.exit(1)
    set_record_dir(run_dir)
    t0 = time.time()
    while True:
        if os.path.exists(meta_path):
            sys.exit(0 if receipt(json.loads(read_text(meta_path, 32 * 1024 * 1024)), run_dir) else 1)
        pid_file = os.path.join(run_dir, 'pid')
        if os.path.exists(pid_file) and time.time() - t0 > 5 and not pid_alive(read_text(pid_file, 32).strip()):
            if os.path.exists(meta_path):
                continue
            log = os.path.join(run_dir, 'wrapper.log')
            print('cx %s: the run ended without a result. See %s' % (a.run, log))
            sys.exit(1)
        if time.time() - t0 > a.timeout:
            print('cx %s: still running after %d s of waiting. Wait again with the same command.' % (a.run, a.timeout))
            sys.exit(3)
        time.sleep(3)


@contextlib.contextmanager
def revision(prev, allow):
    """Serialise revisions of one thread. The OS releases the lock on process exit."""
    key = hashlib.sha256(prev['thread'].encode()).hexdigest()
    records = Path(RUNS, 'rounds', key)
    records.mkdir(parents=True, exist_ok=True)
    with (records / 'lock').open('a+b') as lock:
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            sys.exit('cx: cannot lock this session for revision. Check for a running revision.')
        counter = records / 'round.json'
        used = int(read_text(counter, 32)) if counter.exists() else 0
        if not used and 'round' not in prev:
            # Older run records have a session ID but no round counter.
            for record in Path(RUNS).glob('*/meta.json'):
                try:
                    old = json.loads(read_text(record, 32 * 1024 * 1024))
                except (ValueError, OSError):
                    continue
                if isinstance(old, dict) and old.get('thread') == prev['thread']:
                    used += 1
        number = max(used, prev.get('round', 1)) + 1
        if number > 3 and not allow:
            sys.exit('cx: this thread has reached three rounds. Write a fresh brief or ask the owner.')
        yield number, str(counter)


def cmd_resume(a):
    prev_dir = os.path.join(RUNS, safe_name(a.run))
    set_record_dir(prev_dir)
    prev = json.loads(read_text(os.path.join(prev_dir, 'meta.json'), 32 * 1024 * 1024))
    if not prev.get('thread'):
        sys.exit('cx: that run recorded no session to resume')
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,159}', prev['thread']):
        sys.exit('cx: invalid session ID in run record')
    check_input_file(a.brief, '--brief')
    check_dir_allowed(prev['dir'])
    for p in prev.get('read') or []:                    # the current policy, not the one at the first run
        check_read_allowed(p)
    contract = select_contract(a, prev)
    options = acceptance_options(a, prev)
    with revision(prev, getattr(a, 'allow_more_rounds', False)) as (number, counter):
        resume_turn(a, prev, contract, options, number, counter)


def resume_turn(a, prev, contract, options, number, counter):
    require_fence()
    name, run_dir = new_run_dir('resume-' + a.run[16:])
    set_record_dir(run_dir)
    shutil.copyfile(a.brief, os.path.join(run_dir, 'brief.md'))
    paths, patterns = never_entries()
    closed = sum(len(never_inside(f, paths)) for f in [prev['dir']] + list(prev.get('read') or []))
    meta = dict(prev, name=name, resumed_from=a.run, model_asked=prev['model'], started=now(), closed=closed,
                patterns=len(patterns), codex_version=codex_version(), flags_hash=flags_hash(), claude=claude_side())
    meta.update(save_contract(run_dir, contract))
    meta.update(options)
    for k in FINISH_FIELDS:                             # the earlier run's outcome must not look like this one's
        meta.pop(k, None)
    text = read_text(os.path.join(run_dir, 'brief.md'))
    before = baseline(meta, run_dir)
    meta['round'] = number
    write_json(os.path.join(run_dir, 'start.json'), meta)
    write_json(counter, number)
    waits = []
    outcome, code, secs, used, notes = attempt(prev['mode'], prev['model'], prev['effort'], prev['dir'], run_dir, text, a.timeout,
                                               False, waits=waits, extra_read=prev.get('read') or [],
                                               search=prev.get('search', False), net=prev.get('net', False),
                                               schema=meta['schema'], resume=prev['thread'])
    sys.exit(0 if finish(meta, run_dir, outcome, code, secs, used, notes, before, waits) else 1)


def cmd_fenced(a):
    """Run one command inside the sandbox a run would get, with no model call. For the controller:
    a worker's tests, or `git status`, without running worker-written files outside the sandbox."""
    workdir = os.path.realpath(a.dir)
    check_dir_allowed(workdir)
    extra = [os.path.realpath(p) for p in (a.read or [])]
    for p in extra:
        check_read_allowed(p)
    cmd = list(a.command or [])
    if cmd and cmd[0] == '--':
        cmd = cmd[1:]
    if not cmd:
        sys.exit('cx: fenced needs a command after --')
    require_fence()
    started = now()
    control = None if a.mode == 'check' else controller_snapshot(workdir)
    argv = fenced_argv(a.mode, workdir, cmd, extra_read=extra, net=a.net)
    os.makedirs(RUNS, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=RUNS, prefix='fenced-', suffix='.txt', delete=False) as log:
        code, _, err, secs = run_fenced(argv, stdout=log, stderr=subprocess.STDOUT)
        if err:
            log.write(err.encode('utf-8'))
        log.flush()
        log.seek(0)
        prefix = log.read(4 * RECEIPT_LIMIT + 1).decode('utf-8', 'replace')
    try:                                                # a record of the controller's checks, for the dashboard
        with open(fenced_log_path(), 'a', encoding='utf-8') as f:
            f.write(json.dumps({'when': started, 'dir': workdir, 'mode': a.mode, 'net': bool(a.net), 'read': extra,
                                'command': ' '.join(cmd)[:300], 'exit': code, 'seconds': secs,
                                'claude': claude_side()}) + '\n')
    except OSError:
        pass
    status = 'cx fenced: %s in %.0f s (mode %s%s)\n' % (
        'timed out after %d s' % FENCED_TIMEOUT if code is None else 'exit %s' % code,
        secs, a.mode, ', network on' if a.net else '')
    final = 1 if code is None else code
    if control is not None:
        changed = snapshot_changes(control, controller_snapshot(workdir))
        if changed is None or changed:
            status += ('controller files: unverified\n' if changed is None else
                       'controller files changed: %s\n' % short(', '.join(changed), 140))
            final = final or 1
    if len(prefix) + 1 + len(status) > RECEIPT_LIMIT:
        status += 'Full output: %s\n' % log.name
        prefix = prefix[:max(0, RECEIPT_LIMIT - len(status) - 1)]
    else:
        os.unlink(log.name)
    sys.stdout.write(prefix + ('' if not prefix or prefix.endswith('\n') else '\n') + status)
    sys.exit(final)


def cmd_show(a):
    run_dir = os.path.join(RUNS, safe_name(a.run))
    set_record_dir(run_dir)
    receipt(json.loads(read_text(os.path.join(run_dir, 'meta.json'), 32 * 1024 * 1024)), run_dir)


def cmd_review(a):
    run_dir = Path(RUNS, safe_name(a.run))
    set_record_dir(run_dir)
    meta = json.loads(read_text(run_dir / 'meta.json', 32 * 1024 * 1024))
    brief = read_text(run_dir / 'brief.md')
    previous, seen = meta.get('resumed_from'), {a.run}
    while previous and previous not in seen:
        seen.add(previous)
        parent = Path(RUNS, safe_name(previous))
        brief = read_text(parent / 'brief.md') + '\n\n## Follow-up\n\n' + brief
        previous = json.loads(read_text(parent / 'meta.json', 32 * 1024 * 1024)).get('resumed_from')
    fields = dict(meta.get('report', {}))
    if 'preview' in meta:
        fields['preview'] = meta['preview']
    fields['status'] = meta.get('status', 'unrecorded')
    if 'invalid' in meta:
        fields['validation_error'] = meta['invalid']
    patch = run_dir / 'diff.patch'
    facts = dict(meta.get('facts', {}))
    facts['never_open_in_job'] = closed_globs(meta['dir'])
    for k in ('accept', 'protect', 'budget_lines', 'review'):
        if k in meta:
            facts[k] = meta[k]
    if patch.is_file():
        with patch.open('rb') as f:
            diff = f.read(DIFF_LIMIT).decode('utf-8', 'ignore')
        if facts.get('diff_truncated'):
            diff += '\n[diff truncated]'
    else:
        diff = 'No recorded git diff.'
    packet = run_dir / 'review-packet.md'
    body = ('# Review of %s\n\nJob folder: %s\n\n## Brief\n\n%s\n\n## Report\n\n%s\n\n'
            '## Acceptance facts\n\n%s\n\n## Diff\n\n%s\n' % (
                a.run, meta['dir'], brief, json.dumps(fields, ensure_ascii=False, indent=2),
                json.dumps(facts, ensure_ascii=False, indent=2), diff))
    packet.write_bytes(body.encode('utf-8'))
    print('%s (%d bytes)' % (packet, packet.stat().st_size))


def contract_options(parser):
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--schema', metavar='FILE', help='custom report schema')
    group.add_argument('--free', action='store_true', help='free-form report')
    parser.add_argument('--accept', metavar='CMD', help='fenced PowerShell acceptance command')
    parser.add_argument('--protect', action='append', metavar='GLOB', help='hash matching files (repeatable)')
    parser.add_argument('--budget-lines', type=int, metavar='N', help='change budget (files outside git)')


LAB_MARK = '.cx-lab'


def ensure_lab():
    """Create the lab, or refuse a folder that is not one: the self-test rewrites fixed files there."""
    mark = os.path.join(LAB, LAB_MARK)
    if os.path.isdir(LAB) and not os.path.isfile(mark) and os.listdir(LAB):
        sys.exit('cx: refused. %s is not empty and is not a cx lab. Point CX_LAB at a new folder, or, if it '
                 'is a lab from an earlier install, add an empty file named %s to it.' % (LAB, LAB_MARK))
    os.makedirs(LAB, exist_ok=True)
    if not os.path.isfile(mark):
        with open(mark, 'w', encoding='utf-8') as f:
            f.write('cx lab: run records, the self-test and the ledger. Written by cx.py.\n')


def dispatch():
    global REAL_TEMP
    # allow_abbrev=False: `--det` was read as `--detach`, and the child, which drops only the
    # exact `--detach`, started itself again without end.
    ap = argparse.ArgumentParser(description='Run a Codex CLI worker held to one folder. See the README.',
                                 allow_abbrev=False)
    sub = ap.add_subparsers(dest='cmd', required=True)
    sub.add_parser('selftest', allow_abbrev=False, help='prove the sandbox blocks reads outside the workspace')
    r = sub.add_parser('run', allow_abbrev=False, help='run one worker', usage='%(prog)s --dir DIR --brief FILE [options]')
    r.add_argument('--dir', required=True, help='allowed job folder')
    r.add_argument('--brief', required=True, help='task brief')
    r.add_argument('--name', help='run tag')
    r.add_argument('--mode', choices=['work', 'check'], default='work', help='check is read-only')
    r.add_argument('--model', help='model alias or slug (default astra)')
    r.add_argument('--effort', choices=EFFORTS, metavar='LEVEL', help='default high for work, xhigh for checks')
    r.add_argument('--read', action='append', help='extra read path')
    r.add_argument('--net', action='store_true', help='enable command network')
    r.add_argument('--search', action='store_true', help='enable web search')
    contract_options(r)
    r.add_argument('--timeout', type=int, default=3600, help='worker timeout in seconds')
    r.add_argument('--allow-fallback', action='store_true', help='allow a substitute model in check mode')
    r.add_argument('--detach', action='store_true', help='collect later with wait')
    r.add_argument('--run-name', help=argparse.SUPPRESS)
    fz = sub.add_parser('fenced', allow_abbrev=False, help='run one command inside the sandbox a run would get, with no model call')
    fz.add_argument('--dir', required=True, help='working folder, as for run')
    fz.add_argument('--mode', choices=['work', 'check'], default='work')
    fz.add_argument('--read', action='append', help='one more folder the command may read')
    fz.add_argument('--net', action='store_true', help='let the command use the network')
    fz.add_argument('command', nargs=argparse.REMAINDER, help='-- then the command and its arguments')
    w = sub.add_parser('wait', allow_abbrev=False, help='wait for a detached run')
    w.add_argument('run')
    w.add_argument('--timeout', type=int, default=540)
    s = sub.add_parser('resume', allow_abbrev=False, help='send a follow-up brief to an earlier run\'s session')
    s.add_argument('run')
    s.add_argument('--brief', required=True)
    s.add_argument('--timeout', type=int, default=3600)
    s.add_argument('--allow-more-rounds', action='store_true')
    contract_options(s)
    v = sub.add_parser('show', allow_abbrev=False, help='print a run\'s receipt again')
    v.add_argument('run')
    sub.add_parser('review', allow_abbrev=False, help='write a review packet').add_argument('run')
    a = ap.parse_args()
    if REAL_TEMP is None and a.cmd in ('run', 'resume', 'fenced', 'selftest'):
        REAL_TEMP = tempfile.gettempdir()
    if getattr(a, 'budget_lines', None) is not None and a.budget_lines < 0:
        r.error('--budget-lines must be non-negative')
    if a.cmd in ('run', 'resume', 'fenced'):            # the commands that make sandboxes
        require_room()
    if a.cmd in ('run', 'resume', 'fenced', 'selftest'):
        ensure_lab()
    if a.cmd == 'selftest':
        sys.exit(0 if require_fence(force=True) else 1)   # same lock as automatic self-tests
    {'run': cmd_run, 'wait': cmd_wait, 'resume': cmd_resume, 'show': cmd_show, 'fenced': cmd_fenced, 'review': cmd_review}[a.cmd](a)


def set_record_dir(path):
    if isinstance(sys.stdout, ReceiptOutput) and os.path.isdir(path):
        sys.stdout.folder = path


class ReceiptOutput:
    """One character budget shared by stdout, stderr, argparse and refusals."""
    def __init__(self):
        self.folder = None
        self.preview = ''
        self.log = None

    def write(self, s):
        if self.log is None and len(self.preview) + len(s) > RECEIPT_LIMIT:
            folder = self.folder or RUNS
            os.makedirs(folder, exist_ok=True)
            self.log = tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=folder, prefix='output-',
                                                   suffix='.txt', delete=False)
            self.log.write(self.preview)
        if self.log is not None:
            self.log.write(s)
        self.preview += s[:RECEIPT_LIMIT - len(self.preview)]
        return len(s)

    def flush(self):
        if self.log:
            self.log.flush()

    def result(self):
        if self.log is None:
            return self.preview
        self.log.close()
        suffix = '\nFull output: %s\n' % self.log.name
        return self.preview[:max(0, RECEIPT_LIMIT - len(suffix))] + suffix


def main():
    output = ReceiptOutput()
    code = None
    try:
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            try:
                dispatch()
            except SystemExit as exc:
                code = 0 if exc.code is None else exc.code
                if not isinstance(code, int):
                    print(code)
                    code = 1
        message = output.result()
    except Exception:
        with contextlib.suppress(OSError):
            if output.log:
                output.log.close()
        folder = Path(output.folder or LAB)
        path = folder / 'last-error.txt'
        try:
            folder.mkdir(exist_ok=True, parents=True)
            path.write_text(traceback.format_exc(), encoding='utf-8')
            message = 'cx: failed. See %s\n' % path
        except OSError:
            message = 'cx: failed. Could not write %s\n' % path
        code = 1
    sys.stdout.write(message[:RECEIPT_LIMIT].encode('utf-8', 'replace').decode('utf-8'))
    if code is not None:
        raise SystemExit(code)


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8', errors='backslashreplace', newline='\n')
    main()
