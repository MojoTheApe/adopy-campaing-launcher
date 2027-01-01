"""Local bare-Git reservation tests: no GitHub, product or runtime calls."""
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Barrier, Event
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts'))
import acl_native_claim as claims

MAIN='a'*40
FROZEN='b'*40
NONCE1='1'*32
NONCE2='2'*32
MANIFEST={'tracker_state':FROZEN,'historical_issues':[1,2]}


class GitReservationTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.remote=str(Path(self.tmp.name)/'remote.git')
        subprocess.run(['git','init','--bare',self.remote],check=True,capture_output=True,text=True)

    def acquire(self,client,resource='issue-3',actor='Worker-a',session='session-a',nonce=NONCE1):
        return client.acquire(resource,actor,session,nonce,MAIN)

    def test_create_idempotent_exact_attempt_and_independent_issue(self):
        with claims.GitClaims(self.remote) as a, claims.GitClaims(self.remote) as b:
            first=self.acquire(a)
            self.assertEqual(self.acquire(a),first)
            self.assertEqual(b.show('issue-3'),first)
            with self.assertRaisesRegex(ValueError,'already held'):
                self.acquire(b,nonce=NONCE2)
            second=self.acquire(b,'issue-4','Worker-b','session-b',NONCE2)
            self.assertNotEqual(first['claim_sha'],second['claim_sha'])
            integ=self.acquire(b,'integration','Worker-b','session-b',NONCE2)
            with self.assertRaisesRegex(ValueError,'already held'):
                self.acquire(a,'integration')
            self.assertEqual(a.show('integration'),integ)

    def test_actual_concurrent_create_has_one_winner(self):
        barrier=Barrier(2,timeout=10)
        def worker(n):
            with claims.GitClaims(self.remote) as g:
                original=g.push
                def raced(*args):
                    barrier.wait(); return original(*args)
                with patch.object(g,'push',side_effect=raced):
                    try:return g.acquire('issue-91','Worker-'+n,'session-'+n,n*32,MAIN)
                    except ValueError as e:return str(e)
        with ThreadPoolExecutor(2) as pool:
            rows=list(pool.map(worker,('1','2')))
        owners=[x for x in rows if isinstance(x,dict)]
        self.assertEqual(len(owners),1,rows)
        with claims.GitClaims(self.remote) as check:
            self.assertEqual(check.show('issue-91'),owners[0])

    def test_exact_release_wrong_owner_and_stale_claim_refused(self):
        with claims.GitClaims(self.remote) as a, claims.GitClaims(self.remote) as b:
            first=self.acquire(a)
            with self.assertRaisesRegex(ValueError,'Only actual'):
                b.release('issue-3',first['claim_sha'],'Worker-b','session-b')
            self.assertTrue(a.release('issue-3',first['claim_sha'],'Worker-a','session-a')['released'])
            self.assertTrue(a.release('issue-3',first['claim_sha'],'Worker-a','session-a')['already_absent'])
            second=self.acquire(b,actor='Worker-b',session='session-b',nonce=NONCE2)
            with self.assertRaisesRegex(ValueError,'Stale'):
                a.release('issue-3',first['claim_sha'],'Worker-a','session-a')
            self.assertEqual(a.show('issue-3'),second)

    def test_actual_cas_delete_race_never_deletes_new_owner(self):
        before=Event(); after=Event()
        with claims.GitClaims(self.remote) as a, claims.GitClaims(self.remote) as b:
            old=self.acquire(a)
            original=a.push
            def delayed(*args):
                before.set(); self.assertTrue(after.wait(10)); return original(*args)
            def stale_release():
                with patch.object(a,'push',side_effect=delayed), self.assertRaisesRegex(ValueError,'newer owner'):
                    a.release('issue-3',old['claim_sha'],'Worker-a','session-a')
            with ThreadPoolExecutor(1) as pool:
                future=pool.submit(stale_release)
                self.assertTrue(before.wait(10))
                b.release('issue-3',old['claim_sha'],'Worker-a','session-a')
                new=self.acquire(b,actor='Worker-b',session='session-b',nonce=NONCE2)
                after.set(); future.result(timeout=15)
            self.assertEqual(a.show('issue-3'),new)

    def test_uncertain_push_readback_and_retry_exact_attempt(self):
        with claims.GitClaims(self.remote) as a:
            original=a.push
            def lost_reply(*args): original(*args); return None
            with patch.object(a,'push',side_effect=lost_reply):
                value=self.acquire(a)
                self.assertTrue(a.release('issue-3',value['claim_sha'],'Worker-a','session-a')['released'])
            with patch.object(a,'push',return_value=None):
                with self.assertRaisesRegex(ValueError,'not confirmed'):
                    self.acquire(a)
            self.assertIsNone(a.show('issue-3'))
            self.assertTrue(self.acquire(a)['claim_sha'])

    def test_explicit_abandonment_recovery_requires_exact_claim(self):
        with claims.GitClaims(self.remote) as a:
            old=self.acquire(a)
            with self.assertRaisesRegex(ValueError,'Only actual'):
                a.release('issue-3',old['claim_sha'],'Operator','session-op')
            report={'id':7,'issue_url':'https://api.github.com/'+claims.ROOT+'/issues/3',
                    'author_association':'OWNER','created_at':'today','updated_at':'today',
                    'body':'Actual stopped owner and no pending write verified.\nNative claim recovery: '+old['claim_sha']}
            claims.recovery_evidence(lambda _:report,'issue-3',old['claim_sha'],7)
            with self.assertRaises(ValueError):
                claims.recovery_evidence(lambda _:dict(report,issue_url='https://api.github.com/'+claims.ROOT+'/issues/4'),'issue-3',old['claim_sha'],7)
            self.assertTrue(a.release('issue-3',old['claim_sha'],recovery=True)['released'])
            new=self.acquire(a,actor='Worker-b',session='session-b',nonce=NONCE2)
            with self.assertRaisesRegex(ValueError,'Stale'):
                a.release('issue-3',old['claim_sha'],recovery=True)
            self.assertEqual(a.show('issue-3'),new)


