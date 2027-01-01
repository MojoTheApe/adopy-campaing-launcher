#!/usr/bin/env python3
"""ACL-native read-only linkage, independent review and exact integration admission.

The repository variable selects this route only after separately verified cutover.
No code here writes Issues, PRs, reservations, release tags or retired state.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / '.workflow/tools'))
import tracker_pr_check as links
import tracker_delivery_policy as rules
from tracker_ci_evidence import unique_object
if __package__:
    from .acl_owner_lines import owner_only_lines
    from .acl_native_claim import require_issue, require_integration, SOURCE_MARKER
    from . import acl_ci_reuse as reuse
else:
    from acl_owner_lines import owner_only_lines
    from acl_native_claim import require_issue, require_integration, SOURCE_MARKER
    import acl_ci_reuse as reuse

from src import github_repos

REPO = github_repos.SOURCE
REPO_ID = github_repos.SOURCE_ID
API = 'repos/' + REPO
VARIABLE = 'TRACKER_NATIVE_WORKFLOW'
CHECKS = ('descriptor', 'tracker-link', 'ACL verification', 'Installer verification')
PHASES = {'idea','backlog','todo','in_progress','review','approved','merged'}


def need(ok, message):
    if not ok:
        raise ValueError(message)


def github(path):
    result = subprocess.run(['gh','api',path], capture_output=True,text=True,timeout=90)
    need(result.returncode == 0, 'GitHub read failed; native admission not verified')
    return json.loads(result.stdout)


def git(*args, root=ROOT):
    return subprocess.check_output(['git', *args], cwd=root, text=True, stderr=subprocess.PIPE).strip()


def selection(value):
    need(isinstance(value,dict) and set(value) == {'tracker_state','historical_issues'}
         and isinstance(value['tracker_state'],str) and rules.SHA.fullmatch(value['tracker_state'])
         and isinstance(value['historical_issues'],list)
         and all(type(n) is int and n>0 for n in value['historical_issues'])
         and value['historical_issues']==sorted(set(value['historical_issues'])), 'Invalid native ACL cutover record')
    return value


def selected(request, raw, *, record=None):
    if record is None:
        return selection(json.loads(raw,object_pairs_hook=unique_object)) if raw else None
    variable=request(API+'/actions/variables/'+VARIABLE)
    need(variable.get('name')==VARIABLE and isinstance(variable.get('value'),str), 'Actual paired native selection missing')
    active=selection(json.loads(variable['value'],object_pairs_hook=unique_object))
    need(active==selection(record), 'Native selection changed; stop, never restart an old writer')
    return active


def ref(request, branch):
    row=request(API+'/git/ref/heads/'+branch)
    sha=(row.get('object') or {}).get('sha','')
    need(row.get('ref')=='refs/heads/'+branch and isinstance(sha,str) and rules.SHA.fullmatch(sha), 'Invalid '+branch+' ref')
    return sha


def frozen(request, manifest):
    need(ref(request,'tracker-state')==manifest['tracker_state'], 'Retired tracker-state changed; stop native work')


def contract(config, request):
    p=config['project']; d=rules.policy(config)
    need(p['repository']==REPO and p.get('repository_id')==REPO_ID and p['base_branch']=='main'
         and d['staging']['enabled'] is False and d['completion']=='verified-stable-package'
         and tuple(d['required_checks'])==CHECKS and request(API).get('id')==REPO_ID,
         'Only the actual ACL package repository with retained delivery checks can use this route')
    return p


def old_state(request, config, manifest):
    frozen(request,manifest)
    # Hydrate old archive only for a genuinely retained approval/dependency. Pin
    # the active document to the immutable cutover commit, not a mutable ref.
    def pinned(path):
        if path==API+'/contents/.tracker-state.json?ref=tracker-state':
            path=path.replace('ref=tracker-state','ref='+manifest['tracker_state'])
        return request(path)
    state=rules.read_full_state(pinned,REPO,rules.accepted_names(config))
    frozen(request,manifest)
    return state


def issue(request, config, n, *, phases=None, open_only=True):
    item=request(API+f'/issues/{n}')
    need(item.get('number')==n and 'pull_request' not in item and item.get('repository_url')=='https://api.github.com/'+API,
         f'#{n}: foreign or non-Issue record')
    labels={x['name'] for x in item['labels']}
    found={s[7:] for s in labels if s.startswith('status:')}
    need(len(found)==1 and found<=PHASES and (phases is None or found<=phases), f'#{n}: incorrect or ambiguous ACL phase')
    need(not labels&{'flag:archived','flag:blocked','flag:paused','tracker:control'} and item.get('state_reason')!='not_planned'
         and (not open_only or item.get('state')=='open'), f'#{n}: blocked, archived, cancelled or closed')
    for prefix, choices in [('module:',{m['id'] for m in config['modules']}),('type:',{'feature','bug','improvement','research','operations'}),('priority:',{'high','medium','low'})]:
        values={x[len(prefix):] for x in labels if x.startswith(prefix)}
        need(len(values)==1 and values<=choices, f'#{n}: invalid {prefix[:-1]}')
    return item, next(iter(found))


def marker(pr, name, pattern, *, optional=False):
    rows=re.findall(r'^'+re.escape(name)+r':\s*('+pattern+r')\s*$',pr.get('body') or '',re.M)
    count=len(re.findall(r'^'+re.escape(name)+r':',pr.get('body') or '',re.M))
    need((count==0 and optional) or count==1 and len(rows)==1, 'Expected one exact '+name+' marker')
    return rows[0] if rows else None


def pr_row(request, n, *, merged=False):
    row=request(API+f'/pulls/{n}')
    need(row.get('number')==n and row.get('state')==('closed' if merged else 'open') and bool(row.get('merged'))==merged
         and (row['base'].get('repo') or {}).get('id')==REPO_ID and (row['head'].get('repo') or {}).get('id')==REPO_ID
         and row['base']['ref']=='main' and all(rules.SHA.fullmatch(row[k].get('sha','')) for k in ('head','base')),
         'Expected exact local ACL main-targeted PR')
    return row


def linked(request, config, manifest, number, *, merged=False):
    contract(config,request); frozen(request,manifest)
    pr=pr_row(request,number,merged=merged)
    numbers=links.linked_numbers(pr.get('body'),config)
    need(not set(numbers)&set(manifest['historical_issues']), 'Immutable historic Issue cannot enter new work')
    candidate=bool(re.fullmatch(r'codex/batch-[a-f0-9]{32}',pr['head']['ref']))
    rules.naming(config,pr,numbers)  # same task IDs/branch syntax, no legacy state read
    need(candidate or len(numbers)==1,'A working PR must link exactly one Issue')
    phases={'merged'} if merged else ({'approved'} if candidate else {'in_progress','review','approved'} if pr['draft'] else {'review','approved'})
    items={n:issue(request,config,n,phases=phases)[0] for n in numbers}
    return {'pr':pr,'items':items,'numbers':numbers,'batch':candidate}


def native_source_refs(body,config):
    """Explicit ACL opt-in, separate from Tracker's ordinary delivery `needs:`."""
    result=[]
    for line in body.splitlines():
        if SOURCE_MARKER.match(line):
            match=re.fullmatch(r'\s*(?:[-*+]\s+)?requires-source:\s*(ACL-[0-9]+[a-z]?)\s*',line,re.I)
            need(match is not None, 'Expected one local ACL ID per requires-source line')
            target,=links.linked_numbers('Tracker issues: '+match.group(1),config)
            need(target not in result,'Duplicate requires-source dependency')
            result.append(target)
    return result


