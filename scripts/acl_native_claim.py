#!/usr/bin/env python3
"""ACL-only coordination: one Git CAS reservation per Issue, one for integration."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import uuid

# Preserve ACL-3138's one existing canonical repository configuration.
_project_root = Path(__file__).resolve().parents[1]
if str(_project_root) not in sys.path:
    sys.path.insert(0,str(_project_root))
from src import github_repos

REPOSITORY = github_repos.SOURCE
REPOSITORY_ID = github_repos.SOURCE_ID
ROOT = 'repos/' + REPOSITORY
REMOTE = 'https://github.com/' + REPOSITORY + '.git'
NAMESPACE = 'refs/heads/tracker-native-reservations/'
EMPTY_TREE = '4b825dc642cb6eb9a060e54bf8d69288fbee4904'
VARIABLE = 'TRACKER_NATIVE_WORKFLOW'
SHA = re.compile(r'[a-f0-9]{40}\Z')
NONCE = re.compile(r'[a-f0-9]{32}\Z')
OPAQUE = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z')
RESOURCE = re.compile(r'(integration|issue-[1-9][0-9]*)\Z')
SOURCE_MARKER = re.compile(r'^\s*(?:[-*+]\s+)?requires-source\b',re.I)


def unique(rows):
    value = {}
    for key, item in rows:
        if key in value:
            raise ValueError('Duplicate reservation field')
        value[key] = item
    return value


def issue_resource(number):
    if type(number) is not int or number <= 0:
        raise ValueError('Use the actual positive GitHub Issue number')
    return 'issue-' + str(number)


def ref_name(resource):
    if not isinstance(resource, str) or not RESOURCE.fullmatch(resource):
        raise ValueError('Use issue-N (actual GitHub number) or integration')
    return NAMESPACE + resource


def matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def record(value, resource):
    ref_name(resource)
    if (not isinstance(value, dict) or set(value) != {'repository_id','resource','actor','session','nonce','main_sha'}
            or type(value['repository_id']) is not int or value['repository_id'] != REPOSITORY_ID
            or value['resource'] != resource or not matches(OPAQUE,value['actor'])
            or not matches(OPAQUE,value['session']) or not matches(NONCE,value['nonce'])
            or not matches(SHA,value['main_sha'])):
        raise ValueError('Invalid ACL reservation record; stop and inspect')
    return value


def parse_claim(sha, resource, tree, parents, message):
    if not matches(SHA,sha) or tree != EMPTY_TREE or parents != [] or not isinstance(message,str):
        raise ValueError('Unexpected reservation object; never replace it')
    return dict(record(json.loads(message,object_pairs_hook=unique),resource), claim_sha=sha)


def read_claim(request, resource):
    """Existing read-only GitHub request callback; fail closed on missing claim."""
    ref = ref_name(resource)
    row = request(ROOT + '/git/ref/' + ref.removeprefix('refs/'))
    obj = row.get('object') or {}
    if row.get('ref') != ref or obj.get('type') != 'commit' or not matches(SHA,obj.get('sha')):
        raise ValueError('Reservation reference unavailable or invalid')
    sha = obj['sha']
    commit = request(ROOT + '/git/commits/' + sha)
    if commit.get('sha') != sha:
        raise ValueError('Reservation commit differs from live ref')
    result = parse_claim(sha,resource,(commit.get('tree') or {}).get('sha'),commit.get('parents'),commit.get('message'))
    latest = request(ROOT + '/git/ref/' + ref.removeprefix('refs/'))
    if latest.get('ref') != ref or latest.get('object') != obj:
        raise ValueError('Reservation ref changed while reading; stop this work')
    return result


def require_claim(request, resource, claim_sha, actor=None, session=None):
    if not matches(SHA,claim_sha) or (actor is None) != (session is None):
        raise ValueError('Provide exact claim SHA and either both or neither opaque owner identifiers')
    claim = read_claim(request,resource)
    if claim['claim_sha'] != claim_sha or actor is not None and (claim['actor'],claim['session']) != (actor,session):
        raise ValueError('Reservation owner or exact claim changed; stop this work')
    return claim


def require_issue(request, issue_number, claim_sha, actor=None, session=None):
    return require_claim(request,issue_resource(issue_number),claim_sha,actor,session)


def require_integration(request, claim_sha, actor=None, session=None):
    return require_claim(request,'integration',claim_sha,actor,session)


class GitClaims:
    """Use a disposable local object store and Git's server-side ref CAS.

    No checkout, task source or local branch is touched. A unique orphan empty
    tree commit contains only nonsecret opaque owner metadata. No force-update
    path exists; acquisition requires absent ref, release requires exact old OID.
    """
    def __init__(self, remote, *, corporate=False):
        self.remote, self.corporate = remote, corporate
        self.tmp = tempfile.TemporaryDirectory(prefix='acl-claim-')
        self.path = self.tmp.name
        self.env = {k:v for k,v in os.environ.items() if k not in (
            'GIT_DIR','GIT_WORK_TREE','GIT_INDEX_FILE','GIT_OBJECT_DIRECTORY','GIT_ALTERNATE_OBJECT_DIRECTORIES')}
        self.env.update(GIT_AUTHOR_NAME='ACL coordination',GIT_COMMITTER_NAME='ACL coordination',
                        GIT_AUTHOR_EMAIL='acl-reservation@users.noreply.github.com',
                        GIT_COMMITTER_EMAIL='acl-reservation@users.noreply.github.com',GIT_TERMINAL_PROMPT='0')
        self.run('init','--bare')

    def __enter__(self): return self
    def __exit__(self,*_): self.tmp.cleanup()

    def run(self,*args,body=None,allow_failure=False):
        command=['git','-C',self.path]
        if self.corporate:
            command.extend(['-c','credential.helper=','-c','credential.helper=!gh auth git-credential'])
        try:
            p=subprocess.run(command+list(args),input=body,text=True,capture_output=True,env=self.env,timeout=60)
        except subprocess.TimeoutExpired:
            if allow_failure: return None
            raise ValueError('Reservation Git read timed out; inspect actual ref') from None
        if p.returncode and not allow_failure:
            raise ValueError('Reservation Git read failed; inspect actual ref')
        return p.stdout if not p.returncode else None

    def remote_sha(self, resource):
        ref=ref_name(resource)
        rows=self.run('ls-remote','--refs',self.remote,ref).splitlines()
        if not rows: return None
        fields=rows[0].split('\t')
        if len(rows)!=1 or len(fields)!=2 or not matches(SHA,fields[0]) or fields[1]!=ref:
            raise ValueError('Unexpected reservation ref response')
        return fields[0]

    def show(self, resource):
        sha=self.remote_sha(resource)
        if sha is None: return None
        # Fetch the named ref explicitly; reject a read that raced a replacement.
        self.run('fetch','--no-tags','--no-recurse-submodules',self.remote,ref_name(resource))
        if self.run('rev-parse','FETCH_HEAD').strip()!=sha or self.remote_sha(resource)!=sha:
            raise ValueError('Reservation changed while reading; inspect actual ref')
        tree,parents,message=self.run('show','-s','--format=%T%n%P%n%B',sha).split('\n',2)
        return parse_claim(sha,resource,tree,parents.split(),message)

    def make(self, resource, actor, session, nonce, main_sha):
        doc=record(dict(repository_id=REPOSITORY_ID,resource=resource,actor=actor,session=session,
                        nonce=nonce,main_sha=main_sha),resource)
        if self.run('mktree',body='').strip()!=EMPTY_TREE:
            raise ValueError('Unexpected empty reservation tree')
        sha=self.run('commit-tree',EMPTY_TREE,body=json.dumps(doc,sort_keys=True,separators=(',',':'))+'\n').strip()
        if not matches(SHA,sha): raise ValueError('Reservation commit creation failed')
        return dict(doc,claim_sha=sha)

    def push(self, resource, expected, new):
        ref=ref_name(resource)
        # The empty expectation is create-if-absent, not unconditional force.
        return self.run('push','--porcelain','--force-with-lease='+ref+':'+expected,
                        self.remote,new+':'+ref,allow_failure=True)

    def acquire(self, resource, actor, session, nonce, main_sha):
        proposed=record(dict(repository_id=REPOSITORY_ID,resource=resource,actor=actor,session=session,
                             nonce=nonce,main_sha=main_sha),resource)
        current=self.show(resource)
        if current is not None:
            # Same actual attempt is idempotent even if main has advanced.
            if all(current[k]==proposed[k] for k in ('actor','session','nonce')):
                return current
            raise ValueError('Reservation already held by '+current['actor']+'/'+current['session'])
        claim=self.make(resource,actor,session,nonce,main_sha)
        self.push(resource,'',claim['claim_sha'])
        # Never blindly retry a failed or uncertain network write.
        actual=self.show(resource)
        if actual and all(actual[k]==claim[k] for k in claim): return actual
        if actual and all(actual[k]==proposed[k] for k in ('actor','session','nonce')): return actual
        if actual: raise ValueError('Reservation acquired by '+actual['actor']+'/'+actual['session'])
        raise ValueError('Acquisition not confirmed; inspect ref and retry only the same nonce')

    def release(self, resource, claim_sha, actor=None, session=None, *, recovery=False):
        if not matches(SHA,claim_sha): raise ValueError('Exact claim SHA required for release')
        current=self.show(resource)
        if current is None: return {'resource':resource,'released':True,'already_absent':True,'claim_sha':claim_sha}
        if current['claim_sha']!=claim_sha:
            raise ValueError('Stale reservation release; never delete a newer claim')
        if not recovery and (current['actor'],current['session'])!=(actor,session):
            raise ValueError('Only actual reservation owner may release; use authorized abandonment recovery')
        self.push(resource,claim_sha,'')
        actual=self.show(resource)
        if actual is None: return {'resource':resource,'released':True,'claim_sha':claim_sha}
        if actual['claim_sha']!=claim_sha:
            raise ValueError('A newer owner holds the reservation; do not retry deletion')
        raise ValueError('Release not confirmed; inspect actual ref before retrying exact claim')


def github(path):
    try:
        result=subprocess.run(['gh','api','-H','X-GitHub-Api-Version: 2026-03-10',path],text=True,capture_output=True,timeout=60)
    except subprocess.TimeoutExpired:
        raise ValueError('GitHub read timed out; no reservation change authorized') from None
    if result.returncode: raise ValueError('GitHub read failed; no reservation change authorized')
    return json.loads(result.stdout)


def cutover(request, approved):
    def validate(value):
        if (not isinstance(value,dict) or set(value)!={'tracker_state','historical_issues'}
                or not matches(SHA,value['tracker_state']) or not isinstance(value['historical_issues'],list)
                or any(type(n) is not int or n<=0 for n in value['historical_issues'])
                or value['historical_issues']!=sorted(set(value['historical_issues']))):
            raise ValueError('Invalid paired native cutover record')
        return value
    expected=validate(approved)
    repo=request(ROOT)
    if repo.get('id')!=REPOSITORY_ID or repo.get('full_name')!=REPOSITORY:
        raise ValueError('Unexpected ACL repository identity')
    row=request(ROOT+'/actions/variables/'+VARIABLE)
    if row.get('name')!=VARIABLE or validate(json.loads(row.get('value') or 'null',object_pairs_hook=unique))!=expected:
        raise ValueError('Actual native selection differs from approved record; stop')
    frozen=request(ROOT+'/git/ref/heads/tracker-state')
    if frozen.get('ref')!='refs/heads/tracker-state' or (frozen.get('object') or {}).get('sha')!=expected['tracker_state']:
        raise ValueError('Retained tracker-state changed; stop')
    return expected


def eligible(request, manifest, resource, adopt_pr=None):
    ref_name(resource)
    if resource=='integration':
        if adopt_pr is not None: raise ValueError('Existing source handoff applies only to an Issue')
        return
    n=int(resource.split('-')[1])
    issue=request(ROOT+f'/issues/{n}')
    tags={x['name'] for x in issue.get('labels', [])}
    phases={x for x in tags if x.startswith('status:')}
    if (n in manifest['historical_issues'] or issue.get('number')!=n or 'pull_request' in issue
            or issue.get('repository_url')!='https://api.github.com/'+ROOT or issue.get('state')!='open'
            or tags & {'flag:blocked','status:blocked','flag:archived','flag:paused','tracker:control'}):
        raise ValueError('Only a real open unblocked native Issue may be reserved')
    # Explicit source prerequisites must be actually merged before taking work.
    # Normal claims add no dependency reads unless the owner opted in.
    if any(SOURCE_MARKER.match(line) for line in (issue.get('body') or '').splitlines()):
        if __package__:
            from . import acl_native_link as link
        else:
            import acl_native_link as link
        config=json.loads((_project_root/'tracker/config.json').read_text(),object_pairs_hook=unique)
        link.dependencies(request,config,manifest,{n:issue})
    if adopt_pr is None:
        if phases not in ({'status:backlog'},{'status:todo'},{'status:in_progress'}):
            raise ValueError('Choose selectable work or explicit actual Review/Approved handoff')
        return
    if type(adopt_pr) is not int or adopt_pr<=0 or phases not in ({'status:review'},{'status:approved'}):
        raise ValueError('Explicit existing handoff needs a Review/Approved Issue and actual source PR')
    pr=request(ROOT+f'/pulls/{adopt_pr}')
    base,head=pr.get('base') or {},pr.get('head') or {}
    if (pr.get('number')!=adopt_pr or pr.get('state')!='open' or pr.get('merged') is not False
            or (base.get('repo') or {}).get('id')!=REPOSITORY_ID or base.get('ref')!='main'
            or (head.get('repo') or {}).get('id')!=REPOSITORY_ID):
        raise ValueError('Existing handoff must be an actual open local source PR')
    project_root=Path(__file__).resolve().parents[1]
    sys.path.insert(0,str(project_root/'.workflow/tools'))
    from tracker_pr_check import linked_numbers
    config=json.loads((project_root/'tracker/config.json').read_text(),object_pairs_hook=unique)
    if linked_numbers(pr.get('body'),config)!=[n]:
        raise ValueError('Existing handoff PR must link exactly this Issue')


def recovery_evidence(request, resource, claim_sha, comment_id):
    if not matches(SHA,claim_sha) or type(comment_id) is not int or comment_id<=0:
        raise ValueError('Recovery requires exact claim SHA and actual operator report comment')
    row=request(ROOT+f'/issues/comments/{comment_id}')
    expected='https://api.github.com/'+ROOT+'/issues/'
    location=row.get('issue_url') or ''
    if (row.get('id')!=comment_id or not location.startswith(expected)
            or not re.fullmatch(r'[1-9][0-9]*',location.removeprefix(expected))
            or resource!='integration' and location!=expected+resource.split('-')[1]
            or row.get('author_association') not in ('OWNER','MEMBER','COLLABORATOR')
            or not row.get('created_at') or row.get('created_at')!=row.get('updated_at')
            or f'Native claim recovery: {claim_sha}' not in (row.get('body') or '').splitlines()):
        raise ValueError('Use the genuine unedited authorized recovery report, with exact claim marker')
    # The operator must establish real abandonment/no pending write, not just
    # publish a marker. A shared account cannot prove who physically stopped.


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=['acquire','show','release','recover'])
    parser.add_argument('resource')
    parser.add_argument('--actor'); parser.add_argument('--session')
    parser.add_argument('--nonce'); parser.add_argument('--claim-sha')
    parser.add_argument('--adopt-existing',type=int,metavar='SOURCE_PR',help='Explicit authorized handoff of an actual open Review/Approved source')
    parser.add_argument('--cutover-record',type=Path); parser.add_argument('--recovery-comment',type=int)
    args=parser.parse_args(); ref_name(args.resource)
    if args.adopt_existing is not None and args.action!='acquire':
        raise ValueError('Existing source handoff applies only to acquire')
    with GitClaims(REMOTE,corporate=True) as claims:
        if args.action=='show': result=claims.show(args.resource)
        else:
            if args.cutover_record is None or not matches(OPAQUE,args.actor) or not matches(OPAQUE,args.session):
                raise ValueError('Mutation needs approved cutover record and actual opaque actor/session')
            approved=json.loads(args.cutover_record.read_text(),object_pairs_hook=unique)
            manifest=cutover(github,approved)
            if args.action=='acquire':
                eligible(github,manifest,args.resource,args.adopt_existing)
                main_ref=github(ROOT+'/git/ref/heads/main')
                if main_ref.get('ref')!='refs/heads/main' or not matches(SHA,(main_ref.get('object') or {}).get('sha')):
                    raise ValueError('Actual main baseline unavailable')
                nonce=args.nonce or uuid.uuid4().hex
                # The actual attempt token is available before any uncertain push.
                print('Reservation attempt nonce: '+nonce,file=sys.stderr,flush=True)
                result=claims.acquire(args.resource,args.actor,args.session,nonce,main_ref['object']['sha'])
                eligible(github,manifest,args.resource,args.adopt_existing)  # hold and stop if a pause/block appeared
            elif args.action=='release':
                result=claims.release(args.resource,args.claim_sha,args.actor,args.session)
            else:
                recovery_evidence(github,args.resource,args.claim_sha,args.recovery_comment)
                result=claims.release(args.resource,args.claim_sha,recovery=True)
            cutover(github,approved)  # detected drift freezes work; never blind rollback
        print(json.dumps(result,indent=2))


if __name__=='__main__':
    try: main()
    except (OSError,ValueError,TypeError,KeyError,AttributeError,RuntimeError,subprocess.SubprocessError) as error:
        print(str(error),file=sys.stderr); raise SystemExit(1)
