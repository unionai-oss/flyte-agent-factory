"""Gemini processes get the git and SSH environment a Claude session gets (issue #203).

Seen live: a Gemini delegate failed `git fetch ... factory-state/...: Host key verification failed`, and the
coordinator started in `/home/flyte` with HOME a temporary Gemini home and no `GIT_SSH_COMMAND`. The
temporary HOME stays (it holds the Gemini login); the working directory, the git identity, the deploy key
and its host checking, and the factory's base directory are what a Claude session has.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
from pathlib import Path
from typing import Any, cast

import flyte
import pytest

from flyte_agent_factory import (
    _engine,
    _gemini,
    _gemini_credentials,
    _session_config,
    _session_setup,
    _state_bucket,
)
from flyte_agent_factory._gemini import GeminiAdapter
from tests.conftest import TEST_PROFILE, reload_agent

#: The command `_git.install_deploy_key` exports: the deploy key by path, and no host-key prompt.
SSH_COMMAND = "ssh -i /home/flyte/.ssh/deploy_key -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new"

#: What a slot's supervisor has exported (`_session_setup._export_runtime_env`) by the time a session starts.
SLOT_ENV = {
    "GIT_SSH_COMMAND": SSH_COMMAND,
    "GIT_AUTHOR_NAME": "Agent Factory",
    "GIT_AUTHOR_EMAIL": "gemini-smoke@agent-factory.localhost",
    "GIT_COMMITTER_NAME": "Agent Factory",
    "GIT_COMMITTER_EMAIL": "gemini-smoke@agent-factory.localhost",
    "GIT_TERMINAL_PROMPT": "0",
    "AGENT_FACTORY_WORKSPACE": "/home/flyte/state/workspace",
    "AGENT_FACTORY_BRIDGE_DIR": "/home/flyte/.claude-flyte/bridge",
    "HOME": "/home/flyte",
}

#: The variables git, ssh and the factory's own commands read to reach the workspace and state branches.
GIT_VARS = (
    "GIT_SSH_COMMAND",
    "GIT_AUTHOR_NAME",
    "GIT_AUTHOR_EMAIL",
    "GIT_COMMITTER_NAME",
    "GIT_COMMITTER_EMAIL",
    "GIT_TERMINAL_PROMPT",
    "AGENT_FACTORY_WORKSPACE",
    "AGENT_FACTORY_BRIDGE_DIR",
)


def test_the_cli_env_keeps_the_deploy_key_and_identity_and_its_own_home(tmp_path):
    home = tmp_path / "gemini-home"
    env = _gemini_credentials.process_env(SLOT_ENV, home)
    for name in GIT_VARS:
        assert env.get(name) == SLOT_ENV[name], name
    # Gemini keeps its own isolated home for the login...
    assert env["HOME"] == str(home)
    # ...and the factory's commands it runs still find the real base, not one under that home.
    assert env["AGENT_FACTORY_BASE"] == str(_session_config.BASE_DIR)
    assert not env["AGENT_FACTORY_BASE"].startswith(str(home))


def test_a_deployed_base_is_passed_through_unchanged(tmp_path):
    env = _gemini_credentials.process_env({**SLOT_ENV, "AGENT_FACTORY_BASE": "/srv/base"}, tmp_path)
    assert env["AGENT_FACTORY_BASE"] == "/srv/base"


def test_git_environment_matches_a_claude_session(tmp_path):
    """Parity: for the same pod, the Gemini CLI's git environment is the one a Claude session gets."""
    claude = _session_setup._session_env(dict(SLOT_ENV))
    gemini = _gemini_credentials.process_env(_session_setup._session_env(dict(SLOT_ENV)), tmp_path)
    assert {n: gemini.get(n) for n in GIT_VARS} == {n: claude.get(n) for n in GIT_VARS}


def _ssh_remote(tmp_path: Path) -> tuple[str, Path]:
    """A bare repository with a state branch, reachable only through the factory's `GIT_SSH_COMMAND`.

    The URL names a host that does not resolve, so plain ssh (what git falls back to without the variable)
    fails; the wrapper stands in for ssh with the deploy key and runs the remote side locally.
    """
    source = tmp_path / "source"
    subprocess.run(["git", "init", "-q", "-b", "main", str(source)], check=True, timeout=60)
    identity = {**os.environ, **{n: SLOT_ENV[n] for n in GIT_VARS if n.startswith("GIT_") and "SSH" not in n}}
    (source / "lease.json").write_text("{}\n")
    subprocess.run(["git", "-C", str(source), "add", "."], check=True, env=identity, timeout=60)
    subprocess.run(["git", "-C", str(source), "commit", "-qm", "state"], check=True, env=identity, timeout=60)
    bare = tmp_path / "remote.git"
    subprocess.run(["git", "clone", "-q", "--bare", str(source), str(bare)], check=True, timeout=60)
    subprocess.run(["git", "-C", str(bare), "branch", "factory-state/x", "main"], check=True, timeout=60)
    wrapper = tmp_path / "deploy-key-ssh"
    # ssh is called as `<command> [options] <host> <remote command>`: run the remote command here.
    wrapper.write_text('#!/bin/sh\nfor last; do :; done\nexec sh -c "$last"\n')
    wrapper.chmod(0o755)
    return f"ssh://factory-remote.invalid{bare}", wrapper


