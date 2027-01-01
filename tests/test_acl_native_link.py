"""Synthetic native ACL source evidence, exact Git compatibility and package gate."""
import copy
import json
from pathlib import Path
import subprocess

import pytest
import yaml

from scripts import acl_native_link as link, acl_native_release as release
from scripts import acl_delivery_evidence as evidence

ROOT=Path(__file__).resolve().parents[1]
CONFIG=json.loads((ROOT/'tracker/config.json').read_text())
M={'tracker_state':'a'*40,'historical_issues':[12,14,20]}
H='b'*40; B='c'*40; T='d'*40; CLAIM='e'*40; MAIN='f'*40
OWNER={'actor':'Worker-opaque','session':'session-opaque'}


def issue(n=100,phase='review'):
    return {'number':n,'repository_url':'https://api.github.com/'+link.API,'state':'open','title':'Example task','body':'Keep the exact scope',
            'labels':[{'name':x} for x in ('status:'+phase,'module:'+CONFIG['modules'][0]['id'],'type:bug','priority:high')]}


def pr(number=123,head=H,base=B,body=None):
    return {'number':number,'state':'open','merged':False,'draft':False,'title':'[ACL-1100] Example task',
            'body':body or f'Tracker issues: #100\nNative claim: {CLAIM}',
            'base':{'sha':base,'ref':'main','repo':{'id':link.REPO_ID}},
            'head':{'sha':head,'ref':'codex/acl-1100-example','repo':{'id':link.REPO_ID}}}


def row(head=H,base=B):
    return {'pr':pr(head=head,base=base),'numbers':[100],'items':{100:issue()},'batch':False}


def test_exact_cutover_and_phase_guards():
    assert link.selected(lambda _:None,'') is None
    assert link.selected(lambda _:None,json.dumps(M))==M
    with pytest.raises(ValueError):
        link.selection(dict(M,historical_issues=[14,12]))
    with pytest.raises(ValueError,match='Retired'):
        link.frozen(lambda _: {'ref':'refs/heads/tracker-state','object':{'sha':MAIN}},M)
    item=issue(); item['labels'].append({'name':'flag:paused'})
    with pytest.raises(ValueError,match='blocked'):
        link.issue(lambda _:item,CONFIG,100)
    with pytest.raises(ValueError,match='incorrect'):
        link.issue(lambda _:issue(100,'merged'),CONFIG,100,phases={'approved'})


def test_actual_native_claim_and_historical_exclusion(monkeypatch):
    def request(path):
        values={link.API:{'id':link.REPO_ID},link.API+'/git/ref/heads/tracker-state':{'ref':'refs/heads/tracker-state','object':{'sha':M['tracker_state']}},
                link.API+'/pulls/123':pr(),link.API+'/issues/100':issue()}
        return values[path]
    seen=[]
    monkeypatch.setattr(link,'require_issue',lambda _,n,sha:seen.append((n,sha)))
    assert link.linkage(request,CONFIG,M,123)['numbers']==[100]
    assert seen==[(100,CLAIM)]
    with pytest.raises(ValueError,match='historic'):
        link.linkage(request,CONFIG,dict(M,historical_issues=[100]),123)


def test_retained_approval_exact_and_no_automatic_reapproval(monkeypatch):
    r=row(); r['items'][100]=issue(100,'approved'); scope=link.rules.task_scope(r['items'][100],CONFIG); p=link.rules.fingerprint(CONFIG)
    old={'issue':100,'pr':123,'branch':r['pr']['head']['ref'],'head_sha':H,'base_sha':B,'main_sha':B,'policy':p,'scope':scope,
         'review':{'verdict':'approved','head_sha':H,'base_sha':B,'main_sha':B,'tree_sha':T,'issues':[100],'policy':p,'report':'Independent proof',
                   'reviewer':'Reviewer-old','implementer':'Worker-old','issue_scopes':{'100':scope}}}
    monkeypatch.setattr(link,'old_state',lambda *args:{'execution':{'approvals':{'100':old}}})
    monkeypatch.setattr(link.rules,'tree',lambda *args:T)
    assert link.approval(None,CONFIG,M,r)==old['review']
    changed=row(MAIN,B); changed['items'][100]=issue(100,'approved')
    with pytest.raises(ValueError,match='not the exact frozen'):
        link.approval(None,CONFIG,M,changed)
    r['items'][100]['body']='Changed real scope'
    with pytest.raises(ValueError,match='not the exact frozen'):
        link.approval(None,CONFIG,M,r)


