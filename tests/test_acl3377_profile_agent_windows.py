"""Current-user Windows protection and installed-mode synthetic handoff."""
import hashlib
import json
import pytest
from src import profile_agent as agent
from tests.test_acl3375_profile_ownership import GRANT

pytestmark = pytest.mark.windows_only(reason="Windows DPAPI protects the enrollment for the current user")


def test_enroll_once_and_selftest(tmp_path,monkeypatch,capsys):
    path=tmp_path/"enrollment"
    values=iter(["https://hub.example.test",GRANT.actor,"fixture"])
    monkeypatch.setattr("builtins.input",lambda _:next(values))
    agent.enroll(path)
    config=json.loads(agent.token_vault.unprotect_bytes(path.read_bytes()))
    assert config["key"].encode() not in path.read_bytes()
    output=capsys.readouterr().out
    assert config["key"] not in output
    assert hashlib.sha256(config["key"].encode()).hexdigest() in output
    with pytest.raises(ValueError):
        agent.enroll(path)
    assert agent.self_test()==0
