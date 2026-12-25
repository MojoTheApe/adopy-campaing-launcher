"""Adoption must not mutate live tasks or authorize a partial/failed CI result."""
import base64
import copy
import json
import shutil
from pathlib import Path
import subprocess
import sys

import pytest
import yaml

from scripts import acl_adoption

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from scripts import acl_pr_check


@pytest.fixture
def prepared(tmp_path):
    (tmp_path / '.workflow/legacy').mkdir(parents=True)
    (tmp_path / 'tracker').mkdir()
    for name in ['.workflow/adoption.json', '.workflow/legacy/tracker-config.json', 'tracker/config.json']:
        (tmp_path / name).write_text((ROOT / name).read_text())
    # The prepared bootstrap ran before the ACL-3192 rename: its candidate and the
    # audited legacy config (kept as retained evidence) name the same repository.
    legacy = json.loads((ROOT / '.workflow/legacy/tracker-config.json').read_text())
    path = tmp_path / 'tracker/config.json'
    config = json.loads(path.read_text())
    config['project']['repository'] = legacy['project']['repository']
    config['project'].pop('previous_repositories', None)
    path.write_text(json.dumps(config))
    path = tmp_path / '.workflow/adoption.json'
    state = json.loads(path.read_text())
    state.update(state='prepared', evidence={})
    path.write_text(json.dumps(state))
    return tmp_path


@pytest.mark.parametrize('args', [['work', 'ACL-1248'], ['set', 'ACL-1248', '--status', 'merged'],
                                ['record-review'], ['stage'], ['merged', 'ACL-1248'], ['init']])
def test_prepared_contract_cannot_mutate_live_tracker(prepared, args):
    with pytest.raises(ValueError, match='not active'):
        acl_adoption.guard_tracker(args, prepared)


def test_active_flag_without_cutover_evidence_is_not_enough(prepared):
    path = prepared / '.workflow/adoption.json'
    state = json.loads(path.read_text()); state['state'] = 'active'
    path.write_text(json.dumps(state))
    with pytest.raises(ValueError, match='evidence'):
        acl_adoption.guard_tracker(['work', 'ACL-1248'], prepared)


def test_guarded_acl_adapter_stops_before_loading_shared_engine(prepared):
    for name in ('scripts/acl_task_tracker.py', 'scripts/task_tracker.py', 'scripts/acl_adoption.py',
                 '.workflow/tools/task_tracker.py'):
        target = prepared / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / name, target)
    result = subprocess.run([sys.executable, str(prepared / 'scripts/acl_task_tracker.py'),
                             'set', 'ACL-1248', '--status', 'merged'],
                            cwd=ROOT, capture_output=True, text=True)
    assert result.returncode != 0
    assert 'not active' in result.stderr


@pytest.mark.parametrize('marker', [None, '{', '{"schema_version":1,"state":"unknown"}',
                                   '{"schema_version":1,"state":"active","evidence":{}}'])
def test_guarded_adapter_rejects_missing_or_corrupt_marker_before_delegation(prepared, monkeypatch, marker):
    from scripts import acl_task_tracker
    path = prepared / '.workflow/adoption.json'
    if marker is None:
        path.unlink()
    else:
        path.write_text(marker)
    actual_guard = acl_adoption.guard_tracker
    monkeypatch.setattr(acl_adoption, 'guard_tracker', lambda args: actual_guard(args, prepared))
    monkeypatch.setitem(sys.modules, 'acl_adoption', acl_adoption)
    monkeypatch.setattr(sys, 'argv', ['acl_task_tracker.py', 'work', 'ACL-1248'])
    monkeypatch.setattr(acl_task_tracker.runpy, 'run_path',
                        lambda *a, **k: pytest.fail('invalid marker reached shared engine/transport'))
    before = sorted(p.relative_to(prepared).as_posix() for p in prepared.rglob('*'))
    assert acl_task_tracker.main() == 1
    assert sorted(p.relative_to(prepared).as_posix() for p in prepared.rglob('*')) == before