def test_compatibility_only_exact_clean_tree_and_current_scope(monkeypatch):
    r=row(); scope=link.rules.task_scope(r['items'][100],CONFIG)
    rec=dict(kind='review',pr=123,issues=[100],head_sha=H,base_sha=B,tree_sha=T,scope=scope,claim_sha=CLAIM,
             implementer=OWNER['actor'],implementer_session=OWNER['session'],reviewer='Another-agent',report='Actual report',verdict='approved')
    monkeypatch.setattr(link,'comment',lambda *args:(rec,'2026-12-31T12:00:00Z'))
    monkeypatch.setattr(link,'require_issue',lambda *args:OWNER)
    monkeypatch.setattr(link,'ref',lambda *args:MAIN)
    monkeypatch.setattr(link,'ancestor',lambda *args:True)
    monkeypatch.setattr(link,'clean_merge',lambda *args:T)
    monkeypatch.setattr(link.rules,'tree',lambda *args:T)
    monkeypatch.setattr(link.rules,'checked',lambda *args:None)
    monkeypatch.setattr(link.rules.process_module(),'classify',lambda *args:None)
    assert link.source_review(None,CONFIG,M,r,501)['claim_sha']==CLAIM  # no rereview after unrelated main
    r['pr']['head']['sha']='1'*40
    assert link.source_review(None,CONFIG,M,r,501)['claim_sha']==CLAIM  # exact compatible merge
    monkeypatch.setattr(link,'clean_merge',lambda *args:'2'*40)
    with pytest.raises(ValueError,match='changed beyond'):
        link.source_review(None,CONFIG,M,r,501)
    r['items'][100]['body']='New requirement'
    with pytest.raises(ValueError,match='scope differs'):
        link.source_review(None,CONFIG,M,r,501)
    r['items'][100]['body']=issue()['body'];rec['reviewer']=OWNER['actor']
    with pytest.raises(ValueError,match='Independent reviewer'):
        link.source_review(None,CONFIG,M,r,501)


def test_legacy_manual_integration_requires_adopted_issue_claim(monkeypatch):
    r=row(); r['items'][100]=issue(100,'approved')
    original={'head_sha':H,'base_sha':B}
    monkeypatch.setattr(link,'approval',lambda *args,**kwargs:original)
    calls=[]
    monkeypatch.setattr(link,'require_issue',lambda _,n,sha:calls.append((n,sha)) or OWNER)
    monkeypatch.setattr(link,'ref',lambda *args:MAIN)
    monkeypatch.setattr(link,'ancestor',lambda *args:True)
    monkeypatch.setattr(link,'clean_merge',lambda *args:T)
    # Genuine frozen approval alone remains readable, but does not confer a
    # current Issue reservation. The manual source gate must refuse it.
    r['pr']['body']='Tracker issues: #100'
    with pytest.raises(ValueError,match='Native claim'):
        link.source_review(None,CONFIG,M,r,None,check_ci=False)
    assert calls==[]
    # CI linkage remains a read-only frozen approval fallback before handoff.
    monkeypatch.setattr(link,'linked',lambda *args,**kw:r)
    assert link.linkage(None,CONFIG,M,123) is r and calls==[]
    r['pr']['body']+=f'\nNative claim: {CLAIM}'
    assert link.source_review(None,CONFIG,M,r,None,check_ci=False)==dict(claim_sha=CLAIM,**OWNER)
    assert calls==[(100,CLAIM)]


def test_final_readback_rejects_candidate_source_scope_or_claim_drift(monkeypatch):
    candidate=pr(123,head=H,base=B); source=pr(124,head=MAIN,base=B)
    item=issue(100,'approved'); bindings={123:link.pr_binding(candidate),124:link.pr_binding(source)}
    scopes={100:link.rules.task_scope(item,CONFIG)}; claims={100:dict(claim_sha=CLAIM,**OWNER)}
    integration='1'*40; requests=[]
    monkeypatch.setattr(link,'require_issue',lambda _,n,sha,**kw:requests.append(('issue',n,sha,kw)))
    monkeypatch.setattr(link,'require_integration',lambda _,sha,**kw:requests.append(('integration',sha,kw)))
    monkeypatch.setattr(link,'ref',lambda *args:B);monkeypatch.setattr(link,'frozen',lambda *args:None)
    def request(path):
        if path.endswith('/pulls/123'): return candidate
        if path.endswith('/pulls/124'): return source
        if path.endswith('/issues/100'): return item
        raise AssertionError(path)
    def reread(): link.revalidate_admission(request,CONFIG,M,bindings,scopes,claims,integration,OWNER,B)
    reread()
    assert requests==[('issue',100,CLAIM,OWNER),('integration',integration,OWNER)]
    candidate['head']['sha']='2'*40
    with pytest.raises(ValueError,match='candidate/source PR changed'): reread()
    candidate['head']['sha']=H;source['body']+='\nchanged linkage'
    with pytest.raises(ValueError,match='candidate/source PR changed'): reread()
    source['body']=pr(124,head=MAIN,base=B)['body'];item['body']='changed requirements'
    with pytest.raises(ValueError,match='Issue scope changed'): reread()
    item['body']=issue()['body']
    def lost(*a,**kw): raise ValueError('Reservation owner or exact claim changed')
    monkeypatch.setattr(link,'require_issue',lost)
    with pytest.raises(ValueError,match='claim changed'): reread()


