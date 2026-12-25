"""ACL-3286: review refuses while an owner-only acceptance line is still in the Issue.

Fixture bodies are made-up text (the repository is public)."""
import re
import sys
from pathlib import Path

import pytest

from scripts import acl_owner_lines

REPO = acl_owner_lines._project(Path(__file__).resolve().parents[1])['repository']


def body(*criteria):
    return '\n'.join([
        '## Description',
        'A made-up task used only by this test.',
        '',
        '## Specifications',
        '- Parser keeps the order of fields.',
        '',
        '### Acceptance',
        '- [ ] The parser test covers empty input; test',
        *criteria,
    ])


FIRST = 9  # line number of the first extra criterion in body()


def test_an_issue_link_under_the_current_or_a_previous_name_is_the_same_task():
    current, former = 'maragents/adopy-campaing-launcher', 'MojoTheApe/adopy-campaing-launcher'
    project = {'repository': current, 'previous_repositories': [former]}
    for name in (current, former):
        assert acl_owner_lines._number(f'https://github.com/{name}/issues/2400', project) == 2400
    for other in ('ThirdOwnerExample/adopy-campaing-launcher', 'x' + former, former + '-fork'):
        with pytest.raises(ValueError, match='Unknown task identifier'):
            acl_owner_lines._number(f'https://github.com/{other}/issues/2400', project)
    with pytest.raises(ValueError, match='Unknown task identifier'):  # nothing declared, nothing accepted
        acl_owner_lines._number(f'https://github.com/{former}/issues/2400', {'repository': current})


class FakeApi:
    """Serves only PR and Issue reads, the way a Write-only token sees them."""

    def __init__(self, prs=None, issues=None, broken=False):
        self.prs, self.issues, self.broken, self.calls = prs or {}, issues or {}, broken, []

    def __call__(self, path):
        self.calls.append(path)
        match = re.fullmatch(rf'repos/{REPO}/(pulls|issues)/(\d+)', path)
        if not match:
            pytest.fail(f'unexpected GitHub call (no role/permission reads allowed): {path}')
        if self.broken:
            raise OSError('GitHub GET failed (HTTP 403)')
        kind, number = match.group(1), int(match.group(2))
        if kind == 'pulls':
            return {'number': number, 'body': self.prs[number],
                    'base': {'repo': {'permissions': {'admin': False, 'maintain': False, 'push': True}}}}
        return {'number': number, 'body': self.issues[number], 'labels': []}


FAMILIES = [
    ('dev-prod-run', '- [ ] DEV run per the protocol, result recorded'),
    ('dev-prod-run', '- [ ] Проверено на PROD, результат записан'),
    ('deploy', '- [ ] Hub worker deployed to Cloudflare and answering'),
    ('publish', '- [ ] Publish a sample campaign live on a test account'),
    ('d1-migration', '- [ ] Apply the D1 migration 0099 to the remote database'),
    ('settings', '- [ ] Cloudflare Access settings updated for the new path'),
    ('settings', '- [ ] GitHub branch protection requires the new check'),
    ('owner-actor', '- [ ] Confirmed by the owner in the app'),
    ('owner-actor', '- [ ] Владелец проверил новый экран'),
    ('owner-actor', "- [ ] Shipped only after the owner's OK"),
    ('publish', '- [ ] The ad is published on a pilot account'),
    ('dev-prod-run', '- [ ] Ran the protocol against the DEV hub'),
    ('dev-prod-run', '- [ ] PROD: campaign created and visible'),
    ('deploy', '- [ ] Rolled out to production'),
    ('deploy', '- [ ] Released to prod after review'),
    ('publish', '- [ ] Campaign created in a real ad account'),
    ('publish', '- [ ] Tested on the real Facebook account'),
    ('publish', '- [ ] Проверено вручную на боевом аккаунте'),
    ('settings', '- [ ] Cloudflare Access policy updated'),
    ('settings', '- [ ] Repository secret added in GitHub'),
    ('settings', '- [ ] Secret SAMPLE_KEY set in the Worker'),
    ('owner-actor', '- [ ] Owner runs the DEV protocol and records the result'),
    ('owner-actor', '- [ ] Owner OKs the change'),
    ('owner-actor', '- [ ] The owner does a manual pass'),
]


