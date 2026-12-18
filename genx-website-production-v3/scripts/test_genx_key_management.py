from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from subprocess import CompletedProcess

import pytest


SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

import genx_key_management as key_store


def _load_script(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / filename)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


keygen = _load_script("genx_keygen", "genx-keygen.py")
keyset = _load_script("genx_keyset", "genx-keyset.py")


def test_keygen_stores_random_secrets_without_printing_values(tmp_path, capsys, monkeypatch):
    store = tmp_path / "secrets.json"
    monkeypatch.setattr(keygen, "SECRETS_FILE", store)
    monkeypatch.setattr(keygen, "save_secret", lambda kind, context: key_store.save_secret(kind, context, store))

    assert keygen.main(["master", "--context", "test vps", "--save"]) == 0

    captured = capsys.readouterr()
    record = json.loads(store.read_text(encoding="utf-8"))["master"][0]
    assert record["context"] == "test vps"
    assert key_store.validate_secret("master", record["value"])
    assert record["value"] not in captured.out


def test_key_store_appends_separate_kinds_and_reads_latest(tmp_path):
    store = tmp_path / "secrets.json"

    key_store.save_secret("master", "first", store)
    key_store.save_secret("master", "second", store)
    key_store.save_secret("operator", "operator", store)

    data = json.loads(store.read_text(encoding="utf-8"))
    assert len(data["master"]) == 2
    assert len(data["operator"]) == 1
    assert key_store.latest_secret("master", store) == data["master"][-1]["value"]
    assert key_store.latest_secret("operator", store) == data["operator"][-1]["value"]


def test_env_merge_preserves_other_settings_and_requires_rotation():
    original = b"# backend config\nMASTER_TOKEN=old-master\nOTHER=value\n"

    with pytest.raises(RuntimeError, match="--rotate"):
        key_store.merge_env_content(
            original,
            {"MASTER_TOKEN": "new-master"},
            allow_rotation=False,
        )

    updated = key_store.merge_env_content(
        original,
        {"MASTER_TOKEN": "new-master", "GENX_ENGINE_TOKEN": "new-operator"},
        allow_rotation=True,
    )
    assert updated == (
        b"# backend config\nMASTER_TOKEN=new-master\nOTHER=value\n"
        b"GENX_ENGINE_TOKEN=new-operator\n"
    )


def test_vps_secrets_are_sent_over_ssh_stdin_not_in_argv(monkeypatch):
    compile(keyset.REMOTE_SCRIPT, "genx-keyset-remote.py", "exec")
    secret = "genx_master_" + "a" * 64
    calls = []

    def fake_run(command, **kwargs):
        calls.append((command, kwargs))
        return CompletedProcess(
            command,
            0,
            stdout=json.dumps({
                "updated": ["MASTER_TOKEN"],
                "service": "restart_required",
            }),
            stderr="",
        )

    monkeypatch.setattr(keyset.subprocess, "run", fake_run)
    keyset._run_remote_update(
        "genx-vps",
        {"MASTER_TOKEN": secret},
        allow_rotation=True,
        restart=False,
    )

    command, kwargs = calls[0]
    assert secret not in " ".join(command)
    assert json.loads(kwargs["input"])["updates"]["MASTER_TOKEN"] == secret


def test_env_file_update_writes_private_values(tmp_path):
    env_file = tmp_path / ".env.local"
    env_file.write_text("OTHER_SETTING=kept\n", encoding="utf-8")

    key_store.write_env_file(
        env_file,
        {"GENX_MASTER_TOKEN": "genx_master_" + "b" * 64},
        allow_rotation=False,
    )

    content = env_file.read_text(encoding="utf-8")
    assert content.startswith("OTHER_SETTING=kept\n")
    assert "GENX_MASTER_TOKEN=genx_master_" in content
    if sys.platform != "win32":
        assert env_file.stat().st_mode & 0o077 == 0