def test_release_both_actual_promotion_checks_receive_native_selection():
    steps=yaml.safe_load((ROOT/'.github/workflows/release.yml').read_text())['jobs']['publish']['steps']
    checks=[s for s in steps if 'acl_publish_release.py --tag' in s.get('run','') and '--source-repo' in s.get('run','')]
    assert [s['name'] for s in checks]==['Verify promoted tag and its successful main CI','Recheck promotion before publication']
    assert all(s['env'].get(link.VARIABLE)=='${{ vars.TRACKER_NATIVE_WORKFLOW }}' for s in checks)


def test_real_git_clean_candidate_conflict_and_no_extra_commits(tmp_path):
    def git(*args):return subprocess.check_output(['git',*args],cwd=tmp_path,text=True,stderr=subprocess.PIPE).strip()
    git('init','-b','main');git('config','user.name','Fixture');git('config','user.email','fixture@example.invalid')
    (tmp_path/'common').write_text('base\n');git('add','.');git('commit','-m','base');base=git('rev-parse','HEAD')
    git('switch','-c','source');(tmp_path/'source').write_text('feature\n');git('add','.');git('commit','-m','source');source=git('rev-parse','HEAD')
    git('switch','main');(tmp_path/'other').write_text('different\n');git('add','.');git('commit','-m','main');current=git('rev-parse','HEAD')
    expected=link.clean_merge(current,source,root=tmp_path)
    git('merge','--no-ff','--no-edit','source');head=git('rev-parse','HEAD')
    assert expected==git('rev-parse','HEAD^{tree}')
    link.exact_composition(current,head,[source],root=tmp_path)
    (tmp_path/'extra').write_text('unreviewed');git('add','.');git('commit','-m','extra')
    with pytest.raises(ValueError,match='unrelated'):
        link.exact_composition(current,git('rev-parse','HEAD'),[source],root=tmp_path)
    git('switch','-c','left',base);(tmp_path/'common').write_text('left\n');git('commit','-am','left');left=git('rev-parse','HEAD')
    git('switch','-c','right',base);(tmp_path/'common').write_text('right\n');git('commit','-am','right');right=git('rev-parse','HEAD')
    with pytest.raises(ValueError,match='conflict'):
        link.clean_merge(left,right,root=tmp_path)


def test_combined_review_cannot_substitute_exact_final_ci(monkeypatch):
    context={'integrator':'Coordinator','issues':[101,102],'head_sha':H,'tree_sha':T,'base_sha':B}
    calls=[]
    monkeypatch.setattr(link,'integration_context',lambda *a,check_ci=False: calls.append(check_ci) or context)
    with pytest.raises(ValueError,match='independent review'):
        link.integration(None,CONFIG,M,123,[(1,10),(2,20)])
    record=dict(context,verdict='approved',reviewer='Other-agent',report='Actual combined review')
    monkeypatch.setattr(link,'comment',lambda *args:(record,'2026-12-31T12:00:00Z'))
    assert link.integration(None,CONFIG,M,123,[(1,10),(2,20)],30)['combined_review_comment']==30
    assert calls==[True,True]
    record['head_sha']=MAIN
    with pytest.raises(ValueError,match='stale'):
        link.integration(None,CONFIG,M,123,[(1,10),(2,20)],30)


def test_release_exact_current_admission_and_real_signed_fixed_scope(monkeypatch):
    result={'merge_sha':MAIN,'tree_sha':T,'delivery':'verified-stable-package','issues':[100],
            'merged_at':'2026-12-31T12:00:00Z','claim_sha':CLAIM}
    monkeypatch.setattr(release,'merged_context',lambda *args,**kwargs:result)
    monkeypatch.setattr(link,'require_integration',lambda *args,**kwargs:OWNER)
    monkeypatch.setattr(link,'ref',lambda *args:MAIN)
    monkeypatch.setattr(link,'frozen',lambda *args:None)
    monkeypatch.setattr(link.rules,'tree',lambda *args:T)
    ci={'id':5,'head_sha':MAIN,'head_branch':'main','path':'.github/workflows/ci.yml','event':'push','status':'completed','conclusion':'success'}
    auth=release.release_context(lambda _:ci,CONFIG,M,123,321,5)
    assert auth['tag']=='acl-release-2026-12-31.123'
    annotation='Native release: '+json.dumps(auth)
    assert release.verify_tag(lambda _:ci,CONFIG,M,auth['tag'],MAIN,annotation)==auth
    with pytest.raises(ValueError,match='differs'):
        release.verify_tag(lambda _:ci,CONFIG,M,auth['tag'],H,annotation)
    proof={'kind':'delivery-verification','result':'passed','merge_shas':[MAIN],'tree_sha':T,'target':link.rules.policy(CONFIG)['delivery_target'],
           'signature':'valid','fixed_issues':['ACL-1100'],'fixed_prs':{'ACL-1100':[123]},'release':{'repository':release.RELEASES,'tag':auth['tag'],'installer_sha256':'a'*64}}
    run={'id':6,'head_sha':MAIN,'head_branch':'main','path':'.github/workflows/verify-published-tag.yml','event':'workflow_dispatch','status':'completed','conclusion':'success','run_attempt':1}
    job={'id':7,'run_id':6,'head_sha':MAIN,'status':'completed','conclusion':'success'}
    monkeypatch.setattr(release,'verification_job',lambda *args:(job,1));monkeypatch.setattr(link,'frozen',lambda *args:None)
    def request(path):
        if path.endswith('/logs'):return 'native TRACKER_DELIVERY_RECEIPT '+json.dumps(proof)
        if path=='repos/'+release.RELEASES:return {'id':release.RELEASES_ID}
        if '/git/commits/' in path:return {'tree':{'sha':T}}
        if '/git/ref/tags/' in path:return {'ref':'refs/tags/'+auth['tag'],'object':{'type':'tag','sha':B}}
        if '/git/tags/' in path:return {'object':{'type':'commit','sha':MAIN}}
        return run
    assert release.published_evidence(request,CONFIG,M,123,321,6)['verify_job']==7
    proof['fixed_issues']=[];proof['fixed_prs']={}
    with pytest.raises(ValueError,match='every task'):
        release.published_evidence(request,CONFIG,M,123,321,6)
    proof['fixed_issues']=['ACL-1100'];proof['fixed_prs']={'ACL-1100':[123]};proof['signature']='unsigned'
    with pytest.raises(ValueError,match='signed'):
        release.published_evidence(request,CONFIG,M,123,321,6)