@pytest.mark.parametrize('family,line', FAMILIES)
def test_source_record_review_refuses_each_owner_only_family(family, line):
    api = FakeApi(prs={2400: 'Tracker issues: ACL-3400\n'}, issues={2400: body(line)})
    with pytest.raises(ValueError) as error:
        acl_owner_lines.preflight(['record-review', '--pr', '2400', '--evidence-file', 'x.json'], request=api)
    text = str(error.value)
    assert f'ACL-3400 line {FIRST}: {line}' in text
    assert family in text
    assert 'Split it into a follow-up Issue first (verbatim), then re-run.' in text
    assert acl_owner_lines.MARKER in text
    assert [f['family'] for f in acl_owner_lines.owner_only_lines(body(line))] == [family]


@pytest.mark.parametrize('criteria', [
    (),
    ('- [x] DEV run per the protocol, result recorded',),
    ('* [X] Confirmed by the owner in the app',),
    ('- [ ] Tests never touch DEV or PROD; test (agent-provable)',),
    ('- [ ] Publish button stays disabled until checks pass; test (Agent-Provable)',),
    ('```', '- [ ] DEV run per the protocol, result recorded', '```'),
    ('- [ ] Development notes stay in the docs folder; test',),
    ('- [ ] Product names in the report are sorted; test',),
    ('- [ ] There are tests for launch, publish and scheduled jobs; test',),
    ('- [ ] A stale owner is refused and the claim owner key is kept; test',),
    ('- [ ] Every hard-coded owner/repo path is listed',),
    ('- [ ] Builds in production mode; test',),
    ('- [ ] Login works in production build; test',),
    ('- [ ] Tests run in dev mode only; test',),
    ('- [ ] Deploy script refuses a dirty tree; test',),
    ('- [ ] Error shown when the deployment id is missing; test',),
    ('- [ ] Publish dry-run in tests never calls the real API; test',),
    ('- [ ] Settings page shows the access token field; test',),
    ('- [ ] GitHub settings link opens in a new tab; test',),
    ('- [ ] claim owner check refuses another worker; test',),
    ('- [ ] A record for the owner is created in the fixture; test',),
    ('- [ ] Docs explain the owner\'s decision path',),
])
def test_clean_checked_marked_or_fenced_lines_pass(criteria):
    api = FakeApi(prs={2400: 'Tracker issues: ACL-3400\n'}, issues={2400: body(*criteria)})
    assert acl_owner_lines.preflight(['record-review', '--pr', '2400', '--apply'], request=api) == []


def test_integration_review_refuses_listing_every_member_line():
    issues = {2401: body('- [ ] DEV run per the protocol, result recorded'),
              2402: body('- [ ] Apply the D1 migration 0099 to the remote database',
                         '- [ ] Clean line; test',
                         '- [ ] Confirmed by the owner in the app'),
              2403: body()}
    api = FakeApi(prs={2500: 'Batch\n\nTracker issues: ACL-3401, ACL-3402, ACL-3403\n'}, issues=issues)
    for arguments in (['batch', 'review-acquire', '--pr', '2500', '--actor', 'Reviewer-R0001'],
                      ['record-review', '--pr=2500', '--evidence-file', 'x.json']):
        with pytest.raises(ValueError) as error:
            acl_owner_lines.preflight(arguments, request=api)
        text = str(error.value)
        assert f'ACL-3401 line {FIRST}: - [ ] DEV run per the protocol' in text
        assert f'ACL-3402 line {FIRST}: - [ ] Apply the D1 migration' in text
        assert f'ACL-3402 line {FIRST + 2}: - [ ] Confirmed by the owner' in text
        assert 'ACL-3403' not in text and 'Clean line' not in text


@pytest.mark.parametrize('arguments', [
    ['check-pr', '2400'],
    ['work', 'ACL-3400', '--actor', 'Worker-W0001'],
    ['start', '#2400'],
    ['set', 'ACL-3400', '--status', 'ready'],
    ['task-context', 'assess', 'ACL-3400'],
    ['execution', 'handoff', '2400', '--pr', '2400'],
])
def test_early_points_warn_without_refusing(arguments):
    line = '- [ ] DEV run per the protocol, result recorded'
    api = FakeApi(prs={2400: 'Tracker issues: ACL-3400\n'}, issues={2400: body(line)})
    warnings = acl_owner_lines.preflight(arguments, request=api)
    assert len(warnings) == 1
    assert f'ACL-3400 line {FIRST}: {line}' in warnings[0]
    assert warnings[0].startswith('Warning')


