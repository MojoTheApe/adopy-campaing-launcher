#!/usr/bin/env python3
"""ACL-3286: refuse review while an Issue still has an owner-only acceptance line.

A post-main acceptance needs every unchecked criterion to pass. A line only the owner
can satisfy (a DEV run, a deploy, Publish ...) cannot pass from the PR, so once the
scope freezes at record-review it blocks the whole batch. This ACL-local preflight runs
in scripts/acl_task_tracker.py before the pinned shared client:

- source and integration ``record-review`` and ``batch review-acquire`` refuse;
- ``check-pr`` and the prepare/plan points (work, start, set, task-context assess,
  execution handoff) only warn.

It reads only the PR and the linked Issues, which the engine reads anyway; no
GitHub role is involved.
"""
from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess

ROOT = Path(__file__).resolve().parents[1]
MARKER = '(agent-provable)'
SPLIT = 'Split it into a follow-up Issue first (verbatim), then re-run.'

# One documented list: (family, pattern, reason). Matched case-insensitively against
# unchecked acceptance lines. A line carrying MARKER is skipped.
OWNER_ONLY = (
    ('dev-prod-run',
     r'\b(?:dev|prod|production)\s+(?:run|smoke|прогон|запуск|проверк)'
     r'|\b(?:on|in|at|against|на|в)\s+(?:the\s+)?(?:dev|prod|production)\b'
     r'(?!\s+(?:mode|build|bundle|dependenc\w*|server|flag|config\w*))'
     r'|\[ \]\s+(?:dev|prod|production)\b'
     r'|(?:прогон|запуск)\w*\s.*\b(?:dev|prod)\b',
     'a manual DEV/PROD run needs the owner\'s environment and accounts'),
    ('deploy',
     r'\b(?:re)?deploy(?:ed|s|ing)?\s+(?:to|on)\b'
     r'|\b(?:is|are|was|were|be|been|gets?|got)\s+(?:re)?deployed\b'
     r'|\b(?:hub|worker|cloudflare|prod\w*|landing|n8n)\b.*\b(?:re)?deploy(?:ed|s|ing)?\b'
     r'|\b(?:re)?deploy(?:ed|s|ing)?\b.*\b(?:hub|worker|cloudflare|prod\w*|landing|n8n)\b'
     r'|\brolled?\s+out\b|\breleased?\s+to\s+(?:prod|production)\b'
     r'|задепло\w*|\bдепло\w*|\bwrangler\s+deploy',
     'deploying the hub, worker or Cloudflare is the owner\'s production step'),
    ('publish',
     r'\b(?:live|pilot|production|prod)\b.*\bpublish\w*'
     r'|\bpublish\w*.*\b(?:live|pilot|production|prod)\b'
     r'|\bpublish\w*.*\b(?:on|to|in)\s+(?:doc|test)\d+'
     r'|\b(?:real|production)\s+(?:\w+\s+)?(?:ad\s+)?(?:account|ads|campaign)s?\b'
     r'|опубликов\w*.*(?:реальн|живо|боев)|(?:реальн|живо|боев)\w*.*(?:опубликов|аккаунт)',
     'a live Publish creates real ads in a real account (Publish as an app feature under test is fine)'),
    ('d1-migration',
     r'\bd1\b.*(?:migrat|миграц)|(?:migrat|миграц)\w*.*\bd1\b|\bappl\w*\b.*\bmigration',
     'applying a D1 migration changes the shared production database'),
    ('settings',
     r'\b(?:cloudflare|github|zero\s+trust)\b.*\b(?:settings?|polic(?:y|ies)|rules?|настро\w*)\b'
     r'.*\b(?:updat|chang|set|add|enabl|disabl|configur|requir|turn)\w*'
     r'|\b(?:updat|chang|enabl|disabl|configur|turn)\w*\b.*\b(?:cloudflare|github)\s+(?:settings?|access|polic\w*)'
     r'|\bcloudflare\s+access\b|\baccess\s+polic(?:y|ies)\b|\bbranch\s+protection\b'
     r'|\b(?:github|worker|cloudflare|repository|actions)\s+secrets?\b'
     r'|\bsecrets?\b.*\b(?:set|added|rotated|stored)\b.*\b(?:github|worker|cloudflare)\b',
     'Cloudflare, Access and GitHub settings and secrets need an admin console'),
    ('owner-actor',
     r'\b(?:by|from)\s+the\s+owner\b'
     r'|(?:^|[\]\.;:,]\s*|\bthe\s+)owner\s+(?:\w+\s+)?'
     r'(?:sign|confirm|approv|check|verif|decid|run|test|ok|do|does|press|review|accept|fill)\w*'
     r"|\bowner['’]s\s+(?:ok|okay|approval|confirmation|sign-?off|machine|real|go)\b"
     r'|владел\w*',
     'the line names the owner as the one who does it (a claim/repo "owner" in code is fine)'),
)
_COMPILED = tuple((family, re.compile(pattern, re.I), reason) for family, pattern, reason in OWNER_ONLY)