def test_native_delivery_evidence_uses_actual_manifest_not_requested_ids():
    req={'source':'native-published-tag','merge_sha':H,'tree_sha':T,'tag':'acl-release-fixture','target':'stable','issues':[100]}
    rep={'result':'passed','source_sha':H,'tree_sha':T,'update':{'result':'updated'},'recovery':{'result':'rolled_back'},'checks':['a','b','c','d','e'],
         'published':{'signature':{'status':'valid'},'repository':release.RELEASES,'release_url':'https://example.invalid/release',
                       'current':{'commit':H,'tag':req['tag'],'installer':{'sha256':'a'*64},'fixed':[{'issue':'ACL-1101','pull_requests':[123]}]}}}
    proof=evidence.evidence(req,rep,'https://example.invalid/run')
    assert proof['fixed_issues']==['ACL-1101'] and proof['fixed_prs']=={'ACL-1101':[123]}  # cannot fake requested ACL-1100
    rep['published']['signature']['status']='unsigned'
    with pytest.raises(ValueError,match='signature'):
        evidence.evidence(req,rep,'https://example.invalid/run')



def test_retained_delivery_uses_original_frozen_scope_and_actual_signed_pr(monkeypatch):
    n=100; item=issue(n,'merged'); scope=link.rules.task_scope(item,CONFIG)
    original={'policy':link.rules.fingerprint(CONFIG),'state':'pending','scope':scope,'scope_provenance':{'kind':'batch-member'},
              'sources':[{'pr':234,'merge_sha':H,'tree_sha':T}]}
    proof={'merge_shas':[MAIN],'fixed_prs':{'ACL-1100':[234]},'release':{'tag':'acl-release-fixture','installer_sha256':'a'*64}}
    monkeypatch.setattr(link,'contract',lambda *args:None);monkeypatch.setattr(link,'frozen',lambda *args:None)
    monkeypatch.setattr(link,'require_integration',lambda *args:OWNER);monkeypatch.setattr(link,'ref',lambda *args:MAIN)
    monkeypatch.setattr(link,'old_state',lambda *args:{'delivery_workflow':{'tasks':{'100':original}}})
    monkeypatch.setattr(link.rules,'completion_state',lambda *args:False)
    monkeypatch.setattr(release,'verification_proof',lambda *args:(proof,{'head_sha':MAIN},{'id':7}))
    remote=pr(234,head=H,base=B,body='Tracker issues: #100')
    remote.update(state='closed',merged=True,merge_commit_sha=H)
    def request(path):
        if path.endswith('/issues/100'):return item
        if path.endswith('/pulls/234'):return remote
        if '/git/commits/' in path:return {'tree':{'sha':T}}
        if '/compare/' in path:return {'status':'ahead'}
        raise AssertionError(path)
    result=release.retained_delivery(request,CONFIG,M,[100],CLAIM,6)
    assert result[0]['issue']==100 and result[0]['prior_sources'][0]['pr']==234 and result[0]['retained_state']==M['tracker_state']
    proof['fixed_prs']['ACL-1100']=[]
    with pytest.raises(ValueError,match='original admitted source PR'):
        release.retained_delivery(request,CONFIG,M,[100],CLAIM,6)
    proof['fixed_prs']['ACL-1100']=[234];item['body']='Different current scope'
    with pytest.raises(ValueError,match='accepted scope'):
        release.retained_delivery(request,CONFIG,M,[100],CLAIM,6)