class ReadOnlyAdmissionTests(unittest.TestCase):
    def test_actual_api_claim_shape_and_exact_owner(self):
        resource='issue-3'; sha='c'*40
        doc={'repository_id':claims.REPOSITORY_ID,'resource':resource,'actor':'Worker-a','session':'session-a','nonce':NONCE1,'main_sha':MAIN}
        ref={'ref':claims.ref_name(resource),'object':{'type':'commit','sha':sha}}
        commit={'sha':sha,'tree':{'sha':claims.EMPTY_TREE},'parents':[],'message':json.dumps(doc)}
        def request(path):
            if path==claims.ROOT+'/git/ref/'+claims.ref_name(resource).removeprefix('refs/'):
                return ref
            if path==claims.ROOT+'/git/commits/'+sha:return commit
            raise AssertionError(path)
        self.assertEqual(claims.require_issue(request,3,sha,'Worker-a','session-a')['nonce'],NONCE1)
        with self.assertRaisesRegex(ValueError,'changed'):
            claims.require_issue(request,3,sha,'Worker-b','session-b')
        with self.assertRaisesRegex(ValueError,'changed'):
            claims.require_issue(request,3,'d'*40)
        commit['parents']=[{'sha':MAIN}]
        with self.assertRaisesRegex(ValueError,'Unexpected reservation object'):
            claims.require_issue(request,3,sha)
        commit['parents']=[]; reads=0
        def raced(path):
            nonlocal reads
            if '/git/ref/' in path:
                reads+=1
                if reads==2:return dict(ref,object={'type':'commit','sha':'d'*40})
            return request(path)
        with self.assertRaisesRegex(ValueError,'ref changed'):
            claims.require_issue(raced,3,sha)

    def test_paired_selection_and_selectable_native_status(self):
        issue={'number':3,'repository_url':'https://api.github.com/'+claims.ROOT,'state':'open',
               'status':None,'labels':[{'name':'status:todo'}]}
        row={'name':claims.VARIABLE,'value':json.dumps(MANIFEST)}
        def request(path):
            if path==claims.ROOT:return {'id':claims.REPOSITORY_ID,'full_name':claims.REPOSITORY}
            if path.endswith('/actions/variables/'+claims.VARIABLE):return row
            if path.endswith('/git/ref/heads/tracker-state'):
                return {'ref':'refs/heads/tracker-state','object':{'sha':FROZEN}}
            if '/issues/' in path:return dict(issue,number=int(path.rsplit('/',1)[1]))
            raise AssertionError(path)
        self.assertEqual(claims.cutover(request,MANIFEST),MANIFEST)
        claims.eligible(request,MANIFEST,'issue-3')
        with self.assertRaises(ValueError): claims.eligible(request,MANIFEST,'issue-2')
        for flag in ('flag:paused','flag:blocked','flag:archived'):
            issue['labels']=[{'name':'status:todo'},{'name':flag}]
            with self.assertRaises(ValueError): claims.eligible(request,MANIFEST,'issue-3')
        issue['labels']=[{'name':'status:review'}]; issue['status']={'name':'Todo','category':'planned'}
        with self.assertRaises(ValueError): claims.eligible(request,MANIFEST,'issue-3')
        issue['labels']=[{'name':'status:todo'},{'name':'status:in_progress'}]
        with self.assertRaises(ValueError): claims.eligible(request,MANIFEST,'issue-3')
        row['value']=json.dumps(dict(MANIFEST,tracker_state=MAIN))
        with self.assertRaises(ValueError): claims.cutover(request,MANIFEST)

    def test_explicit_transferred_review_or_approved_source_only(self):
        issue={'number':3,'repository_url':'https://api.github.com/'+claims.ROOT,'state':'open',
               'labels':[{'name':'status:review'}]}
        repo={'id':claims.REPOSITORY_ID}
        pr={'number':17,'state':'open','merged':False,'body':'Tracker issues: #3',
            'base':{'repo':repo,'ref':'main'},'head':{'repo':repo}}
        def request(path):
            if path==claims.ROOT+'/issues/3':return issue
            if path==claims.ROOT+'/pulls/17':return pr
            raise AssertionError(path)
        with self.assertRaisesRegex(ValueError,'explicit actual'):
            claims.eligible(request,MANIFEST,'issue-3')
        claims.eligible(request,MANIFEST,'issue-3',17)
        issue['labels']=[{'name':'status:approved'}]
        claims.eligible(request,MANIFEST,'issue-3',17)
        pr['body']='Tracker issues: #4'
        with self.assertRaisesRegex(ValueError,'exactly this Issue'):
            claims.eligible(request,MANIFEST,'issue-3',17)
        pr['body']='Tracker issues: #3'; pr['state']='closed'
        with self.assertRaisesRegex(ValueError,'actual open local'):
            claims.eligible(request,MANIFEST,'issue-3',17)
        pr['state']='open'; issue['labels']=[{'name':'status:review'},{'name':'flag:paused'}]
        with self.assertRaises(ValueError): claims.eligible(request,MANIFEST,'issue-3',17)
        issue['labels']=[{'name':'status:todo'}]
        with self.assertRaisesRegex(ValueError,'Review/Approved'):
            claims.eligible(request,MANIFEST,'issue-3',17)

    def test_no_sensitive_paths_or_nonopaque_identity(self):
        for resource in ('../../main','refs/heads/main','issue-0','issue-03'):
            with self.assertRaises(ValueError): claims.ref_name(resource)
        for actor in ('user@example.com','human name','secret/value'):
            with self.assertRaises(ValueError): claims.record(dict(repository_id=claims.REPOSITORY_ID,resource='issue-3',actor=actor,session='session',nonce=NONCE1,main_sha=MAIN),'issue-3')


