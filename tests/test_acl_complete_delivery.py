"""Exact release identities, retries and truthful post-publication acceptance."""
import copy
import base64
import importlib.util
import json
from pathlib import Path
import subprocess

import pytest
import yaml

from scripts import acl_complete_delivery as driver
from scripts import acl_publish_release as publisher
from scripts.acl_delivery_evidence import evidence
from src.web.release_updates import is_newer

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def request_document():
    return {"eligible": True, "merge_sha": "a" * 40, "tree_sha": "b" * 40, "batch_id": "c" * 32,
            "issues": [924], "target": "stable installer", "policy": "d" * 64,
            "requested_at": "2026-10-15T07:00:00+00:00", "main_pr": 930, "ci_run": 123}


def test_release_identity_survives_ci_retry_and_advances_dated_versions(request_document):
    first = driver.release_tag(request_document)
    request_document["ci_run"] = 456
    assert first == driver.release_tag(request_document) == "acl-release-2026-10-15.930"
    assert is_newer(first.removeprefix("acl-release-"), "2026-10-08b")
    assert is_newer("2026-10-15.931", "2026-10-15.930")


@pytest.mark.parametrize("change", [{"merge_sha": "branch"}, {"batch_id": "arbitrary"}, {"issues": []}])
def test_unbound_request_cannot_create_release(request_document, change):
    request_document.update(change)
    with pytest.raises(ValueError):
        driver.release_tag(request_document)


def test_existing_tag_is_verified_without_repoint_or_republication(request_document):
    calls = []
    annotation = json.dumps({k: request_document[k] for k in ("batch_id", "issues", "target", "policy")}, sort_keys=True)
    def execute(*args):
        calls.append(args)
        if args[:2] == ("gh", "api"): return json.dumps(ci_for(request_document))
        if args[1:3] == ("ls-remote", "origin"): return "existing-tag-object"
        if args[1:3] == ("cat-file", "-t"): return "tag"
        if args[1:3] == ("cat-file", "-p"): return "success\n" + annotation
        return request_document["merge_sha"]
    assert driver.ensure_tag(request_document, 123, execute=execute)
    assert not any("push" in call or "--force" in call for call in calls)


def test_main_drift_stops_before_tag_write(request_document):
    def execute(*args):
        if args[:2] == ("gh", "api"): return json.dumps(ci_for(request_document))
        return "e" * 40
    with pytest.raises(ValueError, match="current main"):
        driver.ensure_tag(request_document, 123, execute=execute)


def ci_for(request):
    return {"head_sha": request["merge_sha"], "head_branch": "main", "path": ".github/workflows/ci.yml",
            "event": "push", "status": "completed", "conclusion": "success"}


@pytest.mark.parametrize("field,value", [("path", ".github/workflows/other.yml"), ("head_sha", "b" * 40),
    ("conclusion", "failure"), ("event", "pull_request")])
def test_wrong_native_ci_never_creates_an_immutable_tag(request_document, field, value):
    ci = dict(ci_for(request_document), **{field: value})
    calls = []
    def execute(*args):
        calls.append(args)
        return json.dumps(ci)
    with pytest.raises(ValueError, match="native main CI"):
        driver.ensure_tag(request_document, 123, execute=execute)
    assert len(calls) == 1


def test_real_annotated_tag_publication_retries_without_repointing(tmp_path, request_document):
    repo = tmp_path / "checkout"
    remote = tmp_path / "remote.git"
    repo.mkdir()
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=repo, text=True).strip()
    git("init", "-q", "-b", "main")
    git("config", "user.name", "Delivery fixture")
    git("config", "user.email", "delivery@example.invalid")
    (repo / "candidate.txt").write_text("reviewed candidate")
    git("add", "candidate.txt"); git("commit", "-qm", "candidate")
    subprocess.run(["git", "clone", "-q", "--bare", str(repo), str(remote)], check=True)
    git("remote", "add", "origin", str(remote))
    request_document["merge_sha"] = git("rev-parse", "HEAD")
    git("update-ref", "refs/remotes/origin/main", request_document["merge_sha"])
    def execute(*args):
        if args[:2] == ("gh", "api"): return json.dumps(ci_for(request_document))
        return subprocess.check_output(args, cwd=repo, text=True).strip()
    tag = driver.ensure_tag(request_document, 123, execute=execute)
    identity = git("ls-remote", "origin", "refs/tags/" + tag)
    assert git("cat-file", "-t", "refs/tags/" + tag) == "tag"
    assert driver.ensure_tag(request_document, 123, execute=execute) == tag
    request_document["target"] = "another target"
    with pytest.raises(ValueError, match="another identity"):
        driver.ensure_tag(request_document, 123, execute=execute)
    assert git("ls-remote", "origin", "refs/tags/" + tag) == identity
    assert git("rev-parse", "HEAD") == request_document["merge_sha"]