def recorded_source(request,config,manifest,n):
    """Read unique genuine coordinator evidence; never infer a receipt from a label."""
    if __package__:
        from . import acl_native_release as release
    else:
        import acl_native_release as release
    claims=[]
    summary=r'^Merged to main in PR ([0-9]+) as ([a-f0-9]{40})\. Verified result: (\S+)'
    canonical=r'https://github\.com/'+re.escape(REPO)+r'/pull/([1-9][0-9]*)#issuecomment-([1-9][0-9]*)'
    for page in range(1,101):
        rows=request(API+f'/issues/{n}/comments?per_page=100&page={page}')
        need(isinstance(rows,list),f'#{n}: native source comments unavailable')
        claims.extend(row['id'] for row in rows if re.search(r'^Native merged:|^Merged to main in PR .*?Verified result:',row.get('body') or '',re.M))
        if len(rows)<100: break
    else:
        raise ValueError(f'#{n}: incomplete native source comments')
    if not claims:
        return False
    values=[];pointers={}
    for claim in dict.fromkeys(claims):
        c=trusted_comment(request,n,claim)
        body=c.get('body') or ''
        documents=re.findall(r'^Native merged: (.+)$',body,re.M)
        summaries=re.findall(summary,body,re.M)
        need(len(documents)+len(summaries)==1,f'#{n}: expected one actual Native merged receipt or pointer per comment')
        if summaries or documents[0].startswith('https://'):
            url=summaries[0][2] if summaries else documents[0]
            match=re.fullmatch(canonical,url)
            need(match is not None,f'#{n}: invalid native source receipt pointer')
            pr,comment_id=map(int,match.groups())
            key=pr,comment_id
            if key not in pointers:
                pointers[key],_=comment(request,pr,comment_id,'merged')
            value=pointers[key]
            need(value.get('pr')==pr and (not summaries or
                 (int(summaries[0][0])==pr and summaries[0][1]==value.get('merge_sha'))),
                 f'#{n}: source pointer differs from actual PR receipt')
        else:
            value=json.loads(documents[0],object_pairs_hook=unique_object)
            need(isinstance(value,dict),'Invalid native evidence')
        values.append(value)
    value=values[0]
    need(all(other==value for other in values),f'#{n}: conflicting native source receipts')
    pr=value.get('pr'); admission=value.get('admission_comment')
    need(type(pr) is int and pr>0 and type(admission) is int and admission>0,
         f'#{n}: invalid native source receipt')
    actual=release.merged_context(request,config,manifest,pr,admission,issues=[n])
    need(value==actual and n in value['issues'],f'#{n}: native source receipt differs from actual admitted integration')
    return True