def test_native_workflow_dormant_legacy_writer_no_change(monkeypatch):
    import sys
    monkeypatch.delenv(link.VARIABLE,raising=False)
    monkeypatch.setattr(sys,'argv',['acl_native_link.py','--pr','123'])
    # The actual workflow executes a script, so its sibling imports resolve.
    monkeypatch.syspath_prepend(str(ROOT/'scripts'))
    from scripts import acl_pr_check
    called=[]; monkeypatch.setattr(acl_pr_check,'check',lambda req,n:called.append(n) or {'verified':True})
    link.main(); assert called==[123]
    legacy=yaml.safe_load((ROOT/'.github/workflows/complete-delivery.yml').read_text())['jobs']
    assert all("vars.TRACKER_NATIVE_WORKFLOW == ''" in legacy[key]['if'] for key in ('resolve','resume-receipt'))
    for workflow in ('tracker-link','ci','windows-installer','release','verify-published-tag'):
        assert '${{ vars.TRACKER_NATIVE_WORKFLOW }}' in (ROOT/f'.github/workflows/{workflow}.yml').read_text()


def test_direct_product_candidate_demands_full_ci_in_native_mode(monkeypatch):
    from scripts import acl_ci_scope as scope
    monkeypatch.setattr(scope,'process_context',lambda *args,**kwargs:None)
    monkeypatch.setattr(scope,'batch_context',lambda *args:'source')
    monkeypatch.setenv(link.VARIABLE,json.dumps(M))
    event={'pull_request':pr(body='Tracker issues: #100\nNative route: direct')}
    result=scope.select(ROOT,'pull_request',event,workflow='ci.yml')
    assert result['windows'] and result['linux'] and result['python']==list(scope.reuse.FULL_PYTHON_VERSIONS)
    result=scope.select(ROOT,'pull_request',event,workflow='windows-installer.yml')
    assert result['windows']


def test_two_actual_native_merges_and_cumulative_release_without_old_claim(monkeypatch):
    first='1'*40; second='2'*40; last='3'*40; other='4'*40
    p1=pr(123,head=H,base=B,body=f'Tracker issues: #100\nNative integration claim: {CLAIM}')
    p2=pr(124,head=other,base=first,body=f'Tracker issues: #101\nNative integration claim: {CLAIM}')
    p1.update(state='closed',merged=True,merge_commit_sha=first,merged_at='2027-01-01T10:00:00Z')
    p2.update(state='closed',merged=True,merge_commit_sha=second,merged_at='2027-01-01T11:00:00Z')
    items={100:issue(100,'merged'),101:issue(101,'merged')}
    prs={123:p1,124:p2}; merges={first:[B,H],second:[first,other]}
    admissions={p['number']:{'kind':'integration','pr':p['number'],'head_sha':p['head']['sha'],'base_sha':p['base']['sha'],
              'tree_sha':T,'claim_sha':CLAIM,'integrator':'Coordinator','integrator_session':'session',
              'issues':[n],'delivery':'verified-stable-package','issue_scopes':{str(n):link.rules.task_scope(items[n],CONFIG)}} for n,p in zip(items,prs.values())}
    monkeypatch.setattr(link,'contract',lambda *args:None)
    monkeypatch.setattr(link,'frozen',lambda *args:None)
    monkeypatch.setattr(link,'ref',lambda *args:last)
    monkeypatch.setattr(link.rules,'tree',lambda *args:T)
    monkeypatch.setattr(link,'comment',lambda req,n,c,kind:(admissions[n],'2027-01-01T09:00:00Z'))
    # Old integration reservation has been released. Only the new package
    # owner may authorize the exact latest candidate.
    new_claim='9'*40; checked=[]
    def require(_,sha,*args,**kwargs):
        assert sha==new_claim
        checked.append(sha)
    monkeypatch.setattr(link,'require_integration',require)
    pairs={(first,second),(first,last),(second,last)}
    ci={'id':5,'head_sha':last,'head_branch':'main','path':'.github/workflows/ci.yml','event':'push','status':'completed','conclusion':'success'}
    def request(path):
        if '/pulls/' in path:return prs[int(path.split('/')[-1])]
        if '/issues/' in path:return items[int(path.split('/')[-1])]
        if '/git/commits/' in path:return {'parents':[{'sha':p} for p in merges[path.split('/')[-1]]]}
        if '/compare/' in path:return {'status':'ahead' if tuple(path.split('/')[-1].split('...')) in pairs else 'diverged'}
        if '/actions/runs/' in path:return ci
        raise AssertionError(path)
    r1=release.merged_context(request,CONFIG,M,123,321)
    r2=release.merged_context(request,CONFIG,M,124,322)
    assert r1['merge_sha']==first and r2['merge_sha']==second and checked==[]
    auth=release.release_context(request,CONFIG,M,124,322,5,new_claim)
    assert auth['merge_sha']==last and auth['claim_sha']==new_claim and checked==[new_claim,new_claim]
    assert release.verify_tag(request,CONFIG,M,auth['tag'],last,'Native release: '+json.dumps(auth))==auth
    proof={'merge_shas':[last],'tree_sha':T,'fixed_prs':{'ACL-1100':[123],'ACL-1101':[124]},'release':{'tag':auth['tag'],'installer_sha256':'5'*64}}
    monkeypatch.setattr(release,'verification_proof',lambda *args:(proof,{'head_sha':last},{'id':8}))
    assert release.published_evidence(request,CONFIG,M,123,321,7)['release_source_sha']==last
    assert release.published_evidence(request,CONFIG,M,124,322,7)['release_source_sha']==last
    proof['fixed_prs']['ACL-1100']=[124]
    with pytest.raises(ValueError,match='every task'):
        release.published_evidence(request,CONFIG,M,123,321,7)
    proof['fixed_prs']['ACL-1100']=[123]
    pairs.remove((first,last))
    with pytest.raises(ValueError,match='not retained'):
        release.published_evidence(request,CONFIG,M,123,321,7)
    pairs.add((first,last));items[100]['body']='Changed scope'
    with pytest.raises(ValueError,match='requirements changed'):
        release.merged_context(request,CONFIG,M,123,321)
    items[100]['body']=issue()['body'];merges[first]=[B,other]
    with pytest.raises(ValueError,match='differs'):
        release.merged_context(request,CONFIG,M,123,321)