@pytest.mark.parametrize("bad", ["draft", "commit", "api"])
def test_existing_release_is_never_overwritten_or_guessed(bad):
    def execute(*args):
        if args[:3] == ("gh", "release", "list"):
            if bad == "api": raise RuntimeError("unavailable")
            return json.dumps([{"tagName": "acl-release-test", "isDraft": bad == "draft", "isPrerelease": False}])
        if args[:3] == ("gh", "release", "download"):
            return json.dumps({"tag": "acl-release-test", "commit": "a" * 40})
        return "b" * 40 if bad == "commit" else "a" * 40
    with pytest.raises((ValueError, RuntimeError)):
        driver.published("acl-release-test", "example/releases", execute=execute)


def test_stale_version_cannot_replace_a_newer_stable_update_channel():
    def execute(*args):
        if args[:3] == ("gh", "release", "list"):
            return json.dumps([{"tagName": "acl-release-2026-10-16.940", "isDraft": False, "isPrerelease": False}])
        if args[:3] == ("gh", "release", "view"):
            return json.dumps({"tagName": "acl-release-2026-10-16.940"})
        assert args[:3] == ("gh", "release", "download")
        return json.dumps({"version": "2026-10-16.940"})
    with pytest.raises(ValueError, match="newer published"):
        driver.published("acl-release-2026-10-15.930", "example/releases", execute=execute)


def report_for(request):
    request["tag"] = driver.release_tag(request)
    return {"result": "passed", "source_sha": request["merge_sha"], "tree_sha": request["tree_sha"],
            "checks": ["install", "update", "restart", "recovery", "data preserved"],
            "update": {"result": "updated"}, "recovery": {"result": "rolled_back"},
            "published": {"repository": "example/releases", "release_url": "https://example.invalid/release",
                          "current": {"commit": request["merge_sha"], "tag": request["tag"],
                                      "installer": {"sha256": "f" * 64}}}}


def test_receipt_requires_actual_published_acceptance(request_document):
    report = report_for(request_document)
    result = evidence(request_document, report, "https://example.invalid/native-run")
    assert result["merge_shas"] == [request_document["merge_sha"]]
    assert result["result"] == "passed" and result["target"] == request_document["target"]


@pytest.mark.parametrize("broken", ["unpublished", "failed", "wrong-source", "wrong-tree", "recovery", "update"])
def test_missing_acceptance_stays_pending(request_document, broken):
    report = report_for(request_document)
    if broken == "unpublished": report.pop("published")
    if broken == "failed": report["result"] = "failed"
    if broken == "wrong-source": report["source_sha"] = "0" * 40
    if broken == "wrong-tree": report["tree_sha"] = "0" * 40
    if broken in ("recovery", "update"): report[broken]["result"] = "failed"
    with pytest.raises(ValueError): evidence(request_document, report, "https://example.invalid/run")