def retained_source(request,config,manifest,n,item,old):
    """Verify actual frozen pending source ancestry without asserting delivery."""
    receipt=old.get('delivery_workflow',{}).get('tasks',{}).get(str(n),{})
    summary=rules.completion_assessment(item,config,receipt,activated=rules.completion_state(old,config))
    sources=receipt.get('sources',[])
    need(receipt.get('state')=='pending' and receipt.get('policy')==rules.fingerprint(config)
         and receipt.get('scope_provenance') and rules.scope_matches(item,receipt.get('scope'),config)
         and summary['admitted'] and summary['delivery_required'] and not summary['complete'] and sources,
         f'#{n}: original pending receipt/current accepted scope not proven')
    current=ref(request,'main')
    for source in sources:
        number=source.get('pr');sha=source.get('merge_sha','');tree=source.get('tree_sha','')
        need(type(number) is int and number>0 and rules.SHA.fullmatch(sha) and rules.SHA.fullmatch(tree),
             f'#{n}: malformed retained source proof')
        pr=pr_row(request,number,merged=True)
        need(pr.get('merge_commit_sha')==sha and n in links.linked_numbers(pr.get('body'),config)
             and rules.tree(request,API,sha)==tree and (sha==current or request(API+'/compare/'+sha+'...'+current).get('status')=='ahead'),
             f'#{n}: original admitted source PR/tree not integrated on actual main')
    frozen(request,manifest)


