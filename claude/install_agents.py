#!/usr/bin/env python
"""install_agents.py: copy the two Claude Code agents into place, with this install's paths filled in.

    python -X utf8 claude/install_agents.py --project DIR [--force]   into DIR/.claude/agents
    python -X utf8 claude/install_agents.py --user [--force]          into ~/.claude/agents, for every project

{{CX_PY}} becomes the full path of cx/cx.py in this checkout, and {{CX_LAB}} the lab (the folder
named by CX_LAB, else ~/codex-lab), both with forward slashes for Claude Code's Bash tool. An
existing agent file is left alone unless --force is given. Standard library only.
"""
import argparse
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SOURCES = HERE / 'agents'
CX_PY = HERE.parent / 'cx' / 'cx.py'
NAMES = ('codex-worker.md', 'codex-reviewer.md')


# Characters Bash reads inside double quotes: a path holding one would change the agent's command.
UNSAFE = set('$`"\\')


def check_safe(path, what):
    bad = sorted(set(path.as_posix()) & UNSAFE)
    if bad:
        raise SystemExit('install_agents: refused. The %s path %s holds %s, which Bash would read inside '
                         'quotes. Move it to a plain path.' % (what, path.as_posix(), ' '.join(bad)))


def is_link(path):
    return path.is_symlink() or bool(getattr(os.path, 'isjunction', lambda p: False)(path))


def lab():
    return Path(os.path.expanduser(os.environ.get('CX_LAB') or os.path.join('~', 'codex-lab'))).resolve()


def fill(text):
    return text.replace('{{CX_PY}}', CX_PY.as_posix()).replace('{{CX_LAB}}', lab().as_posix())


def install(target, force=False):
    """Write both agents into target and return their paths. Refuse before writing anything when
    one already exists and force is not set."""
    out = [target / n for n in NAMES]
    for p in (target.parent, target, *out):
        if os.path.lexists(p) and is_link(p):
            raise SystemExit('install_agents: refused. %s is a link; the agents would be written somewhere '
                             'else. Remove the link first.' % p)
    clash = [p for p in out if p.exists()]
    if clash and not force:
        raise SystemExit('install_agents: refused. %s already exists; pass --force to replace it.' % clash[0])
    texts = [fill((SOURCES / n).read_text(encoding='utf-8')) for n in NAMES]
    for name, text in zip(NAMES, texts):
        if '{{' in text:
            raise SystemExit('install_agents: a placeholder was left in ' + name)
    target.mkdir(parents=True, exist_ok=True)
    for path, text in zip(out, texts):
        # Write a new file and move it into place, so an existing file, and any second name it has,
        # is never truncated.
        tmp = path.with_name(path.name + '.install-tmp')
        try:
            with open(tmp, 'x', encoding='utf-8', newline='\n') as f:
                f.write(text)
        except FileExistsError:
            raise SystemExit('install_agents: refused. %s is in the way; remove it and run again.' % tmp)
        os.replace(tmp, path)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    where = ap.add_mutually_exclusive_group(required=True)
    where.add_argument('--project', type=Path, help='project folder; the agents go in PROJECT/.claude/agents')
    where.add_argument('--user', action='store_true', help='install into ~/.claude/agents, for every project')
    ap.add_argument('--force', action='store_true', help='replace existing agent files')
    a = ap.parse_args(argv)
    if a.project is not None:
        if not a.project.is_dir():
            ap.error('not a folder: %s' % a.project)
        target = a.project.resolve() / '.claude' / 'agents'
    else:
        target = Path.home() / '.claude' / 'agents'
    if not CX_PY.is_file():
        ap.error('cx.py not found at %s' % CX_PY)
    check_safe(CX_PY, 'wrapper')
    check_safe(lab(), 'lab')
    for p in install(target, a.force):
        print('install_agents: wrote %s' % p)
    print('install_agents: next, add templates/CLAUDE-section.md to the project\'s CLAUDE.md, with CX_PY as %s'
          % CX_PY)
    return 0


if __name__ == '__main__':
    sys.exit(main())