def test_actual_published_manifest_must_cover_exact_request(request_document):
    path = ROOT / "packaging" / "windows" / "published_update.py"
    spec = importlib.util.spec_from_file_location("published_acceptance", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    request_document["tag"] = driver.release_tag(request_document)
    manifest = {"tag": request_document["tag"], "version": request_document["tag"].removeprefix("acl-release-"),
                "commit": request_document["merge_sha"], "fixed": [{"issue": "ACL-1924"}]}
    release = {"tag_name": request_document["tag"], "draft": False, "prerelease": False}
    module.validate_current(manifest, release, request_document)
    for field in ("tag", "commit", "fixed", "version"):
        bad = copy.deepcopy(manifest)
        bad[field] = [] if field == "fixed" else "different"
        with pytest.raises(ValueError): module.validate_current(bad, release, request_document)


def test_automatic_driver_requires_trusted_request_and_native_success():
    workflow = yaml.safe_load((ROOT / ".github/workflows/complete-delivery.yml").read_text())
    jobs = workflow["jobs"]
    assert jobs["verify"]["name"] == "Verify published Windows package"
    assert jobs["publish"]["uses"] == "./.github/workflows/release.yml"
    assert jobs["publish"]["with"]["continuation"] is True
    assert jobs["record"]["needs"] == ["resolve", "verify"]
    assert workflow["concurrency"]["cancel-in-progress"] is False
    commands = "\n".join(s.get("run", "") for s in jobs["resolve"]["steps"])
    assert "tracker_delivery_receipt.py resolve" in commands and "result\" != 75" in commands
    commands = "\n".join(s.get("run", "") for s in jobs["record"]["steps"])
    assert "--verification-job" in commands and "--apply" in commands
    recovery = "\n".join(s.get("run", "") for s in jobs["resume-receipt"]["steps"])
    assert "tracker_delivery_receipt.py record" in recovery
    assert "test_update_cycle" not in recovery and "release.yml" not in recovery


@pytest.mark.parametrize("verify_attempt,record_attempt", [(2, 2), (1, 2)])
def test_partial_retries_keep_actual_upstream_artifact_outputs(verify_attempt, record_attempt):
    workflow = yaml.safe_load((ROOT / ".github/workflows/complete-delivery.yml").read_text())
    jobs = workflow["jobs"]
    # GitHub reuses resolve1 after a failed publisher/verifier; it also clones
    # verify1 after only record failed. Persisted outputs retain original values.
    available = {"acl-delivery-request-91-1", f"acl-delivery-evidence-91-{verify_attempt}"}
    outputs = {"resolve": {"request_artifact": "acl-delivery-request-91-1"},
               "verify": {"evidence_artifact": f"acl-delivery-evidence-91-{verify_attempt}"}}
    def selected(job):
        step = next(s for s in jobs[job]["steps"] if s.get("uses") == "actions/download-artifact@v4")
        expression = step["with"]["name"]
        import re
        match = re.fullmatch(r"\$\{\{ needs\.(resolve|verify)\.outputs\.(\w+) \}\}", expression)
        assert match, "A rerun must consume the actual producer output, never its own attempt"
        return outputs[match[1]][match[2]]
    assert selected("verify") in available and selected("record") in available
    assert selected("verify").endswith("-1") and record_attempt == 2
    upload = next(s for s in jobs["verify"]["steps"] if s.get("name") == "Keep isolated package acceptance and delivery evidence")
    assert "delivery/request.json" in upload["with"]["path"] and "delivery/evidence.json" in upload["with"]["path"]


def test_cloned_native_logs_bind_the_original_artifact_producer():
    # The latest native clone may be attempt2 while these actual bytes came from1.
    log = '2026-10-15T12:00:00Z TRACKER_DELIVERY_ARTIFACT {"name":"acl-delivery-evidence-91-1"}\n'
    assert driver.producer_artifact(log, 91) == "acl-delivery-evidence-91-1"
    with pytest.raises(ValueError): driver.producer_artifact(log, 92)
    with pytest.raises(ValueError): driver.producer_artifact(log + log, 91)
    with pytest.raises(ValueError): driver.producer_artifact("new verifier failed before acceptance", 91)


def test_manual_tag_verification_reuses_verify_steps_without_authorizing():
    automatic = yaml.safe_load((ROOT / ".github/workflows/complete-delivery.yml").read_text())
    text = (ROOT / ".github/workflows/verify-published-tag.yml").read_text()
    manual = yaml.safe_load(text)
    assert set(manual[True]) == {"workflow_dispatch"}
    inputs = manual[True]["workflow_dispatch"]["inputs"]
    assert inputs["tag"]["required"] is True and inputs["previous_tag"]["required"] is True
    assert manual["concurrency"] == automatic["concurrency"]
    assert manual["permissions"] == {"contents": "read"}
    before, after = automatic["jobs"]["verify"], manual["jobs"]["verify"]
    for key in ("name", "runs-on", "timeout-minutes", "env"):
        assert after[key] == before[key]
    def same(step):
        # Only the unused job-output line of the receipt step is left out.
        step = {k: v for k, v in step.items() if k != "id"}
        if "run" in step:
            step["run"] = "".join(line for line in step["run"].splitlines(True) if "GITHUB_OUTPUT" not in line)
        return step
    # The actual package checkout, dependencies, update-cycle tests, and
    # evidence retention remain identical. Only native mode's read-only emitter
    # may come from the trusted current main so an older real package can be
    # assessed without re-publishing it or changing its own install harness.
    name = "Emit the successful native delivery receipt"
    assert [same(s) for s in after["steps"] if s.get("name") != name] == [same(s) for s in before["steps"] if s.get("name") != name]
    emitter = next(s for s in after["steps"] if s.get("name") == name)
    assert emitter["env"] == {"TRACKER_NATIVE_WORKFLOW": "${{ vars.TRACKER_NATIVE_WORKFLOW }}"}
    assert "os.environ['GITHUB_SHA']+':scripts/acl_delivery_evidence.py'" in emitter["run"]
    assert 'if ($env:TRACKER_NATIVE_WORKFLOW)' in emitter["run"]
    assert '$emitter = "scripts/acl_delivery_evidence.py"' in emitter["run"]
    assert '--report packaging/windows/.artifacts/update-cycle-logs/report.json' in emitter["run"]
    # It never resolves, authorizes, publishes or records a delivery.
    for forbidden in ("tracker_delivery_receipt", "release.yml", "--apply", "contents: write", "workflow_run"):
        assert forbidden not in text


@pytest.fixture
def instruction_delivery(request_document, monkeypatch):
    request_document.update(schema_version=1, repository=driver.REPOSITORY,
        workflow="complete-delivery.yml", job="Verify published Windows package",
        authorization_sha256="f" * 64)
    original = copy.deepcopy(request_document)
    config = json.loads((ROOT / "tracker/config.json").read_text())
    config["process_instructions"]["schema_version"] = 2
    state = {"original": original, "request": request_document, "config": config,
             "current": "e" * 40, "local": "e" * 40, "calls": [], "resolved": [],
             "eligible": True, "existing": False, "error": False, "race": False}

    def api(path):
        if path.endswith("/git/ref/heads/main"):
            return {"object": {"sha": state["current"]}}
        if "/contents/tracker/config.json?ref=" in path:
            assert path.endswith(state["current"])
            return {"encoding": "base64", "content": base64.b64encode(json.dumps(config).encode()).decode()}
        if path.endswith("/actions/runs/123"):
            return dict(ci_for(original), head_repository={"full_name": driver.REPOSITORY})
        raise AssertionError("Unexpected actual API contract: " + path)

    def resolve(repo, product, ci_run, *, request, include_delivered=False):
        assert (repo, product, ci_run) == (driver.REPOSITORY, original["merge_sha"], 123)
        assert include_delivered is False, "Publication must use the strict instruction-chain path"
        state["resolved"].append((repo, product, ci_run))
        if state["error"]:
            raise ValueError("Only retained independently admitted instructions may follow the product")
        if state["race"]:
            state["current"] = "9" * 40
        return dict(copy.deepcopy(original), eligible=state["eligible"])

    monkeypatch.setattr(driver.receipt, "resolve", resolve)
    annotation = json.dumps({key: original[key] for key in ("batch_id", "issues", "target", "policy")}, sort_keys=True)
    state["note"] = "CI success https://github.com/" + driver.REPOSITORY + "/actions/runs/123\n" + annotation

    def execute(*args):
        state["calls"].append(args)
        if args[:2] == ("gh", "api"): return json.dumps(api(args[2]))
        if args == ("git", "rev-parse", "HEAD"): return state["local"]
        if args == ("git", "rev-parse", "origin/main"): return "e" * 40
        if args[1:3] == ("ls-remote", "origin"): return "existing" if state["existing"] else ""
        if args[1:3] == ("cat-file", "-t"): return "tag"
        if args[1:3] == ("cat-file", "-p"): return state["note"]
        if args[1] == "rev-parse": return original["merge_sha"]
        return ""
    state.update(api=api, execute=execute)
    return state


def test_original_native_ci_source_survives_later_main_checkout(instruction_delivery):
    state = instruction_delivery
    assert driver.ci_source(123, "a" * 40, request=state["api"]) == "a" * 40
    assert state["local"] == "e" * 40
    assert driver.ci_source(123, request=state["api"]) == "a" * 40


@pytest.mark.parametrize("change", [
    {"head_sha": "short"}, {"head_branch": "stage"}, {"event": "pull_request"},
    {"event": "workflow_run"}, {"path": ".github/workflows/other.yml"},
    {"status": "in_progress"}, {"conclusion": "failure"},
    {"head_repository": {"full_name": "foreign/repository"}},
])
def test_ci_source_refuses_wrong_or_unfinished_native_run(request_document, change):
    run = dict(ci_for(request_document), head_repository={"full_name": driver.REPOSITORY})
    run.update(change)
    with pytest.raises(ValueError): driver.ci_source(123, request=lambda _: run)


def test_ci_source_event_and_repository_cannot_substitute_the_original(instruction_delivery):
    with pytest.raises(ValueError, match="event"):
        driver.ci_source(123, "e" * 40, request=instruction_delivery["api"])
    with pytest.raises(ValueError, match="official"):
        driver.ci_source(123, repository="foreign/repository", request=lambda _: pytest.fail("foreign lookup"))


def test_admitted_instruction_continuation_tags_only_original_product_and_reuses_tag(instruction_delivery):
    state = instruction_delivery
    tag = driver.ensure_tag(state["request"], 123, execute=state["execute"])
    writes = [call for call in state["calls"] if "tag" in call and "-a" in call]
    assert len(writes) == 1 and writes[0][writes[0].index("-a") + 2] == "a" * 40
    assert state["resolved"] == [(driver.REPOSITORY, "a" * 40, 123)]
    state["existing"] = True
    assert driver.ensure_tag(state["request"], 123, execute=state["execute"]) == tag
    assert len([call for call in state["calls"] if "push" in call]) == 1
    assert not any("--force" in call for call in state["calls"])
    assert state["local"] == "e" * 40


@pytest.mark.parametrize("mode", ["schema1", "mixed", "ineligible", "race", "wrong-checkout"])
def test_unproven_continuation_never_writes_a_tag(instruction_delivery, mode):
    state = instruction_delivery
    if mode == "schema1": state["config"]["process_instructions"]["schema_version"] = 1
    if mode == "mixed": state["error"] = True
    if mode == "ineligible": state["eligible"] = False
    if mode == "race": state["race"] = True
    if mode == "wrong-checkout": state["local"] = "a" * 40
    with pytest.raises(ValueError): driver.ensure_tag(state["request"], 123, execute=state["execute"])
    assert not any("push" in call or "-a" in call for call in state["calls"])
    if mode == "schema1": assert state["resolved"] == []


@pytest.mark.parametrize("field,value", [
    ("target", "another target"), ("policy", "0" * 64), ("tree_sha", "0" * 40),
    ("authorization_sha256", "0" * 64), ("workflow", "other.yml"), ("job", "Another job"),
    ("issues", [925]), ("main_pr", 931), ("requested_at", "2026-10-16T07:00:00+00:00"),
    ("schema_version", True), ("extra", "unbound"),
])
def test_continuation_binds_the_entire_typed_original_request(instruction_delivery, field, value):
    state = instruction_delivery
    state["request"][field] = value
    with pytest.raises(ValueError, match="full original"):
        driver.ensure_tag(state["request"], 123, execute=state["execute"])
    assert not any("push" in call or "-a" in call for call in state["calls"])


@pytest.fixture
def publisher_instruction_delivery(instruction_delivery, monkeypatch):
    state = instruction_delivery
    jobs = json.loads((ROOT / "tests/fixtures/ci_reuse/ci_full_jobs.json").read_text())
    for job in jobs["jobs"]: job["run_id"] = 123
    def api(path):
        if path.endswith("/runs/123/jobs?filter=latest&per_page=100"): return jobs
        return state["api"](path)
    def git(*args):
        if args[:2] == ("cat-file", "-t"): return "tag"
        if args[:2] == ("cat-file", "-p"): return state["note"]
        if args == ("rev-parse", "origin/main"): return "e" * 40
        return "a" * 40
    monkeypatch.setattr(publisher, "_git", git)
    monkeypatch.setattr(publisher, "_gh", lambda *args: json.dumps(api(args[1])))
    return state


def test_publisher_keeps_original_tag_ci_and_full_matrix_after_docs(publisher_instruction_delivery):
    state = publisher_instruction_delivery
    reports = []
    assert publisher.verify_promotion(driver.release_tag(state["original"]), driver.REPOSITORY, reports.append) == "a" * 40
    assert state["resolved"] == [(driver.REPOSITORY, "a" * 40, 123)]
    assert reports and reports[0].endswith("/actions/runs/123")


@pytest.mark.parametrize("mode", ["schema1", "mixed", "race", "wrong-tag", "target", "extra", "duplicate", "missing"])
def test_publisher_refuses_unbound_docs_or_tag_authority(publisher_instruction_delivery, mode):
    state = publisher_instruction_delivery
    tag = driver.release_tag(state["original"])
    if mode == "schema1": state["config"]["process_instructions"]["schema_version"] = 1
    if mode == "mixed": state["error"] = True
    if mode == "race": state["race"] = True
    if mode == "wrong-tag": tag += "x"
    if mode == "target": state["note"] = state["note"].replace("stable installer", "other target")
    if mode == "extra": state["note"] = state["note"].replace('{"batch_id"', '{"extra":1,"batch_id"')
    if mode == "duplicate": state["note"] = state["note"].replace('{"batch_id"', '{"target":"stable installer","batch_id"')
    if mode == "missing": state["note"] = state["note"].split("\n")[0]
    with pytest.raises(ValueError): publisher.verify_promotion(tag, driver.REPOSITORY)