def dependencies(request,config,manifest,items):
    old=None; historical=set(manifest['historical_issues'])
    for n,item in items.items():
        body=item.get('body') or ''
        for dep in rules.dependencies(body,REPO,rules.accepted_names(config)[1:]):
            k,=links.linked_numbers('Tracker issues: '+dep,config)
            target,phase=issue(request,config,k,phases={'merged'},open_only=False)
            if k in historical:
                if old is None:
                    old=old_state(request,config,manifest)
                receipt=old.get('delivery_workflow',{}).get('tasks',{}).get(str(k),{})
                need(rules.completion_assessment(target,config,receipt,activated=rules.completion_state(old,config))['complete'],
                     f'#{n}: historical dependency {dep} not proven complete')
            else:
                need(target.get('state')=='closed' and target.get('state_reason')=='completed', f'#{n}: dependency {dep} not delivered')
        for k in native_source_refs(body,config):
            need(k!=n,f'#{n}: source dependency cannot reference itself')
            target,phase=issue(request,config,k,phases={'merged'},open_only=False)
            if k in historical:
                if old is None: old=old_state(request,config,manifest)
                receipt=old.get('delivery_workflow',{}).get('tasks',{}).get(str(k),{})
                need(rules.completion_assessment(target,config,receipt,activated=rules.completion_state(old,config))['complete'],
                     f'#{n}: historical source dependency #{k} not proven complete')
            elif target.get('state')=='closed' and target.get('state_reason')=='completed':
                continue  # already meets the stricter ordinary dependency contract
            else:
                need(target.get('state')=='open',f'#{k}: source dependency is not active or completed')
                if not recorded_source(request,config,manifest,k):
                    if old is None: old=old_state(request,config,manifest)
                    retained_source(request,config,manifest,k,target,old)


def approval(request,config,manifest,linked,*,retained_state=None):
    """Existing genuinely approved PR only; no copying approvals or changing phases."""
    n,=linked['numbers']; pr=linked['pr']
    need(not pr['draft'] and {x['name'] for x in linked['items'][n]['labels'] if x['name'].startswith('status:')}=={'status:approved'},
         'Only an actual still-Approved source can use the frozen legacy review')
    state=retained_state if retained_state is not None else old_state(request,config,manifest)
    retained=state['execution']['approvals'].get(str(n),{})
    review=retained.get('review',{})
    need(retained.get('issue')==n and retained.get('pr')==pr['number'] and retained.get('branch')==pr['head']['ref']
         and retained.get('policy')==rules.fingerprint(config) and retained.get('head_sha')==pr['head']['sha']
         and rules.scope_matches(linked['items'][n],retained.get('scope'),config)
         and review.get('main_sha')==retained.get('main_sha') and retained.get('base_sha')==review.get('base_sha')
         and review.get('issue_scopes')=={str(n):retained.get('scope')}
         and rules.review_matches(review,config,dict(pr,base=dict(pr['base'],sha=review.get('base_sha'))),
                                 rules.tree(request,API,pr['head']['sha']),[n]),
         'Current source is not the exact frozen genuinely approved Issue/PR/scope')
    return review


def linkage(request,config,manifest,number):
    row=linked(request,config,manifest,number); pr=row['pr']
    if row['batch']:
        claim=marker(pr,'Native integration claim','[a-f0-9]{40}')
        require_integration(request,claim)
    else:
        n,=row['numbers']; claim=marker(pr,'Native claim','[a-f0-9]{40}',optional=True)
        if claim:
            require_issue(request,n,claim)
        else:
            approval(request,config,manifest,row)
    return row


def clean_merge(base,head,*,root=ROOT):
    try:
        value=git('merge-tree','--write-tree',base,head,root=root)
    except subprocess.CalledProcessError as error:
        raise ValueError('Source conflict or unavailable exact commit; author must reconcile and review changed work') from error
    need(rules.SHA.fullmatch(value),'Exact conflict-free merge tree unavailable')
    return value


def ancestor(a,b,*,root=ROOT):
    return subprocess.run(['git','merge-base','--is-ancestor',a,b],cwd=root,capture_output=True).returncode==0


