#!/usr/bin/env python3
"""Read-only native ACL integration/release evidence; reuse stable installer workflows."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

# Import sibling script normally from an executable entry point and package tests.
if __package__:
    from . import acl_native_link as link
else:
    import acl_native_link as link

from tracker_delivery_receipt import verification_job

from src import github_repos

RELEASES = github_repos.RELEASES
RELEASES_ID = 1382929129
# The single recorded transfer alias, not arbitrary release owners.
PREVIOUS_RELEASES = github_repos.PREVIOUS_SOURCES[0].split('/')[0] + '/' + RELEASES.rsplit('/',1)[1]


def included(request, older, newer):
    """Trust actual source ancestry, not a phase label or a guessed tag."""
    return older == newer or request(link.API+'/compare/'+older+'...'+newer).get('status') == 'ahead'


def merged_context(request, config, manifest, number, admission_comment, *, issues=None):
    link.contract(config,request); link.frozen(request,manifest)
    pr=link.pr_row(request,number,merged=True)
    result,created=link.comment(request,number,admission_comment,'integration')
    sha=pr.get('merge_commit_sha','')
    link.need(link.rules.SHA.fullmatch(sha) and isinstance(pr.get('merged_at'),str) and created<=pr['merged_at'],
              'An actual immutable pre-merge admission is required')
    parents=request(link.API+'/git/commits/'+sha).get('parents',[])
    link.need(len(parents)==2 and [p.get('sha') for p in parents]==[result.get('base_sha'),result.get('head_sha')]
              and link.rules.tree(request,link.API,sha)==result.get('tree_sha')
              and result.get('kind')=='integration' and result.get('pr')==number
              and result.get('head_sha')==pr['head']['sha'] and result.get('delivery') in ('process-only','verified-stable-package'),
              'Actual main merge differs from the admitted base/head/tree; retain unfinished')
    numbers=link.links.linked_numbers(pr.get('body'),config)
    link.need(numbers==result.get('issues') and not set(numbers)&set(manifest['historical_issues']), 'Actual integration scope changed')
    claim=link.marker(pr,'Native integration claim','[a-f0-9]{40}')
    link.need(claim==result.get('claim_sha'),'Actual integration reservation changed')
    # The immutable admission established ownership before source integration.
    # A subsequent source merge must not require recreating that released claim.
    # The normal explicit CAS owner release remains unchanged.
    scopes=result.get('issue_scopes')
    link.need(isinstance(scopes,dict) and set(scopes)=={str(n) for n in numbers}, 'Actual integration scope changed')
    selected=numbers if issues is None else issues
    link.need(bool(selected) and len(set(selected))==len(selected) and set(selected)<=set(numbers),
              'Requested task is not part of this admitted integration')
    items={n:link.issue(request,config,n,phases={'approved','merged'})[0] for n in selected}
    link.need(all(link.rules.scope_matches(item,scopes[str(n)],config) for n,item in items.items()),
              'Accepted Issue requirements changed after independent review')
    link.need(included(request,sha,link.ref(request,'main')), 'Admitted source merge is not retained in actual main')
    link.frozen(request,manifest)
    return dict(result,merge_sha=sha,admission_comment=admission_comment,merged_at=pr['merged_at'])


def release_context(request,config,manifest,number,admission_comment,ci_run,claim_sha=None):
    result=merged_context(request,config,manifest,number,admission_comment)
    link.need(result['delivery']=='verified-stable-package','Process-only completion does not publish an ACL package')
    # Reacquire the one existing integration reservation only for publication.
    # It protects this exact current main/tag, not previously merged source PRs.
    claim_sha=claim_sha or result['claim_sha']
    link.require_integration(request,claim_sha)
    current=link.ref(request,'main')
    link.need(included(request,result['merge_sha'],current),'Selected admitted source is not on the release candidate')
    run=request(link.API+f'/actions/runs/{ci_run}')
    link.need(run.get('id')==ci_run and run.get('head_sha')==current and run.get('head_branch')=='main'
              and run.get('path')=='.github/workflows/ci.yml' and run.get('event') in ('push','workflow_dispatch')
              and run.get('status')=='completed' and run.get('conclusion')=='success', 'Exact current main native CI has not passed')
    day=result['merged_at'][:10]
    link.need(re.fullmatch(r'\d{4}-\d{2}-\d{2}',day), 'Invalid actual merge date')
    tree=link.rules.tree(request,link.API,current)
    link.require_integration(request,claim_sha)
    link.need(link.ref(request,'main')==current,'Release candidate moved before authorization')
    link.frozen(request,manifest)
    return dict(pr=number,admission_comment=admission_comment,ci_run=ci_run,merge_sha=current,tree_sha=tree,
                issues=result['issues'],claim_sha=claim_sha,tag=f'acl-release-{day}.{number}')


def verify_tag(request,config,manifest,tag,sha,annotation):
    rows=re.findall(r'^Native release: (.+)$',annotation,re.M)
    link.need(len(rows)==1,'Native publication requires an exact integration authorization in the immutable tag')
    value=json.loads(rows[0],object_pairs_hook=link.unique_object)
    link.need(isinstance(value,dict) and set(value)=={'pr','admission_comment','ci_run','merge_sha','tree_sha','issues','claim_sha','tag'}
              and all(type(value[k]) is int and value[k]>0 for k in ('pr','admission_comment','ci_run')),
              'Malformed native release authorization')
    expected=release_context(request,config,manifest,value['pr'],value['admission_comment'],value['ci_run'],value['claim_sha'])
    link.need(value==expected and value['tag']==tag and value['merge_sha']==sha, 'Release tag differs from exact current admitted package')
    return expected


def verification_proof(request,config,run_id):
    """Use actual trusted main workflow + unique successful native job log."""
    run=request(link.API+f'/actions/runs/{run_id}')
    link.need(run.get('id')==run_id and run.get('head_branch')=='main'
              and link.rules.SHA.fullmatch(run.get('head_sha',''))
              and run.get('path')=='.github/workflows/verify-published-tag.yml' and run.get('event')=='workflow_dispatch'
              and run.get('status')=='completed' and run.get('conclusion')=='success', 'Exact native published-package verification has not passed')
    job,_=verification_job(request,link.REPO,run_id,'Verify published Windows package',run.get('run_attempt'))
    link.need(job.get('run_id')==run_id and job.get('head_sha')==run['head_sha']
              and job.get('status')=='completed' and job.get('conclusion')=='success', 'Exact native Windows verification job has not passed')
    log=request(link.API+f'/actions/jobs/{job["id"]}/logs')
    link.need(isinstance(log,str) and len(log.encode())<=8*1024*1024,'Native verification log unavailable')
    rows=[]
    for line in log.splitlines():
        if 'TRACKER_DELIVERY_RECEIPT ' in line:
            try:
                rows.append(json.loads(line.split('TRACKER_DELIVERY_RECEIPT ',1)[1],object_pairs_hook=link.unique_object))
            except (ValueError,TypeError):
                pass
    link.need(len(rows)==1 and isinstance(rows[0],dict),'Unique actual successful native acceptance report required')
    proof=rows[0]; published=proof.get('release',{}); shas=proof.get('merge_shas',[])
    link.need(proof.get('kind')=='delivery-verification' and proof.get('result')=='passed'
              and len(shas)==1 and link.rules.SHA.fullmatch(shas[0]) and link.rules.SHA.fullmatch(proof.get('tree_sha',''))
              and proof.get('target')==link.rules.policy(config)['delivery_target'] and proof.get('signature')=='valid'
              and isinstance(proof.get('fixed_prs'),dict) and set(proof.get('fixed_issues',[]))==set(proof['fixed_prs'])
              and all(isinstance(v,list) and all(type(n) is int and n>0 for n in v) for v in proof['fixed_prs'].values())
              and published.get('repository') in (RELEASES,PREVIOUS_RELEASES) and re.fullmatch(r'acl-release-[0-9A-Za-z][0-9A-Za-z._-]{0,63}',published.get('tag',''))
              and re.fullmatch(r'[a-f0-9]{64}',published.get('installer_sha256','')),
              'Actual signed release/acceptance is missing its exact native proof')
    link.need(request('repos/'+published['repository']).get('id')==RELEASES_ID, 'Published release repository identity differs')
    link.need(link.rules.tree(request,link.API,shas[0])==proof['tree_sha'], 'Actual published commit/tree differs')
    tag=request(link.API+'/git/ref/tags/'+published['tag'])
    obj=tag.get('object') or {}
    link.need(tag.get('ref')=='refs/tags/'+published['tag'] and obj.get('type')=='tag' and link.rules.SHA.fullmatch(obj.get('sha','')),
              'Actual immutable source release tag missing')
    tagged=request(link.API+'/git/tags/'+obj['sha'])
    link.need((tagged.get('object') or {}).get('type')=='commit' and (tagged.get('object') or {}).get('sha')==shas[0],
              'Actual immutable source release tag points elsewhere')
    return proof,run,job


# Narrow historical reconciliation: the original, successful Dec26 verifier
# predates native fixed_prs evidence and the approved repository transfer.
# These observed immutable identifiers only admit that already published package.
HISTORICAL_RUN = 52012117442
HISTORICAL_JOB = 160822789413
HISTORICAL_SOURCE = '3f27e6869416afeb773b33a15516afb2bc97e2f6'
HISTORICAL_TREE = 'b64d97086203cc18ab67062528c3ea2b50e7961b'
HISTORICAL_TAG = 'acl-release-2026-12-26.2550'
HISTORICAL_TAG_OBJECT = '8fb5c384ba92e461566982d2e02e1149b5391393'
HISTORICAL_RELEASE = 498896843
HISTORICAL_PREVIOUS = 489844863
HISTORICAL_PREVIOUS_TAG = 'acl-release-2026-12-20.2428'
HISTORICAL_RECEIPT_HASH = '3d8512caec986f01799205b55469250551f2f8f8ffa39c34d494af36de41a83e'
HISTORICAL_INSTALLER = ('Adopy-Campaign-Launcher-Setup-2026-12-26.2550.exe',948813079,101673198,'74c8df4e612d69304ea1717fbe15d0d63ae5476f83f3b1814f245e5d7589a9ce')
HISTORICAL_MANIFEST = ('release.json',948813081,6597,'aebbf846c42946376e6b5a06d7bcd63a4551a1506b2438bda16ed354fc33bd84')
HISTORICAL_SIGNATURE = ('release.json.sig',948813075,177,'f9ade41aa11095221b60cec104c5d9b479f819c3bb924fad1fb2270e34f27242')


def historical_verification_proof(request,config,run_id):
    """Reconcile the exact original official Windows proof; never synthesize a log."""
    from src.web import release_signing
    link.need(run_id==HISTORICAL_RUN,'Only the recorded original historical verifier is supported')
    run=request(link.API+f'/actions/runs/{run_id}')
    link.need(run.get('id')==run_id and run.get('head_sha')==HISTORICAL_SOURCE
              and run.get('head_branch')=='main' and run.get('path')=='.github/workflows/complete-delivery.yml'
              and run.get('event')=='workflow_run' and run.get('status')=='completed' and run.get('conclusion')=='success'
              and (run.get('repository') or {}).get('id')==link.REPO_ID
              and (run.get('head_repository') or {}).get('id')==link.REPO_ID,
              'Original authorized historical verifier identity differs')
    job,_=verification_job(request,link.REPO,run_id,'Verify published Windows package',run.get('run_attempt'))
    link.need(job.get('id')==HISTORICAL_JOB and job.get('run_id')==run_id and job.get('head_sha')==HISTORICAL_SOURCE
              and job.get('status')=='completed' and job.get('conclusion')=='success',
              'Original exact historical Windows verification did not pass')
    log=request(link.API+f'/actions/jobs/{HISTORICAL_JOB}/logs')
    link.need(isinstance(log,str) and len(log.encode())<=8*1024*1024,'Original historical verifier log unavailable')
    rows=[json.loads(line.split('TRACKER_DELIVERY_RECEIPT ',1)[1],object_pairs_hook=link.unique_object)
          for line in log.splitlines() if 'TRACKER_DELIVERY_RECEIPT ' in line]
    link.need(len(rows)==1 and isinstance(rows[0],dict),'Unique original historical receipt required')
    original=rows[0]; published=original.get('release') or {}
    link.need(hashlib.sha256(json.dumps(original,sort_keys=True,separators=(',',':'),ensure_ascii=False).encode()).hexdigest()==HISTORICAL_RECEIPT_HASH
              and original.get('target')==link.rules.policy(config)['delivery_target']
              and original.get('merge_shas')==[HISTORICAL_SOURCE] and published.get('tag')==HISTORICAL_TAG
              and published.get('repository')==PREVIOUS_RELEASES and published.get('installer_sha256')==HISTORICAL_INSTALLER[3],
              'Original historical receipt differs from the verified package')
    for repo,ident in ((link.REPO,link.REPO_ID),(github_repos.PREVIOUS_SOURCES[0],link.REPO_ID),
                       (RELEASES,RELEASES_ID),(PREVIOUS_RELEASES,RELEASES_ID)):
        link.need(request('repos/'+repo).get('id')==ident,'Transferred repository identity differs')
    root='repos/'+RELEASES
    release=request(root+f'/releases/{HISTORICAL_RELEASE}')
    previous=request(root+f'/releases/{HISTORICAL_PREVIOUS}')
    for row,ident,tag in ((release,HISTORICAL_RELEASE,HISTORICAL_TAG),(previous,HISTORICAL_PREVIOUS,HISTORICAL_PREVIOUS_TAG)):
        link.need(row.get('id')==ident and row.get('tag_name')==tag and row.get('draft') is False
                  and row.get('prerelease') is False,'Original stable release identity differs')
    def asset(spec, download=False):
        name,ident,size,digest=spec
        rows=[a for a in release.get('assets',[]) if a.get('name')==name or a.get('id')==ident]
        link.need(len(rows)==1 and rows[0].get('name')==name and rows[0].get('id')==ident
                  and rows[0].get('size')==size and rows[0].get('digest')=='sha256:'+digest,
                  'Original published asset identity differs: '+name)
        if download:
            raw=request(root+f'/releases/assets/{ident}')
            link.need(isinstance(raw,bytes) and len(raw)==size and hashlib.sha256(raw).hexdigest()==digest,
                      'Original signed release asset bytes differ: '+name)
            return raw
    asset(HISTORICAL_INSTALLER)
    raw=asset(HISTORICAL_MANIFEST,True); signature=asset(HISTORICAL_SIGNATURE,True)
    link.need(release_signing.verify_manifest(raw,signature).valid,'Original published manifest signature is invalid')
    manifest=json.loads(raw,object_pairs_hook=link.unique_object)
    installer=manifest.get('installer') or {}; baseline=manifest.get('previous_release') or {}
    link.need(manifest.get('tag')==HISTORICAL_TAG and manifest.get('commit')==HISTORICAL_SOURCE
              and manifest.get('previous_tag')==HISTORICAL_PREVIOUS_TAG and baseline.get('tag')==HISTORICAL_PREVIOUS_TAG
              and baseline.get('repository')==PREVIOUS_RELEASES and baseline.get('release_id')==HISTORICAL_PREVIOUS
              and installer.get('name')==HISTORICAL_INSTALLER[0] and installer.get('size')==HISTORICAL_INSTALLER[2]
              and installer.get('sha256')==HISTORICAL_INSTALLER[3], 'Original signed manifest package binding differs')
    link.need(link.rules.tree(request,link.API,HISTORICAL_SOURCE)==HISTORICAL_TREE,'Original package source tree differs')
    tag=request(link.API+'/git/ref/tags/'+HISTORICAL_TAG)
    link.need(tag.get('ref')=='refs/tags/'+HISTORICAL_TAG and (tag.get('object') or {}).get('type')=='tag' and (tag.get('object') or {}).get('sha')==HISTORICAL_TAG_OBJECT,
              'Original immutable release source tag differs')
    tagged=request(link.API+'/git/tags/'+HISTORICAL_TAG_OBJECT).get('object') or {}
    link.need(tagged.get('type')=='commit' and tagged.get('sha')==HISTORICAL_SOURCE,'Original source tag points elsewhere')
    fixed={}
    for item in manifest.get('fixed',[]):
        issue=item.get('issue'); prs=item.get('pull_requests')
        link.need(isinstance(issue,str) and re.fullmatch(r'ACL-[0-9]+[a-z]?',issue) and issue not in fixed
                  and isinstance(prs,list) and prs and all(type(n) is int and n>0 for n in prs),
                  'Original signed manifest fixed Issue/PR mapping is malformed')
        fixed[issue]=prs
    link.need(bool(fixed),'Original signed manifest has no fixed Issues')
    # The old job receipt stays intact. The extra validated mapping comes from
    # the exact independently signature-verified manifest, not from its old log.
    return dict(original,tree_sha=HISTORICAL_TREE,signature='valid',fixed_issues=sorted(fixed),fixed_prs=fixed),run,job


def issue_id(config,n):
    p=config['project']
    return p.get('legacy_task_ids',{}).get(str(n),f'ACL-{n+p["id_offset"]}')


def published_evidence(request,config,manifest,number,admission_comment,run_id,*,issues=None):
    result=merged_context(request,config,manifest,number,admission_comment,issues=issues)
    link.need(result['delivery']=='verified-stable-package','Package verification is not required for instruction-only work')
    proof,run,job=verification_proof(request,config,run_id); published=proof['release']
    selected=result['issues'] if issues is None else issues
    expected={issue_id(config,n) for n in selected}
    publication=proof['merge_shas'][0]; current=link.ref(request,'main')
    # The verifier runs from retained trusted main, potentially newer than the
    # exact signed installer. Each task still needs its own admitted source PR.
    link.need(included(request,result['merge_sha'],publication) and included(request,publication,run['head_sha'])
              and included(request,run['head_sha'],current)
              and expected<=set(proof['fixed_prs']) and all(number in proof['fixed_prs'][key] for key in expected),
              'Actual signed release/acceptance does not prove this exact package and every task')
    link.frozen(request,manifest)
    return dict(kind='delivery',issues=selected,pr=number,merge_sha=result['merge_sha'],
                tree_sha=result['tree_sha'],release_source_sha=publication,release_tree_sha=proof['tree_sha'],
                release_tag=published['tag'],verify_run=run_id,verify_job=job['id'],
                installer_sha256=published['installer_sha256'])


def retained_delivery(request,config,manifest,numbers,claim_sha,run_id):
    """Complete only individually proven frozen legacy pending receipts; no new PR."""
    link.contract(config,request); link.frozen(request,manifest)
    link.require_integration(request,claim_sha)
    verifier=historical_verification_proof if run_id==HISTORICAL_RUN else verification_proof
    proof,run,job=verifier(request,config,run_id); publication=proof['merge_shas'][0]
    current=link.ref(request,'main')
    # The current trusted manual workflow can verify an older actual stable tag;
    # the old package checkout and the verified producer are distinct identities.
    link.need(request(link.API+'/compare/'+run['head_sha']+'...'+current).get('status') in ('ahead','identical'),
              'Native verifier producer is not retained on actual main')
    old=link.old_state(request,config,manifest); results=[]
    for n in numbers:
        link.need(n not in manifest['historical_issues'], f'#{n}: retained historical record is not an active pending delivery')
        item,_=link.issue(request,config,n,phases={'merged'})
        receipt=old.get('delivery_workflow',{}).get('tasks',{}).get(str(n),{})
        summary=link.rules.completion_assessment(item,config,receipt,activated=link.rules.completion_state(old,config))
        sources=receipt.get('sources',[]); fixed=proof['fixed_prs'].get(issue_id(config,n),[])
        link.need(receipt.get('state')=='pending' and receipt.get('policy')==link.rules.fingerprint(config)
                  and receipt.get('scope_provenance') and link.rules.scope_matches(item,receipt.get('scope'),config)
                  and summary['admitted'] and summary['delivery_required'] and not summary['complete'] and sources,
                  f'#{n}: original pending receipt/current accepted scope not proven')
        for source in sources:
            p=source.get('pr'); sha=source.get('merge_sha',''); tree=source.get('tree_sha','')
            link.need(type(p) is int and p in fixed and link.rules.SHA.fullmatch(sha) and link.rules.SHA.fullmatch(tree),
                      f'#{n}: actual signed manifest does not prove its original admitted source PR')
            pr=request(link.API+f'/pulls/{p}')
            link.need(pr.get('number')==p and pr.get('merged') is True and pr.get('merge_commit_sha')==sha
                      and (pr.get('base',{}).get('repo') or {}).get('id')==link.REPO_ID
                      and (pr.get('head',{}).get('repo') or {}).get('id')==link.REPO_ID
                      and pr.get('base',{}).get('ref')=='main' and n in link.links.linked_numbers(pr.get('body'),config)
                      and link.rules.tree(request,link.API,sha)==tree
                      and request(link.API+'/compare/'+sha+'...'+publication).get('status') in ('ahead','identical'),
                      f'#{n}: original admitted PR/tree is not included in the actual verified package')
        results.append(dict(kind='delivery',issue=n,retained_state=manifest['tracker_state'],retained_receipt_sha256=hashlib.sha256(json.dumps(receipt,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False).encode()).hexdigest(),prior_sources=[{'pr':x['pr'],'merge_sha':x['merge_sha'],'tree_sha':x['tree_sha']} for x in sources],
                            release_source_sha=publication,release_tag=proof['release']['tag'],verify_run=run_id,verify_job=job['id'],
                            installer_sha256=proof['release']['installer_sha256']))
    if run_id==HISTORICAL_RUN:
        for result in results:
            result.update(verification_source='historical-original-job-and-signed-manifest',
                          release_id=HISTORICAL_RELEASE,manifest_asset_id=HISTORICAL_MANIFEST[1],
                          manifest_sha256=HISTORICAL_MANIFEST[3],signature_asset_id=HISTORICAL_SIGNATURE[1])
    link.require_integration(request,claim_sha); link.frozen(request,manifest)
    return results


def request(path):
    if path.endswith('/logs'):
        return subprocess.check_output(['gh','api','--allow-escape-sequences',path],text=True,timeout=90)
    if path.startswith('repos/'+RELEASES+'/releases/assets/'):
        return subprocess.check_output(['gh','api','-H','Accept: application/octet-stream',path],timeout=90)
    return link.github(path)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=['merged','release-context','published-evidence','retained-delivery'])
    parser.add_argument('--pr',type=int)
    parser.add_argument('--admission-comment',type=int)
    parser.add_argument('--issue',type=int,action='append',default=[])
    parser.add_argument('--claim-sha')
    parser.add_argument('--cutover-record',type=Path,required=True)
    parser.add_argument('--run',type=int)
    args=parser.parse_args(); config=json.loads((link.ROOT/'tracker/config.json').read_text())
    manifest=link.selected(request,'',record=json.loads(args.cutover_record.read_text()))
    if args.action=='retained-delivery':
        link.need(args.issue and all(n>0 for n in args.issue) and len(set(args.issue))==len(args.issue) and args.run and args.run>0 and args.claim_sha,
                  'Expected actual Issue(s), integration claim and native run')
        result=retained_delivery(request,config,manifest,args.issue,args.claim_sha,args.run)
        print(json.dumps(result,indent=2,sort_keys=True));return
    link.need(args.pr and args.pr>0 and args.admission_comment and args.admission_comment>0,'Expected actual PR and admission comment')
    if args.action=='merged':
        result=merged_context(request,config,manifest,args.pr,args.admission_comment)
        if result['delivery']=='process-only':
            link.rules.checked(request,link.API,result['merge_sha'],['descriptor','Process instructions'])
    else:
        link.need(args.run and args.run>0,'Expected actual native run ID')
        if args.action=='release-context':
            link.need(args.claim_sha and not args.issue,'Provide current integration claim SHA for release authorization')
            result=release_context(request,config,manifest,args.pr,args.admission_comment,args.run,args.claim_sha)
        else:
            result=published_evidence(request,config,manifest,args.pr,args.admission_comment,args.run,issues=args.issue or None)
    print(json.dumps(result,indent=2,sort_keys=True))

if __name__=='__main__':
    try:
        main()
    except (OSError,ValueError,TypeError,KeyError,subprocess.SubprocessError) as error:
        print('ACL native release evidence failed: '+str(error),file=sys.stderr)
        raise SystemExit(1)