def test_explicit_native_source_dependencies_do_not_weaken_runtime_needs(monkeypatch):
    target=issue(100,'merged'); dependent=issue(101,'approved')
    dependent['body']='requires-source: ACL-1100'
    def request(path):
        assert path.endswith('/issues/100')
        return target
    seen=[]
    monkeypatch.setattr(link,'recorded_source',lambda *args:seen.append('native') or True)
    link.dependencies(request,CONFIG,M,{101:dependent})
    assert seen==['native']
    dependent['body']+='\nneeds: ACL-1100'
    with pytest.raises(ValueError,match='not delivered'):
        link.dependencies(request,CONFIG,M,{101:dependent})
    dependent['body']='requires-source: ACL-1100';target['labels'][0]['name']='status:approved'
    with pytest.raises(ValueError,match='incorrect'):
        link.dependencies(request,CONFIG,M,{101:dependent})
    target['labels'][0]['name']='status:merged';target['labels'].append({'name':'flag:paused'})
    with pytest.raises(ValueError,match='blocked'):
        link.dependencies(request,CONFIG,M,{101:dependent})
    target['labels'].pop();seen.clear()
    monkeypatch.setattr(link,'recorded_source',lambda *args:False)
    monkeypatch.setattr(link,'old_state',lambda *args:{'frozen':True})
    monkeypatch.setattr(link,'retained_source',lambda _,c,m,n,i,old:seen.append((n,old)))
    link.dependencies(request,CONFIG,M,{101:dependent})
    assert seen==[(100,{'frozen':True})]
    assert link.native_source_refs('requires-source: ACL-1100',CONFIG)==[100]
    assert link.native_source_refs(' - requires-source: ACL-1100\n* Requires-Source: ACL-1101',CONFIG)==[100,101]
    for malformed in ('requires-source: ACL-1100, ACL-1101','- requires-source ACL-1100','requires-source: #100'):
        with pytest.raises(ValueError,match='one local'):
            link.native_source_refs(malformed,CONFIG)


def test_source_receipt_is_actual_unedited_admission_and_retained_pr_ancestry(monkeypatch):
    n=100;target=issue(n,'merged');scope=link.rules.task_scope(target,CONFIG)
    merged={'pr':123,'issues':[n],'admission_comment':321,'merge_sha':H}
    comment={'id':456,'issue_url':'https://api.github.com/'+link.API+'/issues/100',
             'author_association':'OWNER','created_at':'2027-01-01T10:00:00Z','updated_at':'2027-01-01T10:00:00Z',
             'body':'Native merged: '+json.dumps(merged)}
    monkeypatch.setattr(release,'merged_context',lambda *args,**kwargs:merged)
    old={'delivery_workflow':{'tasks':{'100':{'state':'pending','policy':link.rules.fingerprint(CONFIG),
              'scope_provenance':{'kind':'batch-member'},'scope':scope,'sources':[{'pr':234,'merge_sha':H,'tree_sha':T}]}}}}
    retained=pr(234,head=H,base=B,body='Tracker issues: #100');retained.update(state='closed',merged=True,merge_commit_sha=H)
    monkeypatch.setattr(link.rules,'completion_assessment',lambda *args,**kw:{'admitted':True,'delivery_required':True,'complete':False})
    monkeypatch.setattr(link.rules,'completion_state',lambda *args:False)
    monkeypatch.setattr(link.rules,'tree',lambda *args:T);monkeypatch.setattr(link,'ref',lambda *args:MAIN);monkeypatch.setattr(link,'frozen',lambda *args:None)
    comparison={'status':'ahead'}
    def request(path):
        if '/issues/100/comments?' in path:return [comment]
        if path.endswith('/comments/456'):return comment
        if path.endswith('/pulls/234'):return retained
        if '/compare/' in path:return comparison
        raise AssertionError(path)
    assert link.recorded_source(request,CONFIG,M,n)
    comment['updated_at']='2027-01-01T10:01:00Z'
    with pytest.raises(ValueError,match='unedited'):
        link.recorded_source(request,CONFIG,M,n)
    comment['updated_at']=comment['created_at'];comment['body']='Native merged: '+json.dumps(dict(merged,pr=124))
    with pytest.raises(ValueError,match='differs'):
        link.recorded_source(request,CONFIG,M,n)
    link.retained_source(request,CONFIG,M,n,target,old)
    comparison['status']='diverged'
    with pytest.raises(ValueError,match='not integrated'):
        link.retained_source(request,CONFIG,M,n,target,old)