def test_active_guarded_adapter_delegates_same_arguments_to_canonical_client(prepared, monkeypatch):
    from scripts import acl_task_tracker
    path = prepared / '.workflow/adoption.json'
    state = json.loads(path.read_text())
    state.update(state='active', evidence={k: 'retained actual cutover proof' for k in acl_adoption.ACTIVATION_EVIDENCE})
    path.write_text(json.dumps(state))
    actual_guard = acl_adoption.guard_tracker
    monkeypatch.setattr(acl_adoption, 'guard_tracker', lambda args: actual_guard(args, prepared))
    monkeypatch.setitem(sys.modules, 'acl_adoption', acl_adoption)
    argv = ['acl_task_tracker.py', 'guide']
    monkeypatch.setattr(sys, 'argv', argv)
    calls = []
    monkeypatch.setattr(acl_task_tracker.runpy, 'run_path', lambda path, **kwargs: calls.append((path, kwargs, sys.argv[:])))
    assert acl_task_tracker.main() == 0
    assert calls == [(str(ROOT / 'scripts/task_tracker.py'), {'run_name': '__main__'}, argv)]


@pytest.mark.parametrize('arguments', [
    ['-m', 'tracker', 'set', '248', '--status', 'review'],
    ['scripts/acl_mark_merged.py', '248', '--pr', '999', '--apply', '--reviewed-complete'],
    ['scripts/acl_tracker.py', '--output', 'output/legacy-test']])
def test_retained_legacy_commands_cannot_bypass_new_policy(arguments):
    result = subprocess.run([sys.executable, *arguments], cwd=ROOT, capture_output=True, text=True)
    assert result.returncode != 0
    assert 'historical only' in result.stderr or 'retired' in result.stderr


@pytest.fixture
def bootstrap(prepared):
    legacy = json.loads((prepared / '.workflow/legacy/tracker-config.json').read_text())
    pr = {'number': 999, 'state': 'open', 'draft': True, 'title': '[ACL-1248] Adopt workflow',
          'body': 'Tracker issues: ACL-1248',
          'base': {'ref': 'master', 'sha': 'a' * 40, 'repo': {'full_name': legacy['project']['repository']}},
          'head': {'ref': 'codex/acl-1248-master-adoption', 'repo': {'full_name': legacy['project']['repository']}}}
    calls = []

    def request(path):
        calls.append(path)
        if '/pulls/' in path: return pr
        if '/contents/' in path:
            assert path.endswith('?ref=' + 'a' * 40)
            return {'content': base64.b64encode(json.dumps(legacy).encode()).decode()}
        if path.endswith('/issues/248'):
            return {'number': 248, 'state': 'open', 'labels': [{'name': x} for x in
                    ['status:in_progress', 'module:platform', 'priority:medium', 'type:improvement']]}
        raise AssertionError(path)

    return pr, legacy, request, calls


def test_bootstrap_checks_real_base_policy_without_claiming_admission(prepared, bootstrap):
    _, _, request, _ = bootstrap
    result = acl_pr_check.check(request, 999, prepared)
    assert result['issues'] == [248]
    assert 'linkage only' in result['policy']
    assert 'admission' not in result


@pytest.mark.parametrize('change', ['different-task', 'foreign-head', 'stage-base', 'changed-config'])
def test_bootstrap_exception_cannot_authorize_other_work(prepared, bootstrap, change):
    pr, legacy, request, _ = bootstrap
    if change == 'different-task': pr['body'] = 'Tracker issues: ACL-1240'
    if change == 'foreign-head': pr['head']['repo']['full_name'] = 'other/repo'
    if change == 'stage-base': pr['base']['ref'] = 'stage'
    if change == 'changed-config': legacy['project']['base_branch'] = 'unexpected'
    with pytest.raises(ValueError): acl_pr_check.check(request, 999, prepared)