WARN_SINGLE = {'work', 'start', 'set'}


def criteria(body):
    """Unchecked lines outside code fences, numbered from 1 like the engine's post-main
    acceptance (tracker/acceptance.py criteria)."""
    result, fence = [], None
    for index, line in enumerate((body or '').splitlines(), 1):
        stripped = line.lstrip()
        if stripped.startswith(('```', '~~~')):
            marker = stripped[:3]
            fence = None if fence == marker else marker if fence is None else fence
        elif fence is None and re.match(r'^\s*[-*+]\s+\[ \]\s+', line):
            result.append((index, line))
    return result


def owner_only_lines(body):
    found = []
    for index, line in criteria(body):
        if MARKER in line.lower():
            continue
        for family, pattern, reason in _COMPILED:
            if pattern.search(line):
                found.append({'line': index, 'text': line.strip(), 'family': family, 'reason': reason})
                break
    return found


def github(path):
    result = subprocess.run(['gh', 'api', path], text=True, capture_output=True, check=True)
    return json.loads(result.stdout)


def _project(root):
    return json.loads((Path(root) / 'tracker/config.json').read_text(encoding='utf-8'))['project']


def _number(value, project):
    raw = str(value).strip().strip('`')
    if re.fullmatch(r'#?[1-9]\d*', raw):
        return int(raw.lstrip('#'))
    prefix = project.get('id_prefix', '')
    if prefix and re.fullmatch(re.escape(prefix) + r'-[1-9]\d*', raw, re.I):
        legacy = {v.upper(): int(k) for k, v in project.get('legacy_task_ids', {}).items()}
        return legacy.get(raw.upper(), int(raw.split('-')[1]) - project.get('id_offset', 0))
    # ACL-3192: a transfer keeps Issue numbers, so a link under a previous name is the same Issue.
    names = '|'.join(re.escape(name) for name in (project['repository'], *project.get('previous_repositories', [])))
    url = r'https://github\.com/(?:' + names + r')/issues/([1-9]\d*)'
    match = re.fullmatch(url, raw)
    if match:
        return int(match.group(1))
    raise ValueError(f'Unknown task identifier {raw!r}')


def _task_id(number, project):
    legacy = project.get('legacy_task_ids', {})
    if str(number) in legacy:
        return legacy[str(number)]
    prefix = project.get('id_prefix')
    return f'{prefix}-{number + project.get("id_offset", 0)}' if prefix else f'#{number}'


def _linked(pr_body, project):
    lines = re.findall(r'^Tracker issues:\s*([^\n]+)', pr_body or '', re.M | re.I)
    if len(lines) != 1:
        return []  # the engine itself refuses a PR without one explicit line
    return [_number(token, project) for token in re.split(r'[\s,]+', lines[0].strip()) if token]


# Top-level engine options (tracker/cli.py) that may stand before the command.
GLOBAL_OPTIONS = ('--config', '--gh-command-json')


