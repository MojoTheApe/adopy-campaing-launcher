#!/usr/bin/env python3
"""Portable read-only PR linkage check; no shared-repository token is needed in CI."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import time
try:
    from . import delivery_policy
except ImportError:
    try:
        import tracker_delivery_policy as delivery_policy
    except ImportError:
        import delivery_policy


def linked_numbers(body, config):
    if re.search(r'^Tracker capture:', body or '', re.M | re.I):
        raise ValueError('Capture is not an Issue; use the explicit modern subject parser')
    lines = re.findall(r'^Tracker issues:\s*([^\n]+)', body or '', re.M | re.I)
    if len(lines) != 1: raise ValueError('PR needs one explicit Tracker issues: line')
    project = config['project']; prefix = project.get('id_prefix', '')
    legacy = {value.upper(): int(number) for number,value in project.get('legacy_task_ids', {}).items()}
    tokens = [s.strip('`') for s in re.split(r'[\s,]+', lines[0].strip()) if s]
    numbers = []
    for value in tokens:
        if re.fullmatch(r'#[1-9]\d*', value): number = int(value[1:])
        elif prefix and re.fullmatch(prefix+r'-[1-9]\d*',value,re.I):
            number = legacy.get(value.upper(), int(value.split('-')[1])-project.get('id_offset',0))
            expected = project.get('legacy_task_ids',{}).get(str(number),f"{prefix}-{number+project.get('id_offset',0)}")
            if expected.casefold()!=value.casefold(): raise ValueError('Unknown task identifier')
        elif re.fullmatch(r'https://github\.com/(?:'+'|'.join(re.escape(n) for n in delivery_policy.accepted_names(config))
                          +r')/issues/[1-9]\d*',value):
            number = int(value.rsplit('/',1)[1])
        else: raise ValueError('Tracker issues must reference task IDs or Issue URLs from this repository')
        if number <= 0: raise ValueError('Unknown task identifier')
        numbers.append(number)
    if not numbers or len(set(numbers)) != len(numbers): raise ValueError('List each linked task exactly once')
    return numbers


class HandoffPending(ValueError):
    """A ready source is waiting for its Worker to record Review."""


def partial_promotion_members(request, config, pr, numbers):
    """Only a signed disposition of this actual merged promotion permits Review."""
    shared = delivery_policy.read_full_state(request, config['project']['repository'],
                                             delivery_policy.accepted_names(config))
    section = delivery_policy.execution_state(shared, config)
    marker = re.findall(r'^Tracker batch:\s*([a-f0-9]{32})\s*$', pr.get('body') or '', re.M)
    if len(marker) != 1:
        return set()
    held = section.get('integration') or {}
    batch = held if held.get('id') == marker[0] else section.get('batches', {}).get(marker[0], {})
    if not batch or set(batch.get('issues', [])) != set(numbers):
        return set()
    workflow = shared.get('delivery_workflow', {})
    carried = delivery_policy.partial_members(workflow, batch)
    document = workflow.get('acceptances', {}).get(batch['id'], {}).get('evidence', {})
    if document.get('pr') != pr['number'] or document.get('merge_sha') != pr.get('merge_commit_sha'):
        return set()
    return {int(n) for n in carried}


def check(request, config, pr_number, *, allow_transition=False, admission=False, approval_recovery=False):
    repo=config['project']['repository'];root='repos/'+repo
    pr=request(root+f'/pulls/{pr_number}')
    direction = delivery_policy.route(config, pr, request)
    base_repo = pr['base'].get('repo') or {}
    if 'full_name' in base_repo and not delivery_policy.identity_module().is_live(config, base_repo, casefold=True):
        raise ValueError('PR belongs to a different repository')
    modern = config.get('execution_policy', {}).get('schema_version') == 4
    capture = bool(re.search(r'^Tracker capture:', pr.get('body') or '', re.M | re.I))
    if capture:
        if not modern:
            raise ValueError('Capture requires the explicitly adopted modern route')
        direct = delivery_policy.direct_module()
        selected = direct.linkage(pr.get('body'), config)
        shared = delivery_policy.read_full_state(request, repo, delivery_policy.accepted_names(config))
        delivery_policy.execution_state(shared, config)
        direct.check_capture(request, config, pr, selected, shared)
        result = {'repository':repo,'pr':pr_number,'issues':[],'subject':selected,'verified':True}
        if admission:result['admission'] = delivery_policy.admit(request, config, pr, [])
        return result
    numbers=linked_numbers(pr.get('body'),config)
    delivery_policy.naming(config, pr, numbers, request)
    if direction == 'process' and len(numbers) != 1:
        raise ValueError('Process instructions require one task per source PR')
    stages={s if isinstance(s,str) else s['id']:s if isinstance(s,str) else s['phase'] for s in config['workflow']}
    modules={m['id'] for m in config['modules']}
    recovered_partial = None
    for n in numbers:
        issue=request(root+f'/issues/{n}')
        if 'task_context_policy' in config:
            delivery_policy.context_module().requirements(issue.get('body'))
        if 'pull_request' in issue: raise ValueError(f'#{n} is a PR, not a tracked task')
        labels={l['name'] for l in issue['labels']}
        status=[s[7:] for s in labels if s.startswith('status:')]
        allowed={'review','merged'}|({'in_progress'} if pr.get('draft') else set())
        if delivery_policy.policy(config):
            allowed.add('stage')
            if delivery_policy.batch_mode(config):
                allowed.add('approved')
            if direction == 'promotion' and not pr.get('draft'):
                allowed = {'stage', 'merged'}
                if (allow_transition and pr.get('merged') and delivery_policy.batch_mode(config)
                        and any(stages.get(s) == 'review' for s in status)):
                    if recovered_partial is None:
                        recovered_partial = partial_promotion_members(request, config, pr, numbers)
                    if n in recovered_partial:
                        allowed.add('review')
        if direction == 'process':
            allowed = {'review', 'merged'} | ({'in_progress'} if pr.get('draft') else set())
        resuming_merge = (allow_transition and pr.get('merged') and len(status)==2
                          and {stages.get(s) for s in status} in ({'review','merged'}, {'stage','merged'}, {'review','stage'}, {'approved','stage'}, {'approved','merged'}))
        if direction == 'process':
            resuming_merge = (allow_transition and pr.get('merged') and len(status) == 2
                              and {stages.get(s) for s in status} == {'review', 'merged'})
        resuming_merge = resuming_merge or (approval_recovery and delivery_policy.batch_mode(config)
                                            and direction == 'approval' and len(status) == 2
                                            and {stages.get(s) for s in status} == {'review', 'approved'})
        if not resuming_merge and (len(status)!=1 or stages.get(status[0]) not in allowed):
            phases = [stages.get(s) for s in status]
            handing_off = (phases == ['in_progress'] or len(phases) == 2
                           and set(phases) == {'in_progress', 'review'})
            if (not admission and not pr.get('draft') and pr.get('state') == 'open'
                    and config.get('execution_policy', {}).get('schema_version') in (2, 3)
                    and direction in ('approval', 'process') and handing_off
                    and issue.get('state') == 'open'
                    and not labels.intersection({'flag:blocked', 'flag:archived'})):
                raise HandoffPending(f'#{n}: waiting for the Worker handoff to Review')
            raise ValueError(f'#{n}: start and implement the task, then move it to Review before a ready PR')
        closed_by_merge = allow_transition and pr.get('merged') and issue.get('state_reason')=='completed'
        if 'flag:archived' in labels or issue.get('state_reason')=='not_planned' or issue.get('state')=='closed' and stages.get(status[0])!='merged' and not closed_by_merge:
            raise ValueError(f'#{n} is archived or cancelled')
        if 'flag:blocked' in labels: raise ValueError(f'#{n} has an unresolved blocker')
        module=[s[7:] for s in labels if s.startswith('module:')]
        kind=[s[5:] for s in labels if s.startswith('type:')]
        priority=[s[9:] for s in labels if s.startswith('priority:')]
        if len(module)!=1 or module[0] not in modules or len(kind)!=1 or kind[0] not in ('feature','bug','improvement','research','operations'):
            raise ValueError(f'#{n}: classify one valid module and type')
        if len(priority)!=1 or priority[0] not in ('high','medium','low'):
            raise ValueError(f'#{n}: choose one valid priority')
    result = {'repository':repo,'pr':pr_number,'issues':numbers,'verified':True}
    if modern and not re.search(r'^Tracker batch:', pr.get('body') or '', re.M):
        result['subject'] = delivery_policy.direct_module().linkage(pr.get('body'), config)
    if admission:
        result['admission'] = delivery_policy.admit(request, config, pr, numbers)
    return result


def check_with_handoff_wait(request, config, pr_number, *, admission=False, sleep=time.sleep, env=None):
    """Only CI feedback waits; final admission remains immediate and strict."""
    identity = None
    # A plain transport follows whatever now answers under the configured name.
    # With a configured id, prove the live name once and read only there.
    names = delivery_policy.identity_module()
    names.validate(config['project'])
    repository = config['project']['repository']
    request = names.reroute(request, repository, names.live_name(request, config, env))

    def current_request(path):
        nonlocal identity
        value = request(path)
        if path == 'repos/' + repository + f'/pulls/{pr_number}':
            current = json.dumps({key: value.get(key) for key in
                                  ('body', 'state', 'draft', 'merged')},
                                 sort_keys=True)
            for side in ('head', 'base'):
                branch = value.get(side) or {}
                current += json.dumps((branch.get('sha'), branch.get('ref'),
                                      (branch.get('repo') or {}).get('full_name')), sort_keys=True)
            if identity is not None and current != identity:
                raise ValueError('PR changed while waiting for its handoff; check the current candidate')
            identity = current
        return value

    for attempt in range(13):
        try:
            return check(current_request, config, pr_number, admission=admission)
        except HandoffPending:
            if attempt == 12:
                raise
            sleep(5)


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--pr',type=int,required=True)
    p.add_argument('--config',type=Path,default=Path(__file__).resolve().parents[2]/'tracker/config.json')
    p.add_argument('--admission', action='store_true', help='Verify independent review, required checks and stage before merging')
    args=p.parse_args()
    if args.pr<1: raise ValueError('PR number must be positive')
    def request(path):
        result=subprocess.run(['gh','api',path],text=True,capture_output=True,timeout=90)
        if result.returncode: raise RuntimeError('GitHub read failed; PR linkage is not verified')
        return json.loads(result.stdout)
    print(json.dumps(check_with_handoff_wait(request,json.loads(args.config.read_text()),args.pr,admission=args.admission,env=os.environ),indent=2))


if __name__=='__main__':
    try: main()
    except (OSError,ValueError,KeyError,RuntimeError,subprocess.SubprocessError) as error:
        print(str(error));raise SystemExit(1)