def test_source_receipt_canonical_pointer(monkeypatch):
    n=100
    merged={'pr':123,'issues':[n],'admission_comment':321,'merge_sha':H}
    url='https://github.com/'+link.REPO+'/pull/123#issuecomment-456'
    def trusted(number,ident,body):
        return {'id':ident,'issue_url':'https://api.github.com/'+link.API+f'/issues/{number}',
                'author_association':'OWNER','created_at':'2027-01-01T10:00:00Z','updated_at':'2027-01-01T10:00:00Z','body':body}
    canonical=trusted(123,456,'Native merged: '+json.dumps(merged))
    pointer=trusted(n,789,f'Merged to main in PR 123 as {H}. Verified result: {url} . Stays open with `status:merged` until an application release contains it.')
    repeated=trusted(n,790,'Native merged: '+url)
    rows=[pointer,repeated]
    actual=[];reads=[]
    def merged_context(*args,**kwargs):
        actual.append((args,kwargs));return merged
    monkeypatch.setattr(release,'merged_context',merged_context)
    def request(path):
        if '/issues/100/comments?' in path:return rows
        for row in [canonical,*rows]:
            if path.endswith('/comments/'+str(row['id'])):
                reads.append(row['id']);return row
        raise AssertionError(path)
    assert link.recorded_source(request,CONFIG,M,n)
    assert reads.count(456)==1 and actual[-1][1]=={'issues':[n]}
    original=pointer.copy()
    for key,value,match in [
        ('body',original['body'].replace(link.REPO,'other/repo'),'pointer'),
        ('body',original['body'].replace('PR 123','PR 124'),'differs'),
        ('body',original['body'].replace(H,B),'differs'),
        ('author_association','NONE','unedited'),
        ('updated_at','2027-01-01T10:01:00Z','unedited'),
    ]:
        pointer.update(original);pointer[key]=value
        with pytest.raises(ValueError,match=match):link.recorded_source(request,CONFIG,M,n)
    pointer.update(original)
    for key,value in [('issue_url','https://api.github.com/'+link.API+'/issues/124'),('author_association','NONE'),('updated_at','2027-01-01T10:01:00Z')]:
        prior=canonical[key];canonical[key]=value
        with pytest.raises(ValueError,match='unedited'):link.recorded_source(request,CONFIG,M,n)
        canonical[key]=prior
    repeated['body']='Native merged: '+json.dumps(dict(merged,admission_comment=999))
    with pytest.raises(ValueError,match='conflicting'):link.recorded_source(request,CONFIG,M,n)
    rows.pop();canonical['body']='Native merged: '+json.dumps(dict(merged,issues=[101]))
    with pytest.raises(ValueError,match='differs'):link.recorded_source(request,CONFIG,M,n)