def _is_prefix_of(token, names, minimum=3):
    flag = token.split('=', 1)[0]
    return len(flag) >= minimum and any(name.startswith(flag) for name in names)


def _pr_values(arguments):
    """Every value argparse could read as --pr (exact, prefix or = form); the last wins."""
    values = []
    for index, token in enumerate(arguments):
        if not token.startswith('--') or not _is_prefix_of(token, ('--pr',)):
            continue
        if '=' in token:
            values.append(token.split('=', 1)[1])
        elif index + 1 < len(arguments):
            values.append(arguments[index + 1])
    return values


def _words(arguments):
    """Positional words with top-level options and their values removed."""
    words, skip = [], False
    for token in arguments:
        if skip:
            skip = False
        elif token.startswith('--') and _is_prefix_of(token, GLOBAL_OPTIONS):
            skip = '=' not in token
        else:
            words.append(token)
    return words


def _positional(words, skip):
    rest = words[skip:]
    return rest[0] if rest and not rest[0].startswith('-') else None


def _plan(arguments):
    """Return (mode, pr, issue). Review is detected anywhere in the arguments, so option
    order cannot hide it; the engine's argparse accepts options before the action."""
    if 'record-review' in arguments or 'batch' in arguments and 'review-acquire' in arguments:
        values = _pr_values(arguments)
        return 'refuse', values[-1] if values else None, None
    if '--help' in arguments or '-h' in arguments:
        return None, None, None
    words = _words(arguments)
    command = words[0] if words else ''
    action = words[1] if len(words) > 1 else ''
    if command == 'check-pr':
        return 'warn', _positional(words, 1), None
    if command in WARN_SINGLE:
        if command == 'set' and not any(t == '--status' or t.startswith('--status=') for t in words):
            return None, None, None
        return 'warn', None, _positional(words, 1)
    if command == 'task-context' and action == 'assess' or command == 'execution' and action == 'handoff':
        return 'warn', None, _positional(words, 2)
    return None, None, None


def _report(found, project):
    rows = [f'  {_task_id(number, project)} line {item["line"]}: {item["text"]}  '
            f'[{item["family"]}: {item["reason"]}]' for number, item in found]
    return '\n'.join(rows) + (
        f'\n{SPLIT}\nA line that only mentions this in passing may carry the marker {MARKER}.')


def preflight(arguments, request=None, root=ROOT):
    """Raise ValueError to refuse; return warning lines for the command to print."""
    mode, pr, issue = _plan(list(arguments))
    if mode is None:
        return []
    if mode == 'refuse' and pr is None:
        if '--help' in arguments or '-h' in arguments:
            return []
        raise ValueError('Review refused (ACL-3286): pass the PR as --pr N so the owner-only '
                         'acceptance line check can read its Issues')
    if pr is None and issue is None:
        return []
    request = request or github
    try:
        project = _project(root)
        repo = 'repos/' + project['repository']
        numbers = (_linked(request(f'{repo}/pulls/{int(pr)}').get('body'), project)
                   if pr is not None else [_number(issue, project)])
        if not numbers:
            raise ValueError('the PR has no single Tracker issues: line')
        found = [(n, item) for n in numbers
                 for item in owner_only_lines(request(f'{repo}/issues/{n}').get('body'))]
    except (OSError, ValueError, KeyError, TypeError, AttributeError,
            subprocess.SubprocessError, json.JSONDecodeError) as error:
        if mode == 'refuse':
            raise ValueError('ACL-3286 owner-only line check could not read the PR or its Issues; '
                             f'review stays refused until it can: {error}') from error
        return [f'Warning (ACL-3286): could not check owner-only acceptance lines: {error}']
    if not found:
        return []
    if mode == 'refuse':
        raise ValueError('Review refused (ACL-3286): owner-only acceptance line(s) still in the Issue:\n'
                         + _report(found, project))
    return ['Warning (ACL-3286): owner-only acceptance line(s) will block review:\n' + _report(found, project)]