def source_context(request,config,manifest,number):
    row=linkage(request,config,manifest,number); pr=row['pr']; n,=row['numbers']
    need(not row['batch'] and not pr['draft'],'Independent source review requires actual ready source')
    claim=marker(pr,'Native claim','[a-f0-9]{40}')
    owner=require_issue(request,n,claim)
    current=ref(request,'main')
    need(pr['base']['sha']==current, 'Current source base moved; read back the actual PR')
    base=git('merge-base',current,pr['head']['sha'])
    clean_merge(current,pr['head']['sha'])
    need(not owner_only_lines(row['items'][n].get('body')),f'#{n}: unresolved owner-only acceptance')
    return dict(kind='review',pr=number,issues=[n],head_sha=pr['head']['sha'],base_sha=base,
                tree_sha=rules.tree(request,API,pr['head']['sha']),scope=rules.task_scope(row['items'][n],config),
                claim_sha=claim,implementer=owner['actor'],implementer_session=owner['session'])


def trusted_comment(request,pr,comment_id):
    c=request(API+f'/issues/comments/{comment_id}')
    need(c.get('id')==comment_id and c.get('issue_url')=='https://api.github.com/'+API+f'/issues/{pr}'
         and c.get('author_association') in ('OWNER','MEMBER','COLLABORATOR') and c.get('created_at')==c.get('updated_at')
         and isinstance(c.get('created_at'),str),'Use actual unedited trusted PR comment')
    return c


def comment(request,pr,comment_id,kind):
    c=trusted_comment(request,pr,comment_id)
    values=re.findall(r'^Native '+kind+r': (.+)$',c.get('body') or '',re.M)
    need(len(values)==1,'Missing unique Native '+kind+' document')
    result=json.loads(values[0],object_pairs_hook=unique_object)
    need(isinstance(result,dict),'Invalid native evidence')
    return result,c['created_at']


def source_review(request,config,manifest,row,comment_id,*,check_ci=True,retained_state=None):
    pr=row['pr']; n,=row['numbers']; item=row['items'][n]
    need(not row['batch'] and not pr['draft'] and not owner_only_lines(item.get('body')), 'Source review not admissible')
    # Legacy approval is evidence, not current work ownership. The ordinary
    # CI linkage can still read that frozen proof, but manual integration needs
    # the explicit adopted Issue claim for both old and new sources.
    claim=marker(pr,'Native claim','[a-f0-9]{40}')
    owner=require_issue(request,n,claim)
    if comment_id is None: # older immutable approved source
        review=approval(request,config,manifest,row,retained_state=retained_state)
        old_head,base=review['head_sha'],review['base_sha']
    else:
        review,_=comment(request,pr['number'],comment_id,'review')
        need(review.get('kind')=='review' and review.get('verdict')=='approved' and review.get('pr')==pr['number']
             and review.get('issues')==[n] and review.get('claim_sha')==claim and review.get('implementer')==owner['actor'] and review.get('implementer_session')==owner['session']
             and isinstance(review.get('reviewer'),str) and review['reviewer'].strip() and review['reviewer']!=owner['actor']
             and isinstance(review.get('report'),str) and review['report'].strip() and review.get('scope')==rules.task_scope(item,config),
             'Independent reviewer, original claim or Issue scope differs')
        old_head,base=review.get('head_sha',''),review.get('base_sha','')
        need(all(isinstance(x,str) and rules.SHA.fullmatch(x) for x in (old_head,base))
             and rules.tree(request,API,old_head)==review.get('tree_sha') and ancestor(base,old_head), 'Invalid reviewed base/head/tree')
    current=ref(request,'main'); new_head=pr['head']['sha']
    need(ancestor(base,current) and ancestor(old_head,new_head), 'Original reviewed work or base was replaced')
    if new_head!=old_head:
        need(ancestor(current,new_head) and rules.tree(request,API,new_head)==clean_merge(current,old_head),
             'Source was changed beyond an exact compatible base merge; re-review changed work')
    # Exact current clean integration still required even when old source is unchanged.
    clean_merge(current,new_head)
    if check_ci:
        required=rules.process_module().policy(config)['required_checks'] if rules.process_module().classify(request,config,pr) else list(CHECKS)
        rules.checked(request,API,new_head,required)
    return dict(claim_sha=claim,actor=owner['actor'],session=owner['session'])