def test_newest_failed_ci_is_not_hidden_by_older_success(prepared):
    def request(path):
        if '/pulls/' in path: return {'state': 'closed'}
        if '/branches/' in path: return {'commit': {'sha': 'b' * 40}}
        assert '/actions/runs?' in path
        rows = []
        for name in ['ci', 'windows-installer']:
            base = {'id': 1, 'path': f'.github/workflows/{name}.yml', 'head_branch': 'master',
                    'event': 'push', 'head_sha': 'b' * 40, 'status': 'completed', 'conclusion': 'success'}
            rows.append(base)
            if name == 'ci': rows.append(dict(base, id=2, conclusion='failure'))
        return {'workflow_runs': rows}
    problems = acl_adoption.remote_blockers(request, prepared)
    assert len(problems) == 1
    assert 'ci.yml' in problems[0]


def test_existing_ids_and_modules_are_preserved():
    old = json.loads((ROOT / '.workflow/legacy/tracker-config.json').read_text())
    new = json.loads((ROOT / 'tracker/config.json').read_text())
    # ACL-3203 adds the numeric repository id for the rename-aware engine; ACL-3192
    # changes the name and keeps the old one. Nothing else in the identity moves.
    assert new['project'] == dict(old['project'], base_branch='main', repository_id=new['project']['repository_id'],
                                  repository=acl_adoption.REPOSITORY,
                                  previous_repositories=[old['project']['repository']])
    assert new['modules'] == old['modules']
    assert new['workflow'] == old['workflow'][:-1] + ['approved', 'merged']
    assert new['execution_policy'] == {'schema_version':3, 'implementation_limit':5, 'review_limit':5, 'batch_limit':5}


def test_five_review_policy_keeps_descriptor_engine_and_delivery_contract_consistent():
    from scripts import tracker_delivery_policy as rules
    config = json.loads((ROOT / 'tracker/config.json').read_text())
    descriptor = json.loads((ROOT / 'delivery.json').read_text())
    lock = json.loads((ROOT / 'tracker/engine.json').read_text())
    assert descriptor['workflow']['execution'] == rules.execution_policy(config)
    assert lock['revision'] == descriptor['tracker']['revision']
    assert 'ci_evidence_policy' not in config  # Exported support cannot opt ACL into the native V1 protocol.
    action = yaml.safe_load((ROOT / '.github/workflows/delivery-check.yml').read_text())
    steps = action['jobs']['descriptor']['steps']
    provider = descriptor.get('workflow_provider')
    if provider is not None:
        assert set(provider) == {'schema_version', 'repository', 'revision'}
        assert type(provider['schema_version']) is int and provider['schema_version'] == 1
        assert provider['repository'] == 'https://github.com/MojoTheApe/task-tracker'
        assert provider['revision'] == descriptor['tracker']['revision'] == lock['revision']
        selected_action = 'MojoTheApe/task-tracker@' + provider['revision']
    else:
        selected_action = 'MojoTheApe/master-repo@' + descriptor['standard']['revision']
    remote_providers = [step['uses'] for step in steps
                        if step.get('uses', '').startswith(('MojoTheApe/master-repo@', 'MojoTheApe/task-tracker@'))]
    if descriptor.get('workflow_provider_transport') is None:
        assert remote_providers == [selected_action]
    else:
        assert provider is not None
        assert descriptor['workflow_provider_transport'] == 'private-checkout'
        assert remote_providers == []
        assert len(steps) == 3
        checkout = 'actions/checkout@11d5960a326750d5838078e36cf38b85af677262'
        assert steps[0]['uses'] == steps[1]['uses'] == checkout
        assert steps[0]['with'] == {
            'repository': 'MojoTheApe/task-tracker',
            'ref': provider['revision'],
            'path': 'trusted/provider',
            'ssh-key': '${{ secrets.TRACKER_PROVIDER_READ_KEY }}',
            'ssh-strict': True,
            'persist-credentials': False,
        }
        assert steps[1]['with'] == {
            'path': 'trusted/consumer', 'persist-credentials': False,
        }
        assert steps[2]['shell'] == 'bash'
        assert steps[2]['run'] == (
            'python3 -I trusted/provider/scripts/workflow_provider.py '
            'validate --root trusted/consumer --allow-draft'
        )
    assert not descriptor['workflow']['staging'] and not rules.policy(config)['staging']['enabled']
    assert descriptor['workflow']['stage_branch'] == rules.policy(config)['staging']['branch'] == 'stage'
    assert 'stage' not in config['workflow']


