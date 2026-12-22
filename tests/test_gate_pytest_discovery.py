"""The fail-to-pass gate finds a pytest for a project with no `.venv` of its own (issue #202).

In the image the gate's interpreter (`/opt/venv/bin/python`) has no pytest; pytest lives in
`/opt/gate-tools/bin`, on PATH, which is where the Python test rule finds it. These tests rebuild that
shape: the gate's interpreter is a real Python without pytest, and the only pytest is one on PATH.
"""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from flyte_agent_factory import _gate_base, _gate_tests

#: The real interpreter running this suite has pytest; its `bin/` holds a `pytest` entry point.
_SUITE_BIN = Path(sys.executable).parent


@pytest.fixture
def no_pytest_python(tmp_path_factory):
    """A real interpreter that cannot import pytest, like the image's `/opt/venv/bin/python`."""
    venv = tmp_path_factory.mktemp("no-pytest") / "venv"
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(venv)], check=True, timeout=120)
    python = venv / "bin/python"
    probe = subprocess.run(
        [str(python), "-I", "-c", "import pytest"], capture_output=True, check=False, timeout=60
    )
    assert probe.returncode != 0, "the stand-in for the image's interpreter must lack pytest"
    return str(python)


def _forget_probes():
    # The probe is cached per interpreter path; each test asks afresh.
    probe = getattr(_gate_tests, "_has_pytest", None)
    if probe is not None:
        probe.cache_clear()


@pytest.fixture
def image_interpreter(monkeypatch, no_pytest_python):
    """The gate runs under an interpreter without pytest; `pytest` on PATH is the gate-tools one."""
    _forget_probes()
    monkeypatch.setattr(sys, "executable", no_pytest_python)
    yield no_pytest_python
    _forget_probes()


def _path(*dirs):
    return ":".join([*map(str, dirs), "/usr/bin", "/bin"])


def _stdlib_change(workspace):
    (workspace / "app/main.py").write_text("def answer():\n    return 2\n")
    (workspace / "app/test_main.py").write_text(
        "from main import answer\n\ndef test_answer():\n    assert answer() == 2\n"
    )
    return ["app/main.py", "app/test_main.py"]


def test_stdlib_project_without_venv_passes_eng004(project, image_interpreter, monkeypatch):
    workspace, base = project
    assert not (workspace / "app/.venv").exists()
    monkeypatch.setenv("PATH", _path(_SUITE_BIN))
    assert shutil.which("pytest") == str(_SUITE_BIN / "pytest")
    changes = _stdlib_change(workspace)
    code, result = _gate_tests.fail_to_pass(workspace, "app", base, changes, "change answer", "", "DONE")
    assert code == 0, result
    assert "head tests pass; base tests fail" in result
    assert "pytest is not installed" not in result


def test_no_pytest_anywhere_is_a_gate_tooling_error_not_a_project_failure(
    project, image_interpreter, monkeypatch, tmp_path
):
    workspace, base = project
    empty = tmp_path / "empty-bin"
    empty.mkdir()
    monkeypatch.setenv("PATH", _path(empty))
    assert shutil.which("pytest") is None
    changes = _stdlib_change(workspace)
    code, result = _gate_tests.fail_to_pass(workspace, "app", base, changes, "change answer", "", "DONE")
    assert code is _gate_base.Status.HARNESS_FAULT, (code, result)
    assert not code.fails and not code.blocks
    assert code.holds
    assert "gate tooling error" in result and "not the project's failure" in result


def test_a_venv_without_pytest_is_named_as_the_projects_environment(project, image_interpreter, monkeypatch):
    workspace, base = project
    venv = workspace / "app/.venv"
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(venv)], check=True, timeout=120)
    monkeypatch.setenv("PATH", _path(_SUITE_BIN))
    changes = _stdlib_change(workspace)
    code, result = _gate_tests.fail_to_pass(workspace, "app", base, changes, "change answer", "", "DONE")
    assert code is _gate_base.Status.HARNESS_FAULT, (code, result)
    assert "gate tooling error" in result
    assert "project's .venv has no pytest" in result
    assert "no project .venv" not in result


def test_resolution_uses_the_pytest_on_path_like_py005(tmp_path, image_interpreter, monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda command: "/opt/gate-tools/bin/" + command)
    assert _gate_tests.resolve_pytest_command(tmp_path) == ["/opt/gate-tools/bin/pytest"]


def test_resolution_keeps_the_gate_interpreter_when_it_has_pytest(tmp_path, monkeypatch):
    _forget_probes()
    monkeypatch.setattr(shutil, "which", lambda command: "/opt/gate-tools/bin/" + command)
    assert _gate_tests.resolve_pytest_command(tmp_path) == [sys.executable, "-m", "pytest"]


def test_resolution_prefers_the_project_venv(tmp_path, image_interpreter, monkeypatch):
    python = tmp_path / ".venv/bin/python"
    python.parent.mkdir(parents=True)
    python.touch()
    monkeypatch.setattr(shutil, "which", lambda command: "/opt/gate-tools/bin/" + command)
    assert _gate_tests.resolve_pytest_command(tmp_path) == [str(python), "-m", "pytest"]