def commits(request,pr):
    for page in range(1,101):
        rows=request(API+f'/pulls/{pr}/commits?per_page=100&page={page}')
        for row in rows:
            rules.reject_closing((row.get('commit') or {}).get('message',''))
        if len(rows)<100:
            return
    raise ValueError('Incomplete PR commit collection')


def exact_composition(current,head,source_heads,*,root=ROOT):
    # A linear sequence of clean two-parent merges, no extra implementation or
    # guessed conflict resolution in the integration branch.
    walk=head
    for source in reversed(source_heads):
        parents=git('show','-s','--format=%P',walk,root=root).split()
        need(len(parents)==2 and parents[1]==source, 'Integration has an unrelated commit or source order changed')
        need(git('rev-parse',walk+'^{tree}',root=root)==clean_merge(parents[0],source,root=root),
             'Integration contains unreviewed changes or a conflict resolution')
        walk=parents[0]
    need(walk==current,'Integration did not start at exact current main')


def pr_binding(pr):
    return (pr['number'],pr['title'],pr.get('body'),pr['draft'],pr['state'],pr['merged'],
            tuple((pr[k]['ref'],pr[k]['sha'],pr[k]['repo']['id']) for k in ('head','base')))


def revalidate_admission(request,config,manifest,rows,scopes,claims,integration_claim,owner,current):
    """One final readback of the mutable inputs after potentially long CI reads."""
    for number,original in rows.items():
        need(pr_binding(pr_row(request,number))==original,'Actual candidate/source PR changed during admission')
    current_items={}
    for n,scope in scopes.items():
        item,_=issue(request,config,n,phases={'approved'})
        current_items[n]=item
        need(rules.task_scope(item,config)==scope,'Actual Issue scope changed during admission')
        claim=claims[n]
        require_issue(request,n,claim['claim_sha'],actor=claim['actor'],session=claim['session'])
    # Revalidate dependencies after any long CI/evidence reads.
    dependencies(request,config,manifest,current_items)
    require_integration(request,integration_claim,actor=owner['actor'],session=owner['session'])
    need(ref(request,'main')==current,'Main moved during admission')
    frozen(request,manifest)


def integration_context(request,config,manifest,number,sources,*,check_ci=False):
    row=linked(request,config,manifest,number); pr=row['pr']; current=ref(request,'main')
    need(not pr['draft'] and pr['base']['sha']==current and ancestor(current,pr['head']['sha']), 'Candidate must include exact current main')
    claim=marker(pr,'Native integration claim','[a-f0-9]{40}')
    owner=require_integration(request,claim)
    dependencies(request,config,manifest,row['items']); commits(request,number)
    proofs=[]; seen=[]; heads=[]; retained=None
    bindings={number:pr_binding(pr)}
    scopes={n:rules.task_scope(item,config) for n,item in row['items'].items()}
    claims={}
    if not row['batch']:
        need(len(sources)==1 and sources[0][0]==number,'Single PR uses its own independent source review')
        need(marker(pr,'Native route','direct',optional=True)=='direct' or rules.process_module().classify(request,config,pr),
             'Single direct integration needs the exact direct route selected before CI; otherwise use a one-source batch')
    for source,review in sources:
        item=linked(request,config,manifest,source)
        n,=item['numbers']; need(n not in seen and n in row['numbers'],'Duplicate or foreign approved source')
        need({x['name'] for x in item['items'][n]['labels'] if x['name'].startswith('status:')}=={'status:approved'},
             'Only genuinely approved source enters integration')
        need(rules.task_scope(item['items'][n],config)==scopes[n],'Candidate/source Issue scope changed during admission')
        binding=pr_binding(item['pr'])
        need(source not in bindings or bindings[source]==binding,'Candidate/source PR changed during admission')
        bindings[source]=binding
        if review is None and retained is None:
            retained=old_state(request,config,manifest)
        claims[n]=source_review(request,config,manifest,item,review,check_ci=check_ci,retained_state=retained)
        commits(request,source); heads.append(item['pr']['head']['sha']); seen.append(n)
        proofs.append(dict(pr=source,review_comment=review,head_sha=heads[-1],issue=n,claim_sha=claims[n]['claim_sha']))
    need(seen==row['numbers'],'Integration does not contain every exact source in declared order')
    if row['batch']:
        exact_composition(current,pr['head']['sha'],heads)
    process=not row['batch'] and rules.process_module().classify(request,config,pr)
    required=rules.process_module().policy(config)['required_checks'] if process else list(CHECKS)
    tree=rules.tree(request,API,pr['head']['sha'])
    if check_ci:
        rules.checked(request,API,pr['head']['sha'],required)
        if not process:
            for workflow in ('ci.yml','windows-installer.yml'):
                # Existing exact tested-tree annotations and full job evidence;
                # no success-wrapper shortcut, no duplicated test execution.
                proof=reuse.find_reuse(ROOT,request,REPO,workflow,tree,pr_heads=[pr['head']['sha']])
                need(proof,'Full exact candidate test evidence missing: '+workflow)
    if check_ci:
        revalidate_admission(request,config,manifest,bindings,scopes,claims,claim,owner,current)
    else:
        need(ref(request,'main')==current,'Main moved during admission')
        frozen(request,manifest)
    return dict(kind='integration',pr=number,issues=row['numbers'],head_sha=pr['head']['sha'],base_sha=current,
                tree_sha=tree,claim_sha=claim,integrator=owner['actor'],integrator_session=owner['session'],sources=proofs,
                issue_scopes={str(n):scope for n,scope in scopes.items()},
                delivery='process-only' if process else 'verified-stable-package')