def test_policy_candidate_cannot_select_its_own_new_admission_route(monkeypatch):
    candidate = json.loads((ROOT / 'tracker/config.json').read_text())
    base = copy.deepcopy(candidate)
    base['delivery_policy']['staging']['enabled'] = True
    base['workflow'].insert(-1, 'stage')
    repo = candidate['project']['repository']
    pr = {'base': {'sha': 'a' * 40, 'ref': 'stage'}}
    def request(path):
        if '/pulls/' in path: return pr
        assert path == f'repos/{repo}/contents/tracker/config.json?ref=' + 'a' * 40
        return {'content': base64.b64encode(json.dumps(base).encode()).decode(), 'encoding': 'base64'}
    monkeypatch.setattr(acl_pr_check.shared, 'check_with_handoff_wait', lambda request, config, number: config)
    selected = acl_pr_check.check(request, 930)
    assert selected == base and selected != candidate


RENAMED = 'NewOwnerExample/adopy-campaing-launcher'
FORMER = 'OldOwnerExample/adopy-campaing-launcher'


def _checked_against_base(tmp_path, monkeypatch, **base_project):
    """acl_pr_check in a checkout that was renamed FORMER -> RENAMED, for one PR base."""
    config = json.loads((ROOT / 'tracker/config.json').read_text())
    config['project'].update(repository=RENAMED, previous_repositories=[FORMER], repository_id=1346243985)
    for name, text in (('tracker/config.json', json.dumps(config)),
                       ('.workflow/adoption.json', (ROOT / '.workflow/adoption.json').read_text())):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    base = copy.deepcopy(config)
    base['project'].pop('previous_repositories')
    base['project'].update(base_project)
    base['project'] = {k: v for k, v in base['project'].items() if v is not None}

    def request(path):
        assert path.startswith(f'repos/{RENAMED}/')
        if '/pulls/' in path:
            return {'base': {'sha': 'a' * 40, 'ref': 'main'}}
        return {'content': base64.b64encode(json.dumps(base).encode()).decode(), 'encoding': 'base64'}
    monkeypatch.setattr(acl_pr_check.shared, 'check_with_handoff_wait', lambda request, config, number: config)
    return acl_pr_check.check(request, 930, tmp_path), base


@pytest.mark.parametrize('project', [
    {'repository': RENAMED}, {'repository': FORMER}, {'repository': FORMER, 'repository_id': None}])
def test_a_pr_base_naming_the_current_or_a_previous_repository_is_ours(tmp_path, monkeypatch, project):
    # ACL-3192: the flip PR itself is based on a main that still has the previous name.
    selected, base = _checked_against_base(tmp_path, monkeypatch, **project)
    assert selected == base  # the base config still selects the route, unchanged


@pytest.mark.parametrize('project', [
    {'repository': 'ThirdOwnerExample/adopy-campaing-launcher'}, {'repository': 'x' + FORMER},
    {'repository': FORMER + '-fork'}, {'repository': 'OldOwnerExample/another'}, {'repository': None},
    {'repository': FORMER, 'repository_id': 999}, {'repository': RENAMED, 'repository_id': 999}])
def test_a_pr_base_of_another_project_is_refused(tmp_path, monkeypatch, project):
    with pytest.raises(ValueError, match='official ACL project'):
        _checked_against_base(tmp_path, monkeypatch, **project)


def test_prepared_bootstrap_retains_strict_feedback_without_handoff_wait(prepared, monkeypatch):
    state = acl_adoption.read_state(prepared)
    config = json.loads((prepared / 'tracker/config.json').read_text())
    legacy = json.loads((prepared / '.workflow/legacy/tracker-config.json').read_text())
    repo = config['project']['repository']
    task = state['issue'] + config['project']['id_offset']
    pr = {'base': {'ref': state['source_branch'], 'sha': 'a' * 40},
          'head': {'ref': f'codex/acl-{task}-master-adoption', 'repo': {'full_name': repo}},
          'body': f'Tracker issues: ACL-{task}'}
    def request(path):
        if '/pulls/' in path: return pr
        assert path.endswith('/contents/tracker/config.json?ref=' + 'a' * 40)
        return {'content': base64.b64encode(json.dumps(legacy).encode()).decode()}
    seen = []
    def strict(request, selected, number):
        seen.append(selected)
        return {'issues': [state['issue']]}
    monkeypatch.setattr(acl_pr_check.shared, 'check', strict)
    monkeypatch.setattr(acl_pr_check.shared, 'check_with_handoff_wait',
                        lambda *args: pytest.fail('Prepared bootstrap must stay strict'))
    result = acl_pr_check.check(request, 930, root=prepared)
    assert seen == [legacy] and 'legacy linkage only' in result['policy']