def test_failed_read_warns_on_early_points_but_refuses_review():
    api = FakeApi(broken=True)
    warnings = acl_owner_lines.preflight(['check-pr', '2400'], request=api)
    assert len(warnings) == 1 and 'could not check' in warnings[0]
    with pytest.raises(ValueError, match='could not read'):
        acl_owner_lines.preflight(['record-review', '--pr', '2400'], request=api)


@pytest.mark.parametrize('arguments', [
    ['guide'], ['list'], ['batch', 'approve', '--claim', 'c'], ['work', '--title', 'New'],
    ['set', 'ACL-3400', '--priority', 'high'], ['execution', 'show'], ['record-review', '--help'],
])
def test_other_commands_make_no_call(arguments):
    api = FakeApi()
    assert acl_owner_lines.preflight(arguments, request=api) == []
    assert api.calls == []


def test_refusal_needs_no_role_read_and_only_pr_and_issue_reads():
    api = FakeApi(prs={2400: 'Tracker issues: ACL-3400\n'},
                  issues={2400: body('- [ ] Confirmed by the owner in the app')})
    with pytest.raises(ValueError):
        acl_owner_lines.preflight(['record-review', '--pr', '2400'], request=api)
    assert api.calls == [f'repos/{REPO}/pulls/2400', f'repos/{REPO}/issues/2400']
    source = acl_owner_lines.__file__
    with open(source, encoding='utf-8') as handle:
        text = handle.read().lower()
    for role_read in ('collaborators', '/permission', 'maintain', "'admin'", 'repos/{}/teams'):
        assert role_read not in text


def test_every_pattern_has_a_reason():
    families = [row[0] for row in acl_owner_lines.OWNER_ONLY]
    assert sorted(set(families)) == sorted(
        ['dev-prod-run', 'deploy', 'publish', 'd1-migration', 'settings', 'owner-actor'])
    assert all(len(row) == 3 and row[2].strip() for row in acl_owner_lines.OWNER_ONLY)


def _adapter(monkeypatch, api, argv):
    from scripts import acl_adoption, acl_task_tracker
    monkeypatch.setattr(acl_adoption, 'guard_tracker', lambda args: None)
    monkeypatch.setitem(sys.modules, 'acl_adoption', acl_adoption)
    monkeypatch.setattr(acl_owner_lines, 'github', api)
    monkeypatch.setitem(sys.modules, 'acl_owner_lines', acl_owner_lines)
    monkeypatch.setattr(sys, 'argv', ['acl_task_tracker.py', *argv])
    calls = []
    monkeypatch.setattr(acl_task_tracker.runpy, 'run_path', lambda path, **kwargs: calls.append(path))
    return acl_task_tracker, calls


def test_adapter_refuses_before_the_engine(monkeypatch, capsys):
    api = FakeApi(prs={2400: 'Tracker issues: ACL-3400\n'},
                  issues={2400: body('- [ ] Publish a sample campaign live on a test account')})
    tracker, calls = _adapter(monkeypatch, api, ['record-review', '--pr', '2400', '--evidence-file', 'x'])
    assert tracker.main() == 1
    assert calls == []
    assert f'ACL-3400 line {FIRST}' in capsys.readouterr().err


def test_adapter_warns_and_still_delegates(monkeypatch, capsys):
    api = FakeApi(prs={2400: 'Tracker issues: ACL-3400\n'},
                  issues={2400: body('- [ ] Publish a sample campaign live on a test account')})
    tracker, calls = _adapter(monkeypatch, api, ['check-pr', '2400'])
    assert tracker.main() == 0
    assert len(calls) == 1
    assert 'Warning' in capsys.readouterr().err


OWNER_LINE = '- [ ] Confirmed by the owner in the app'