if __name__=='__main__': unittest.main()


def test_explicit_source_dependency_checked_before_claim(monkeypatch):
    import pytest
    from scripts import acl_native_link as link
    from scripts import acl_native_claim as claim
    n=100; item={'number':n,'repository_url':'https://api.github.com/'+claim.ROOT,'state':'open',
                 'body':'- requires-source: ACL-1101','labels':[{'name':'status:todo'}]}
    calls=[]
    monkeypatch.setattr(link,'dependencies',lambda req,c,m,items:calls.append(items))
    claim.eligible(lambda _:item,{'historical_issues':[]},'issue-100')
    assert calls==[{100:item}]
    def reject(*args):raise ValueError('Source prerequisite not integrated')
    monkeypatch.setattr(link,'dependencies',reject)
    with pytest.raises(ValueError,match='not integrated'):
        claim.eligible(lambda _:item,{'historical_issues':[]},'issue-100')


def test_reader_gets_the_recorded_merge_commit(monkeypatch):
    """Newer API versions have no merge_commit_sha, which the source dependency check compares."""
    from types import SimpleNamespace
    from scripts import acl_native_claim as claim
    from scripts import acl_native_link as link
    seen=[]
    def gh(command,**_):
        seen.append(command)
        pull={'number':5,'merged':True}
        if not any('2026-03-10' in part for part in command):
            pull['merge_commit_sha']=MAIN
        return SimpleNamespace(returncode=0,stdout=json.dumps(pull))
    monkeypatch.setattr(subprocess,'run',gh)
    assert claim.github('pulls/5').get('merge_commit_sha')==MAIN
    assert link.github('pulls/5')==claim.github('pulls/5')
    assert len({tuple(command) for command in seen})==1
