"""Release artifact gate: the wheel must allow the deliberate empty py.typed."""

import io
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CHECK = ROOT / "scripts" / "check_dist.py"


def _wheel_with(entries: dict[str, bytes], version: str = "9.9.9") -> bytes:
    """Build an in-memory wheel carrying the required set plus ``entries``."""
    dist_info = f"zenagent_py-{version}.dist-info"
    required = {
        "zenagent/__init__.py": b"x = 1\n",
        "zenagent/cli/main.py": b"x = 1\n",
        "zenagent/cli/tui/app.py": b"x = 1\n",
        "zenagent/app/runtime/core.py": b"x = 1\n",
        "zenagent/agent/agent.py": b"x = 1\n",
        "zenagent/tools/web/providers.py": b"x = 1\n",
        "zenagent/settings.py": b"x = 1\n",
        f"{dist_info}/METADATA": (
            f"Metadata-Version: 2.1\nName: zenagent-py\nVersion: {version}\n"
            "Requires-Python: >=3.11\nProvides-Extra: cli\n"
            "Requires-Dist: textual\n"
        ).encode(),
        f"{dist_info}/entry_points.txt": b"[console_scripts]\nzen = zenagent.cli.main:main\n",
    }
    required.update(entries)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in required.items():
            zf.writestr(name, data)
    return buf.getvalue()


def _write_sdist(path: Path, version: str) -> None:
    """A minimal valid sdist so the wheel assertions are the one under test."""
    names = ("pyproject.toml", "README.md", "zenagent/__init__.py", "zenagent/cli/tui/app.py")
    with tarfile.open(path, "w:gz") as tf:
        for name in names:
            data = b"x\n"
            info = tarfile.TarInfo(f"zenagent_py-{version}/{name}")
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))


def _run_check(tmp_path, wheel_bytes: bytes, version: str = "9.9.9"):
    wheel = tmp_path / f"zenagent_py-{version}-py3-none-any.whl"
    wheel.write_bytes(wheel_bytes)
    sdist = tmp_path / f"zenagent_py-{version}.tar.gz"
    _write_sdist(sdist, version)
    return subprocess.run(
        [sys.executable, str(CHECK), str(wheel), str(sdist), version],
        capture_output=True,
        text=True,
        check=False,
    )


def test_empty_py_typed_marker_is_allowed(tmp_path):
    result = _run_check(tmp_path, _wheel_with({"zenagent/py.typed": b""}))
    assert result.returncode == 0, result.stderr
    assert "py.typed" not in result.stderr


def test_other_empty_files_are_still_flagged(tmp_path):
    result = _run_check(tmp_path, _wheel_with({"zenagent/py.typed": b"", "zenagent/oops.py": b""}))
    assert result.returncode != 0
    assert "empty files" in result.stderr
    assert "zenagent/oops.py" in result.stderr


def test_built_wheel_passes_the_gate(tmp_path):
    if subprocess.run(["which", "uv"], capture_output=True, check=False).returncode != 0:
        pytest.skip("uv is not on PATH")
    build = subprocess.run(
        ["uv", "build", "--out-dir", str(tmp_path)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert build.returncode == 0, build.stderr
    wheels = sorted(tmp_path.glob("*.whl"))
    sdists = sorted(tmp_path.glob("*.tar.gz"))
    assert wheels and sdists
    version = wheels[0].name.split("-")[1]
    result = subprocess.run(
        [sys.executable, str(CHECK), str(wheels[0]), str(sdists[0]), version],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