def test_a_git_fetch_of_the_state_branch_works_from_the_gemini_env(tmp_path):
    url, wrapper = _ssh_remote(tmp_path)
    clone = tmp_path / "clone"
    subprocess.run(["git", "init", "-q", str(clone)], check=True, timeout=60)
    env = _gemini_credentials.process_env(
        {**SLOT_ENV, "GIT_SSH_COMMAND": str(wrapper)}, tmp_path / "gemini-home"
    )
    fetched = subprocess.run(
        ["git", "-C", str(clone), "fetch", "-q", url, "+refs/heads/factory-state/x:refs/remotes/state/x"],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert fetched.returncode == 0, fetched.stderr
    shown = subprocess.run(
        ["git", "-C", str(clone), "show", "state/x:lease.json"],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert shown.stdout == "{}\n"


#: A stand-in `agy` that records where it ran and what git environment it had, then answers.
RECORDING_AGY = (
    "#!/usr/bin/env python3\n"
    "import json, os\n"
    "from pathlib import Path\n"
    "names = ['GIT_SSH_COMMAND', 'GIT_AUTHOR_EMAIL', 'AGENT_FACTORY_BASE', 'HOME']\n"
    "seen = {'cwd': os.getcwd(), **{n: os.environ.get(n) for n in names}}\n"
    "Path(os.environ['AGENT_FACTORY_WORKSPACE'], 'seen.json').write_text(json.dumps(seen))\n"
    "Path(os.environ['HOME'], '.gemini/antigravity-cli/antigravity-oauth-token').write_bytes(b'x')\n"
    "print(json.dumps({'event': 'result', 'result': {'status': 'SUCCESS', 'response': 'worked'}}))\n"
)


@pytest.fixture
def recording_agy(tmp_path, monkeypatch):
    cli = tmp_path / "agy"
    cli.write_text(RECORDING_AGY)
    cli.chmod(0o755)
    original = _gemini.GeminiProcess
    monkeypatch.setattr(_gemini, "GeminiProcess", lambda **kw: original(**{**kw, "command": str(cli)}))
    monkeypatch.setattr(_session_config, "STATE_ROOT", tmp_path / "state")
    for name, value in SLOT_ENV.items():
        if name != "HOME":
            monkeypatch.setenv(name, value)
    return cli


async def test_the_coordinator_starts_in_the_workspace_with_the_deploy_key(
    tmp_path, monkeypatch, recording_agy
):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    monkeypatch.setattr(_session_config, "WORKSPACE", workspace)
    monkeypatch.setenv("AGENT_FACTORY_WORKSPACE", str(workspace))
    # The supervisor's own cwd is not the workspace: in the pod it was /home/flyte.
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    store = _state_bucket.BucketStore(_state_bucket.open_adapter("memory://"))
    adapter = GeminiAdapter(
        (store, "account-a", lambda: b"secret", lambda _: None), containment_proof=lambda process: True
    )
    process = cast(
        Any,
        await adapter.start(
            candidates=[], timeline=None, model="", effort="", grant_env={}, stop=asyncio.Event()
        ),
    )
    try:
        assert Path(process.cwd) == workspace
        assert process.env["GIT_SSH_COMMAND"] == SSH_COMMAND
        assert process.env["HOME"] != os.environ.get("HOME")
    finally:
        await process.stop()


async def test_a_gemini_delegate_runs_in_its_work_dir_with_the_deploy_key(
    tmp_path, monkeypatch, recording_agy
):
    from tests.test_gemini_wiring import LIVE_LOGIN, LOGIN

    monkeypatch.setenv("AGENT_FACTORY_GEMINI_ACCOUNT", "account-a")
    monkeypatch.setenv("AGENT_FACTORY_GEMINI_SECRET", LOGIN)
    monkeypatch.setenv("AGENT_FACTORY_GEMINI_LOGIN", LIVE_LOGIN)
    store = _state_bucket.BucketStore(_state_bucket.open_adapter("memory://"), retries=100)
    monkeypatch.setattr("flyte_agent_factory._state_store.current", lambda **kwargs: store)
    adapter = GeminiAdapter(from_deploy=True, containment_proof=lambda process: True)
    monkeypatch.setitem(_engine.ADAPTERS, "gemini", adapter)
    work = tmp_path / "work"
    work.mkdir()
    answer = await _engine.run_worker(
        "gemini",
        work=work,
        base=tmp_path,
        bridge_dir=tmp_path / "bridge",
        brief="b",
        sealed=None,
        role="",
        model="",
        effort="",
        answer_only=True,
        verdict_followup=False,
        max_turns=0,
        partial_base="",
    )
    assert answer == "worked"
    seen = json.loads((work / "seen.json").read_text())
    assert Path(seen["cwd"]) == work
    assert seen["GIT_SSH_COMMAND"] == SSH_COMMAND
    assert seen["GIT_AUTHOR_EMAIL"]
    assert seen["AGENT_FACTORY_BASE"] == str(_session_config.BASE_DIR)
    assert not seen["AGENT_FACTORY_BASE"].startswith(seen["HOME"])


def test_the_subagent_pod_mounts_the_state_key_only_where_gemini_is_deployed(tmp_path, monkeypatch):
    """A Gemini delegate leases its account in the state store, so its pod needs the store's key."""
    from flyte_agent_factory import agent as agent_module

    profile = tmp_path / "gemini.toml"
    profile.write_text(TEST_PROFILE.read_text() + '\n[gemini]\naccount = "account-a"\n')

    def mounted() -> dict[str, str]:
        module = reload_agent(agent_module)
        return {s.key: s.as_env_var or "" for s in cast(list[flyte.Secret], module.subagent_env.secrets)}

    try:
        assert "deploy_key_x" not in mounted(), "no Gemini: the sub-agent pod gets no deploy key"
        monkeypatch.setenv("AGENT_FACTORY_PROFILE", str(profile))
        monkeypatch.setenv("AGENT_FACTORY_GEMINI_ACCOUNT", "account-a")
        assert mounted().get("deploy_key_x") == "GIT_DEPLOY_KEY"
    finally:
        monkeypatch.undo()
        reload_agent(agent_module)
