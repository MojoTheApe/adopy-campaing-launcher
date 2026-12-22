"""ACL-3476: validate dispatch against the shared board, never local session names."""
import json
from pathlib import Path
import re
import subprocess
import sys

if __package__:
    from . import acl_owner_lines as cli
else:
    import acl_owner_lines as cli


def registered(board, name):
    entry = board['actors'].get(name)
    return (isinstance(name, str) and re.fullmatch(r'Coordinator-[A-Za-z0-9]{4,32}', name)
            and isinstance(entry, dict) and entry.get('role') == 'Coordinator'
            and isinstance(entry.get('session'), str) and bool(entry['session'].strip()))


def snapshot(options):
    # Keep the caller's config and transport. execution show never enters dispatch.
    result = subprocess.run([sys.executable, '-B', str(Path(__file__).with_name('acl_task_tracker.py')),
                             *options, 'execution', 'show'], check=True, capture_output=True,
                            text=True, timeout=90)
    return json.loads(result.stdout)['execution']


def findings(board, main, project):
    if not re.fullmatch('[0-9a-f]{40}', main):
        raise ValueError('Invalid remote main SHA')
    for number, task in board['tasks'].items():
        if task['state'] not in ('approved', 'implementing', 'queued', 'reviewing', 'changes_requested'):
            continue
        flags = []
        if not registered(board, task.get('coordinator')):
            flags.append('coordinator registration missing')
        if task['state'] == 'approved':
            approval = board['approvals'].get(number, {})
            if approval.get('lane', {}).get('coordinator') != task.get('coordinator'):
                flags.append('approval coordinator differs from task')
            if approval.get('main_sha') != main:
                flags.append('approval baseline differs; check compatibility')
        if flags:
            yield cli._task_id(int(number), project) + ' ' + ', '.join(flags)


def check(argv):
    """Return an exit code for the local audit, None to delegate unchanged."""
    if '-h' in argv or '--help' in argv:
        return None
    # Only strip options before the command. --co after start abbreviates
    # --coordinator, not the global --config option.
    pos = 0
    while pos < len(argv) and cli._is_prefix_of(argv[pos], cli.GLOBAL_OPTIONS):
        pos += 1 if '=' in argv[pos] else 2
    words = argv[pos:]
    try:
        if argv == ['coordination-check']:
            project = cli._project(cli.ROOT)
            board = snapshot([])
            main = cli.github('repos/' + project['repository'] + '/git/ref/heads/main')['object']['sha']
            rows = list(findings(board, main, project))
            print(f'main {main} | {len(rows)} coordination warnings')
            for row in rows:
                print(row)
            return int(bool(rows))
        review = words[:1] == ['execution'] and 'review-acquire' in words
        if not review and words[:1] not in (['start'], ['work']):
            return None
        options = argv[:pos]
        values = []
        for index, word in enumerate(words):
            if word.startswith('--') and cli._is_prefix_of(word, ('--coordinator',)):
                values.append(word.split('=', 1)[1] if '=' in word else
                              words[index + 1] if index + 1 < len(words) else '')
        board = snapshot(options) if len(values) == 1 else {}
        if len(values) != 1 or not registered(board, values[0]):
            raise ValueError('ACL-3476: supply one --coordinator registered with a real session '
                             'on the shared Tracker. Confirm the release coordinator before dispatch.')
        if review:
            prs = cli._pr_values(words)
            if not prs or not prs[-1].isascii() or not prs[-1].isdigit():
                raise ValueError('ACL-3476: provide a numeric --pr for source review.')
            for task in board['tasks'].values():
                if (task.get('pr') == int(prs[-1]) and task['state'] == 'queued'
                        and task.get('coordinator') != values[0]):
                    raise ValueError('ACL-3476: review coordinator differs from the queued task. '
                                     'Reconcile with the recorded coordinator before review.')
    except (OSError, subprocess.SubprocessError, KeyError, TypeError, AttributeError,
            json.JSONDecodeError, UnicodeError):
        raise ValueError('ACL-3476: cannot verify shared coordination data. Retry after checking '
                         'execution show and remote main.') from None
    return None