@pytest.mark.parametrize('workflow,success_fields', [
    ('ci.yml', ['LINUX_TESTS', 'WINDOWS_TESTS']), ('windows-installer.yml', ['INPUTS', 'INSTALLER'])])
@pytest.mark.skipif(sys.platform == 'win32', reason='Ubuntu job shell contract is tested in the Ubuntu tooling job')  # linux-ok: Linux-only
def test_ci_admission_runs_fail_closed(workflow, success_fields):
    import os
    data = yaml.safe_load((ROOT / '.github/workflows' / workflow).read_text())
    script = data['jobs']['admission']['steps'][0]['run']
    # ACL-1649: ci.yml decides Linux and Windows separately (LINUX output next to WINDOWS).
    flags = {'LINUX': 'true', 'PROCESS_INSTRUCTIONS': 'success'} if workflow == 'ci.yml' else {}
    off = {'LINUX': 'false', 'PROCESS_INSTRUCTIONS': 'success'} if workflow == 'ci.yml' else {}
    success = {'SCOPE': 'success', 'WINDOWS': 'true', **flags, **{k: 'success' for k in success_fields}}
    metadata = {'SCOPE': 'success', 'WINDOWS': 'false', **off, **{k: 'skipped' for k in success_fields}}
    cases = [(success, True), (metadata, True), (dict(success, SCOPE='failure'), False),
             (dict(success, WINDOWS=''), False)]
    if workflow == 'ci.yml':
        only_linux = dict(success, WINDOWS='false', WINDOWS_TESTS='skipped')   # PR into main: 3.11 only
        cases += [(only_linux, True), (dict(success, LINUX=''), False), (dict(success, LINUX='garbage'), False),
                  (dict(metadata, LINUX_TESTS='success'), False), (dict(metadata, LINUX_TESTS='failure'), False),
                  (dict(only_linux, WINDOWS_TESTS='failure'), False), (dict(only_linux, LINUX_TESTS='failure'), False)]
        cases += [(dict(success, LINUX='false'), False)]        # Linux declared off but its job ran green: mismatch
    for field in success_fields:
        for failed in ['failure', 'cancelled', 'skipped']:
            cases.append((dict(success, **{field: failed}), False))
    for env, allowed in cases:
        result = subprocess.run(['bash', '-e', '-c', script], env=dict(os.environ, **env), capture_output=True)
        assert (result.returncode == 0) == allowed, env


def test_active_audit_reads_main_not_frozen_compatibility_master(prepared):
    path = prepared / '.workflow/adoption.json'
    state = json.loads(path.read_text())
    state.update(state='active', evidence={k: 'reviewed report' for k in acl_adoption.ACTIVATION_EVIDENCE})
    path.write_text(json.dumps(state))
    def request(path):
        if '/pulls/' in path: return {'state': 'closed'}
        if '/branches/' in path:
            assert path.endswith('/branches/main')
            return {'commit': {'sha': 'b' * 40}}
        assert '/actions/runs?' in path
        return {'workflow_runs': [
            {'id': i, 'path': f'.github/workflows/{name}.yml', 'head_branch': 'main',
             'event': 'push', 'head_sha': 'b' * 40, 'status': 'completed', 'conclusion': 'success'}
            for i, name in enumerate(('ci', 'windows-installer'))]}
    assert acl_adoption.remote_blockers(request, prepared) == []
    acl_adoption.guard_tracker(['work', 'ACL-1248'], prepared)