def integration(request,config,manifest,number,sources,comment_id=None):
    result=integration_context(request,config,manifest,number,sources,check_ci=True)
    if len(sources)>1:
        need(comment_id is not None,'Combined integration requires genuine independent review')
        record,_=comment(request,number,comment_id,'integration-review')
        need(all(record.get(k)==v for k,v in result.items()) and record.get('verdict')=='approved'
             and isinstance(record.get('reviewer'),str) and record['reviewer'].strip() and record['reviewer']!=result['integrator']
             and isinstance(record.get('report'),str) and record['report'].strip(), 'Combined review stale or not independent')
    return dict(result,combined_review_comment=comment_id)


def source_argument(value):
    m=re.fullmatch(r'([1-9]\d*):(legacy|[1-9]\d*)',value)
    if not m:
        raise argparse.ArgumentTypeError('Expected source PR:review-comment-id or PR:legacy')
    return int(m[1]), None if m[2]=='legacy' else int(m[2])


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pr',type=int,required=True)
    parser.add_argument('--cutover-record',type=Path)
    parser.add_argument('--review-context',action='store_true')
    parser.add_argument('--integration-context',action='store_true')
    parser.add_argument('--source',action='append',type=source_argument,default=[])
    parser.add_argument('--combined-review',type=int)
    args=parser.parse_args()
    config=json.loads((ROOT/'tracker/config.json').read_text())
    manual=any((args.review_context,args.integration_context,args.source,args.combined_review))
    need(not manual or args.cutover_record,'Manual admission needs the paired cutover record')
    manifest=selected(github,os.environ.get(VARIABLE,''),record=json.loads(args.cutover_record.read_text()) if args.cutover_record else None)
    if manifest is None:
        need(not manual,'Native workflow not active')
        if __package__:
            from .acl_pr_check import check
        else:
            from acl_pr_check import check
        print(json.dumps(check(github,args.pr))); return
    if args.review_context:
        result=source_context(github,config,manifest,args.pr)
    elif args.integration_context:
        result=integration_context(github,config,manifest,args.pr,args.source)
    elif args.source:
        result=integration(github,config,manifest,args.pr,args.source,args.combined_review)
    else:
        row=linkage(github,config,manifest,args.pr)
        result=dict(verified=True,pr=args.pr,issues=row['numbers'])
    print(json.dumps(result,indent=2,sort_keys=True))


if __name__=='__main__':
    try:
        main()
    except (OSError,ValueError,TypeError,KeyError,subprocess.SubprocessError) as error:
        print('ACL native linkage failed: '+str(error),file=sys.stderr)
        raise SystemExit(1)
