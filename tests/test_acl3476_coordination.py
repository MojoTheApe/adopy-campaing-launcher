"""ACL-3476: shared ownership across checkouts, without live Tracker writes."""
from copy import deepcopy
import subprocess

import pytest

from scripts import acl_coordination as guard

NAME = 'Coordinator-Z123'
MAIN = 'a' * 40


def board():
    return {'actors': {NAME: {'role': 'Coordinator', 'session': 'opaque-run'}},
            'tasks': {'1': {'state': 'approved', 'coordinator': NAME}},
            'approvals': {'1': {'main_sha': MAIN, 'lane': {'coordinator': NAME}}}}


@pytest.mark.parametrize('command', ['start', 'work'])
@pytest.mark.parametrize('args', [['--coordinator', NAME], ['--coordinator=' + NAME], ['--co', NAME]])
def test_registered_dispatch(monkeypatch, command, args):
    options = ['--config', 'work', '--gh-command-json=["gh"]']
    calls = []
    monkeypatch.setattr(guard, 'snapshot', lambda opts: calls.append(opts) or board())
    assert guard.check(options + [command, '1', *args]) is None
    assert calls == [options]


@pytest.mark.parametrize('entry', [None, {}, {'role': 'Worker', 'session': 'opaque'},
                                   {'role': 'Coordinator', 'session': ' '}])
def test_refuses_unregistered_or_wrong_role(monkeypatch, entry):
    monkeypatch.setattr(guard, 'snapshot', lambda opts: {'actors': {NAME: entry}})
    with pytest.raises(ValueError, match='registered'):
        guard.check(['start', '1', '--coordinator', NAME])


@pytest.mark.parametrize('args', [[], ['--coordinator'], ['--coordinator', NAME, '--co=Coordinator-XXXX']])
def test_missing_or_ambiguous(monkeypatch, args):
    monkeypatch.setattr(guard, 'snapshot', lambda opts: board())
    with pytest.raises(ValueError):
        guard.check(['work', '1', *args])


@pytest.mark.parametrize('args', ['batch recover-return', 'execution show', 'execution takeover',
                                  'activity report', 'start --help', 'batch return', 'execution handoff'])
def test_no_extra_call_during_recovery(monkeypatch, args):
    monkeypatch.setattr(guard, 'snapshot', lambda opts: pytest.fail('unexpected read'))
    assert guard.check(args.split()) is None


def test_read_failure_is_closed_and_private(monkeypatch):
    def unavailable(*args, **kwargs):
        raise subprocess.CalledProcessError(1, 'private')
    monkeypatch.setattr(guard.subprocess, 'run', unavailable)
    with pytest.raises(ValueError, match='cannot verify') as exc:
        guard.check(['start', '1', '--coordinator', NAME])
    assert 'private' not in str(exc.value)


def test_audit_drift_and_missing_actor_are_independent(monkeypatch, capsys):
    state = board()
    state['tasks']['2'] = {'state': 'changes_requested', 'coordinator': 'Coordinator-GONE'}
    state['tasks']['3'] = {'state': 'merged'}
    before = deepcopy(state)
    monkeypatch.setattr(guard, 'snapshot', lambda opts: state)
    monkeypatch.setattr(guard.cli, '_project', lambda root: {'repository': 'test/repo'})
    monkeypatch.setattr(guard.cli, 'github', lambda path: {'object': {'sha': 'b' * 40}})
    assert guard.check(['coordination-check']) == 1
    out = capsys.readouterr().out
    assert '#1 approval baseline differs' in out and '#2 coordinator registration missing' in out
    assert '#3' not in out and 'opaque-run' not in out
    assert before == state
    assert not list(guard.findings(board(), MAIN, {}))


def test_queued_review_cannot_change_coordinator(monkeypatch):
    state = board()
    task = state['tasks']['1']
    task.update(pr=12, state='queued')
    monkeypatch.setattr(guard, 'snapshot', lambda opts: state)
    args = ['execution', '--pr=12', 'review-acquire', '--coordinator', NAME]
    assert guard.check(args) is None
    task['coordinator'] = 'Coordinator-OTHER'
    with pytest.raises(ValueError, match='differs'):
        guard.check(args)


def test_mismatch_on_approved_task():
    state = board()
    state['approvals']['1']['lane']['coordinator'] = 'Coordinator-OTHER'
    assert list(guard.findings(state, MAIN, {})) == ['#1 approval coordinator differs from task']
