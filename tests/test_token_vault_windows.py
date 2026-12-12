"""Real Windows DPAPI for the token vault (ACL-1358). The logic tests live in test_token_vault.py."""
from __future__ import annotations

import json

import pytest

from config import paths, token_vault

pytestmark = pytest.mark.windows_only(reason="real Windows DPAPI (crypt32 CryptProtectData)")

SECRET = "eyJ-secret-automation-token-value-1234567890"
GOOGLE = {"refresh_token": "1//refresh-secret-value-xyz", "client_id": "cid", "client_secret": "csecret-value-1"}


def test_real_dpapi_round_trip_is_user_bound_ciphertext():
    sealed = token_vault.encode_env_value(SECRET)
    assert sealed.startswith("dpapi:v1:") and SECRET not in sealed
    assert token_vault.decode_env_value(sealed) == SECRET
    with pytest.raises(token_vault.VaultError):
        token_vault.decode_env_value("dpapi:v1:AAAA")


def test_real_dpapi_migrate_then_unprotect_restores_the_exact_files(tmp_path, monkeypatch):
    config = tmp_path / "ACL"
    config.mkdir()
    monkeypatch.setenv("ACL_CONFIG_DIR", str(config))
    monkeypatch.delenv("GSHEET_OAUTH_TOKEN", raising=False)
    (config / ".env").write_text(f'KEEP=1\nMULTILOGIN_AUTOMATION_TOKEN_A="{SECRET}"\n', encoding="utf-8")
    original = json.dumps(GOOGLE)
    (config / "token_accounts.json").write_text(original, encoding="utf-8")

    assert paths.protect_machine_secrets()
    assert SECRET.encode() not in (config / ".env").read_bytes()
    assert b"refresh-secret" not in (config / "token_accounts.json").read_bytes()

    assert paths.unprotect_machine_secrets()
    assert SECRET in (config / ".env").read_text(encoding="utf-8")
    assert (config / "token_accounts.json").read_text(encoding="utf-8") == original


def test_plain_acm_prod_token_is_encrypted_on_first_load(tmp_path, monkeypatch):
    """ACL-3189: the PROD Limited_QA token written plain by the owner is DPAPI-protected at the next start."""
    fake = "p" * 20 + "FAKEPRODTOKEN" + "q" * 20
    config = tmp_path / "ACL"
    config.mkdir()
    monkeypatch.setenv("ACL_CONFIG_DIR", str(config))
    monkeypatch.delenv("GSHEET_OAUTH_TOKEN", raising=False)
    (config / ".env").write_text(f"ACL_LIMITED_QA_ENV=prod\nACM_PROD_TOKEN={fake}\n", encoding="utf-8")

    assert paths.protect_machine_secrets()
    raw = (config / ".env").read_bytes()
    assert fake.encode() not in raw and b"FAKEPRODTOKEN" not in raw
    line = next(x for x in raw.decode("utf-8").splitlines() if x.startswith("ACM_PROD_TOKEN="))
    assert line.split("=", 1)[1].strip().strip('"').startswith(token_vault.ENV_PREFIX)
    assert token_vault.decode_env_value(line.split("=", 1)[1].strip().strip('"')) == fake
    assert "ACL_LIMITED_QA_ENV=prod" in raw.decode("utf-8")  # the plain setting stays plain
    backups = list((config / token_vault.BACKUP_DIR_NAME).glob(".env.*"))
    assert backups and all(b"FAKEPRODTOKEN" not in b.read_bytes() for b in backups)