@pytest.mark.parametrize('arguments', [
    ['--config', 'tracker/config.json', 'record-review', '--pr', '2400', '--evidence-file', 'e'],
    ['--config=tracker/config.json', 'record-review', '--pr', '2400'],
    ['--gh', '["gh"]', 'batch', 'review-acquire', '--pr', '2400'],
    ['record-review', '--p', '2400', '--evidence-file', 'e'],
    ['record-review', '--p=2400'],
    ['record-review', '--pr', '2499', '--pr', '2400'],
    ['batch', 'review-acquire', '--pr', '2499', '--pr=2400'],
    ['batch', '--pr', '2400', 'review-acquire'],
])
def test_option_order_and_argparse_forms_cannot_skip_the_refusal(arguments):
    api = FakeApi(prs={2400: 'Tracker issues: ACL-3400\n', 2499: 'Tracker issues: ACL-3499\n'},
                  issues={2400: body(OWNER_LINE), 2499: body()})
    with pytest.raises(ValueError, match=f'ACL-3400 line {FIRST}'):
        acl_owner_lines.preflight(arguments, request=api)


@pytest.mark.parametrize('arguments', [['record-review', '--evidence-file', 'e'],
                                       ['batch', 'review-acquire', '--actor', 'Reviewer-R0001']])
def test_review_without_a_readable_pr_fails_closed(arguments):
    with pytest.raises(ValueError, match='--pr N'):
        acl_owner_lines.preflight(arguments, request=FakeApi())


@pytest.mark.parametrize('pr_body', ['No tracker line here', 'Tracker issues: ACL-3400\nTracker issues: ACL-3401\n'])
def test_review_pr_without_one_tracker_line_fails_closed(pr_body):
    api = FakeApi(prs={2400: pr_body}, issues={2400: body()})
    with pytest.raises(ValueError, match='could not read'):
        acl_owner_lines.preflight(['record-review', '--pr', '2400'], request=api)
    assert acl_owner_lines.preflight(['check-pr', '2400'], request=api)[0].startswith('Warning')


def test_missing_config_warns_on_early_points_and_refuses_review(tmp_path):
    api = FakeApi(prs={2400: 'Tracker issues: ACL-3400\n'}, issues={2400: body(OWNER_LINE)})
    warnings = acl_owner_lines.preflight(['work', 'ACL-3400'], request=api, root=tmp_path)
    assert len(warnings) == 1 and 'could not check' in warnings[0]
    with pytest.raises(ValueError, match='could not read'):
        acl_owner_lines.preflight(['record-review', '--pr', '2400'], request=api, root=tmp_path)


def test_line_numbers_match_the_engine_post_main_criteria():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    engines = sorted((root / '.tracker-runtime').glob('*/tracker/acceptance.py'))
    if not engines:
        pytest.skip('pinned engine checkout is not present')
    source = engines[0].read_text(encoding='utf-8')
    start = source.index('def criteria(')
    end = source.index('\ndef ', start + 1)
    namespace = {'re': re}
    exec(source[start:end], namespace)
    sample = '\n'.join(['# T', '- [ ] a', '  * [ ] b', '+ [ ] c', '- [x] d', '```', '- [ ] e', '```',
                        '~~~', '- [ ] f', '```', '- [ ] g', '~~~', '- [ ] h'])
    assert [(r['line'], r['criterion']) for r in namespace['criteria'](sample)] == acl_owner_lines.criteria(sample)


@pytest.mark.parametrize('line,family', [
    ('- [ ] DEV run per the protocol, result recorded', 'dev-prod-run'),
    ('- [ ] Owner confirms the new screen', 'owner-actor'),
])
@pytest.mark.parametrize('marker', ['(agent-provable)', '(Agent-Provable)', '(AGENT-PROVABLE)'])
def test_marker_lets_an_otherwise_refused_line_through(line, family, marker):
    # T1 (R1211H): the same line without the marker is refused, so the marker is what passes it.
    plain = FakeApi(prs={2400: 'Tracker issues: ACL-3400\n'}, issues={2400: body(line)})
    with pytest.raises(ValueError, match=family):
        acl_owner_lines.preflight(['record-review', '--pr', '2400'], request=plain)
    marked = FakeApi(prs={2400: 'Tracker issues: ACL-3400\n'}, issues={2400: body(f'{line} {marker}')})
    assert acl_owner_lines.preflight(['record-review', '--pr', '2400'], request=marked) == []
    assert acl_owner_lines.owner_only_lines(body(f'{line} {marker}')) == []
