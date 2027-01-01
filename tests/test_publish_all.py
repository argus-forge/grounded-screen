"""The publish command, with fake publishers. No network and no real publish."""
from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "publish_all.py"


def _fake(path: Path, body: str) -> None:
    path.write_text(body, encoding="utf-8")
    path.chmod(0o755)


def _env(tmp: Path, **extra: str) -> dict[str, str]:
    env = os.environ.copy()
    for name in (
        "GS_GITHUB_CMD",
        "GS_PYPI_CMD",
        "GS_NPM_CMD",
        "GS_REGISTRY_CMD",
        "MCP_PUBLISHER",
        "MCP_PUBLISHER_BIN",
    ):
        env.pop(name, None)
    env["GS_WAIT_SLEEP"] = "0"
    env["GS_WAIT_S"] = "30"
    env.update(extra)
    env["PUBLISH_LOG"] = str(tmp / "calls.log")
    return env


def _run(env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT)],
        cwd=ROOT,
        text=True,
        capture_output=True,
        env=env,
        timeout=60,
    )


def test_publish_all_order_and_second_run(tmp_path: Path):
    log = tmp_path / "calls.log"
    mark = tmp_path / "once"
    _fake(
        tmp_path / "github",
        textwrap.dedent(
            f"""\
            #!/bin/sh
            printf '%s\\n' "github $*" >> "{log}"
            if [ -f "{mark}" ]; then
              echo "Everything up-to-date"
              exit 0
            fi
            echo published
            """
        ),
    )
    _fake(
        tmp_path / "pypi",
        textwrap.dedent(
            f"""\
            #!/bin/sh
            printf '%s\\n' "pypi $*" >> "{log}"
            if [ -f "{mark}" ]; then
              echo "File already exists" >&2
              exit 1
            fi
            echo uploaded
            """
        ),
    )
    _fake(
        tmp_path / "npm",
        textwrap.dedent(
            f"""\
            #!/bin/sh
            printf '%s\\n' "npm $*" >> "{log}"
            if [ -f "{mark}" ]; then
              echo "You cannot publish over the previously published versions" >&2
              exit 1
            fi
            echo published
            """
        ),
    )
    _fake(
        tmp_path / "registry",
        textwrap.dedent(
            f"""\
            #!/bin/sh
            printf '%s\\n' "registry $*" >> "{log}"
            if [ -f "{mark}" ]; then
              echo "already published" >&2
              exit 1
            fi
            touch "{mark}"
            echo published
            """
        ),
    )
    env = _env(
        tmp_path,
        GS_GITHUB_CMD=str(tmp_path / "github"),
        GS_PYPI_CMD=str(tmp_path / "pypi"),
        GS_NPM_CMD=str(tmp_path / "npm"),
        GS_REGISTRY_CMD=str(tmp_path / "registry"),
    )
    first = _run(env)
    assert first.returncode == 0, first.stdout + first.stderr
    assert "PUBLISHED 0.3.9 0.1.8" in first.stdout
    second = _run(env)
    assert second.returncode == 0, second.stdout + second.stderr
    lines = log.read_text(encoding="utf-8").splitlines()
    assert lines == [
        "github ",
        "pypi ",
        "npm ",
        "registry ",
        "github ",
        "pypi ",
        "npm ",
        "registry ",
    ]
    blob = log.read_text(encoding="utf-8").lower() + first.stdout.lower() + second.stdout.lower()
    for word in ("delete", "unpublish", "login"):
        assert word not in blob


def test_publish_all_waits_for_a_slow_registry(tmp_path: Path):
    log = tmp_path / "calls.log"
    state = tmp_path / "pypi-tries"
    _fake(tmp_path / "github", f"#!/bin/sh\nprintf '%s\\n' github >> '{log}'\n")
    _fake(
        tmp_path / "pypi",
        textwrap.dedent(
            f"""\
            #!/bin/sh
            printf '%s\\n' pypi >> "{log}"
            if [ ! -f "{state}" ]; then
              echo once > "{state}"
              echo "404 not found" >&2
              exit 1
            fi
            echo published
            """
        ),
    )
    _fake(tmp_path / "npm", f"#!/bin/sh\nprintf '%s\\n' npm >> '{log}'\n")
    _fake(tmp_path / "registry", f"#!/bin/sh\nprintf '%s\\n' registry >> '{log}'\n")
    env = _env(
        tmp_path,
        GS_GITHUB_CMD=str(tmp_path / "github"),
        GS_PYPI_CMD=str(tmp_path / "pypi"),
        GS_NPM_CMD=str(tmp_path / "npm"),
        GS_REGISTRY_CMD=str(tmp_path / "registry"),
    )
    result = _run(env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "waiting pypi" in result.stdout
    assert log.read_text(encoding="utf-8").splitlines() == ["github", "pypi", "pypi", "npm", "registry"]


def test_publish_all_stops_at_the_first_failure(tmp_path: Path):
    log = tmp_path / "calls.log"
    _fake(tmp_path / "github", f"#!/bin/sh\nprintf '%s\\n' github >> '{log}'\n")
    _fake(
        tmp_path / "pypi",
        f"#!/bin/sh\nprintf '%s\\n' pypi >> '{log}'\necho forbidden >&2\nexit 1\n",
    )
    _fake(tmp_path / "npm", f"#!/bin/sh\nprintf '%s\\n' npm >> '{log}'\n")
    _fake(tmp_path / "registry", f"#!/bin/sh\nprintf '%s\\n' registry >> '{log}'\n")
    env = _env(
        tmp_path,
        GS_GITHUB_CMD=str(tmp_path / "github"),
        GS_PYPI_CMD=str(tmp_path / "pypi"),
        GS_NPM_CMD=str(tmp_path / "npm"),
        GS_REGISTRY_CMD=str(tmp_path / "registry"),
    )
    result = _run(env)
    assert result.returncode != 0
    assert "STOPPED pypi" in result.stdout
    assert log.read_text(encoding="utf-8").splitlines() == ["github", "pypi"]


def test_publish_all_redacts_publisher_output(tmp_path: Path):
    token = "npm_" + "a" * 20
    _fake(tmp_path / "github", f"#!/bin/sh\necho {token}\necho 'password=sekretvalue'\n")
    _fake(tmp_path / "pypi", "#!/bin/sh\necho uploaded\n")
    _fake(tmp_path / "npm", "#!/bin/sh\necho published\n")
    _fake(tmp_path / "registry", "#!/bin/sh\necho published\n")
    env = _env(
        tmp_path,
        GS_GITHUB_CMD=str(tmp_path / "github"),
        GS_PYPI_CMD=str(tmp_path / "pypi"),
        GS_NPM_CMD=str(tmp_path / "npm"),
        GS_REGISTRY_CMD=str(tmp_path / "registry"),
        NPM_TOKEN=token,
    )
    result = _run(env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert token not in result.stdout
    assert token not in result.stderr
    assert "sekretvalue" not in result.stdout
    assert "<redacted>" in result.stdout