def test_exact_historical_verification_transfer(monkeypatch):
    import hashlib
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from src.web import release_signing as signing
    r=release
    original={'kind':'delivery-verification','result':'passed','target':link.rules.policy(CONFIG)['delivery_target'],
              'merge_shas':[r.HISTORICAL_SOURCE], 'release':{'tag':r.HISTORICAL_TAG,'repository':r.PREVIOUS_RELEASES,
              'installer_sha256':r.HISTORICAL_INSTALLER[3]}}
    digest=lambda b:hashlib.sha256(b).hexdigest()
    monkeypatch.setattr(r,'HISTORICAL_RECEIPT_HASH',digest(json.dumps(original,sort_keys=True,separators=(',',':'),ensure_ascii=False).encode()))
    manifest={'tag':r.HISTORICAL_TAG,'commit':r.HISTORICAL_SOURCE,'previous_tag':r.HISTORICAL_PREVIOUS_TAG,
              'previous_release':{'tag':r.HISTORICAL_PREVIOUS_TAG,'release_id':r.HISTORICAL_PREVIOUS,'repository':r.PREVIOUS_RELEASES},
              'installer':dict(zip(('name','id','size','sha256'),r.HISTORICAL_INSTALLER)),
              'fixed':[{'issue':'ACL-1100','pull_requests':[123]}]}
    key=Ed25519PrivateKey.generate(); key_id,pub=signing.pinned_entry(key)
    monkeypatch.setattr(signing,'PINNED_PUBLIC_KEYS',{key_id:pub})
    def assets(manifest, *, valid_signature=True):
        raw=json.dumps(manifest).encode(); sig=signing.sign_manifest(raw,key if valid_signature else Ed25519PrivateKey.generate())
        monkeypatch.setattr(r,'HISTORICAL_MANIFEST',('release.json',1,len(raw),digest(raw)))
        monkeypatch.setattr(r,'HISTORICAL_SIGNATURE',('release.json.sig',2,len(sig),digest(sig)))
        return raw,sig,[dict(name=a[0],id=a[1],size=a[2],digest='sha256:'+a[3]) for a in (r.HISTORICAL_MANIFEST,r.HISTORICAL_SIGNATURE,r.HISTORICAL_INSTALLER)]
    raw,sig,metadata=assets(manifest)
    run={'id':r.HISTORICAL_RUN,'head_sha':r.HISTORICAL_SOURCE,'head_branch':'main','path':'.github/workflows/complete-delivery.yml','event':'workflow_run','status':'completed','conclusion':'success','repository':{'id':link.REPO_ID},'head_repository':{'id':link.REPO_ID},'run_attempt':1}
    job={'id':r.HISTORICAL_JOB,'run_id':r.HISTORICAL_RUN,'head_sha':r.HISTORICAL_SOURCE,'status':'completed','conclusion':'success'}
    monkeypatch.setattr(r,'verification_job',lambda *args:(job,1))
    root='repos/'+r.RELEASES
    evidence_rows={link.API+f'/actions/runs/{r.HISTORICAL_RUN}':run,
                  link.API+f'/actions/jobs/{r.HISTORICAL_JOB}/logs':'prefix TRACKER_DELIVERY_RECEIPT '+json.dumps(original),
                  root+f'/releases/{r.HISTORICAL_RELEASE}':{'id':r.HISTORICAL_RELEASE,'tag_name':r.HISTORICAL_TAG,'draft':False,'prerelease':False,'assets':metadata},
                  root+f'/releases/{r.HISTORICAL_PREVIOUS}':{'id':r.HISTORICAL_PREVIOUS,'tag_name':r.HISTORICAL_PREVIOUS_TAG,'draft':False,'prerelease':False},
                  root+'/releases/assets/1':raw,root+'/releases/assets/2':sig,
                  link.API+'/git/ref/tags/'+r.HISTORICAL_TAG:{'ref':'refs/tags/'+r.HISTORICAL_TAG,'object':{'type':'tag','sha':r.HISTORICAL_TAG_OBJECT}},
                  link.API+'/git/tags/'+r.HISTORICAL_TAG_OBJECT:{'object':{'type':'commit','sha':r.HISTORICAL_SOURCE}},
                  'repos/'+link.REPO:{'id':link.REPO_ID},'repos/'+r.github_repos.PREVIOUS_SOURCES[0]:{'id':link.REPO_ID},
                  'repos/'+r.RELEASES:{'id':r.RELEASES_ID},'repos/'+r.PREVIOUS_RELEASES:{'id':r.RELEASES_ID}}
    monkeypatch.setattr(link.rules,'tree',lambda *args:r.HISTORICAL_TREE)
    check=lambda:r.historical_verification_proof(evidence_rows.__getitem__,CONFIG,r.HISTORICAL_RUN)
    proof,_,_=check();assert proof['fixed_prs']=={'ACL-1100':[123]} and proof['signature']=='valid'
    with pytest.raises(ValueError,match='recorded original'):
        r.historical_verification_proof(evidence_rows.__getitem__,CONFIG,42)
    for path,bad in [
        ('repos/'+r.PREVIOUS_RELEASES,{'id':9}),
        (root+f'/releases/{r.HISTORICAL_RELEASE}',{'id':9}),
        (root+f'/releases/{r.HISTORICAL_PREVIOUS}',{'id':9}),
        (root+'/releases/assets/1',b'changed'),
        (link.API+'/git/tags/'+r.HISTORICAL_TAG_OBJECT,{'object':{'type':'commit','sha':MAIN}}),
        (link.API+f'/actions/jobs/{r.HISTORICAL_JOB}/logs','prefix TRACKER_DELIVERY_RECEIPT '+json.dumps(dict(original,result='failed'))),
    ]:
        saved=evidence_rows[path];evidence_rows[path]=bad
        with pytest.raises(ValueError):check()
        evidence_rows[path]=saved
    job['conclusion']='failure'
    with pytest.raises(ValueError,match='did not pass'):check()
    job['conclusion']='success'
    raw,sig,metadata=assets(manifest,valid_signature=False)
    evidence_rows.update({root+'/releases/assets/1':raw,root+'/releases/assets/2':sig})
    evidence_rows[root+f'/releases/{r.HISTORICAL_RELEASE}']['assets']=metadata
    with pytest.raises(ValueError,match='signature is invalid'):check()
