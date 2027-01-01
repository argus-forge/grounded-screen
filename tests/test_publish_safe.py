"""Publish commands against a local bare repository.

GS_TEST_ARTIFACTS is the directory of the tested wheel, sdist, and tarball.
GitHub is a bare repository on disk. PyPI and npm are local fakes and start
absent. Nothing here logs in, uploads to a public index, or calls a public registry.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import publish_order as po  # noqa: E402

WHEEL = "grounded_screen-0.3.9-py3-none-any.whl"
SDIST = "grounded_screen-0.3.9.tar.gz"
NPM = "grounded-screen-0.1.8.tgz"
SECRET = "registry-parent-secret"
MARKER = "registry-token-do-not-print"
OLD_MAIN = "740167105b698e72fb3307a623c2271d7efcff67"


def write_exe(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)


class PublishSafeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        artifacts = Path(os.environ["GS_TEST_ARTIFACTS"])
        cls.wheel = artifacts / WHEEL
        cls.sdist = artifacts / SDIST
        cls.npm = artifacts / NPM
        for path in (cls.wheel, cls.sdist, cls.npm):
            if not path.is_file():
                raise AssertionError("missing tested file")

    def plan_env(self, tmp: Path, **overrides: str) -> dict[str, str]:
        bomb = tmp / "bomb"
        write_exe(bomb, "#!/bin/sh\necho BOMB\nexit 99\n")
        env = os.environ.copy()
        for key in (
            "GITHUB_TOKEN",
            "GH_TOKEN",
            "MCP_GITHUB_TOKEN",
            "NPM_TOKEN",
            "NODE_AUTH_TOKEN",
            "MCP_PRIVATE_KEY",
            "GS_WHEEL_SHA256",
            "GS_SDIST_SHA256",
            "GS_NPM_SHA256",
        ):
            env.pop(key, None)
        env.update(
            {
                "GS_GITHUB_PUSH": str(bomb),
                "GS_GITHUB_READ": str(bomb),
                "GS_PYPI_UPLOAD": str(bomb),
                "GS_PYPI_READ": str(bomb),
                "GS_NPM_PUBLISH": str(bomb),
                "GS_NPM_READ": str(bomb),
                "GS_WAIT_SLEEP": "0",
                "GS_WAIT_S": "600",
            }
        )
        env.update(overrides)
        return env

    def run_packages(self, env: dict[str, str], extra: list[str] | None = None) -> subprocess.CompletedProcess[str]:
        cmd = [
            sys.executable,
            str(ROOT / "scripts" / "publish_order.py"),
            *(extra or []),
            "--wheel",
            str(self.wheel),
            "--sdist",
            str(self.sdist),
            "--npm",
            str(self.npm),
        ]
        return subprocess.run(cmd, cwd=ROOT, env=env, text=True, capture_output=True, timeout=30)

    def git(self, *args: str) -> str:
        proc = subprocess.run(["git", *args], text=True, capture_output=True)
        if proc.returncode != 0:
            raise AssertionError(proc.stdout + proc.stderr)
        return proc.stdout

    def bare_ref(self, bare: Path, ref: str) -> str:
        proc = subprocess.run(
            ["git", "--git-dir", str(bare), "rev-parse", "--verify", "-q", ref],
            text=True,
            capture_output=True,
        )
        if proc.returncode != 0:
            return ""
        return proc.stdout.strip()

    def make_release_repo(self, tmp: Path) -> tuple[Path, Path, Path, str]:
        bare = tmp / "bare.git"
        repo = tmp / "repo"
        elsewhere = tmp / "stand"
        elsewhere.mkdir()
        head = subprocess.check_output(["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True).strip()
        self.git("init", "--bare", str(bare))
        self.git("--git-dir", str(bare), "symbolic-ref", "HEAD", "refs/heads/main")
        self.git("init", str(repo))
        self.git("-C", str(repo), "fetch", "--no-tags", str(ROOT), head)
        self.git("-C", str(repo), "checkout", "--detach", head)
        script = repo / "scripts" / "publish_order.py"
        script.write_bytes((ROOT / "scripts" / "publish_order.py").read_bytes())
        self.git("-C", str(repo), "remote", "add", "origin", str(bare))
        self.git("-C", str(repo), "push", "origin", OLD_MAIN + ":refs/heads/main")
        self.git("-C", str(repo), "fetch", "origin")
        hook = bare / "hooks" / "post-receive"
        write_exe(hook, "#!/bin/sh\nprintf 'push\\n' >> " + str(tmp / "pushes") + "\n")
        return repo, bare, elsewhere, head

    def absent_reads(self, tmp: Path) -> dict[str, str]:
        pypi = tmp / "pypi-read"
        npm = tmp / "npm-read"
        write_exe(
            pypi,
            "#!/bin/sh\nif [ -f " + str(tmp / "pypi-state") + " ]; then cat " + str(tmp / "pypi-state") + "; else echo absent; fi\n",
        )
        write_exe(
            npm,
            "#!/bin/sh\nif [ -f " + str(tmp / "npm-state") + " ]; then cat " + str(tmp / "npm-state") + "; else echo absent; fi\n",
        )
        return {"GS_PYPI_READ": str(pypi), "GS_NPM_READ": str(npm)}

    def arm_uploads(self, tmp: Path) -> dict[str, str]:
        calls = tmp / "calls"
        write_exe(
            tmp / "pypi-upload",
            "#!/bin/sh\nprintf 'pypi\\n' >> "
            + str(calls)
            + "\nprintf 'wheel "
            + po.PINS["wheel"][1]
            + "\\nsdist "
            + po.PINS["sdist"][1]
            + "\\n' > "
            + str(tmp / "pypi-state")
            + "\nexit 0\n",
        )
        write_exe(
            tmp / "npm-pub",
            "#!/bin/sh\nprintf 'npm\\n' >> "
            + str(calls)
            + "\nprintf 'tarball "
            + po.PINS["npm"][1]
            + "\\n' > "
            + str(tmp / "npm-state")
            + "\nexit 0\n",
        )
        return {"GS_PYPI_UPLOAD": str(tmp / "pypi-upload"), "GS_NPM_PUBLISH": str(tmp / "npm-pub")}

    def run_repo(self, repo: Path, elsewhere: Path, env: dict[str, str], extra: list[str] | None = None):
        cmd = [
            sys.executable,
            str(repo / "scripts" / "publish_order.py"),
            *(extra or []),
            "--wheel",
            str(self.wheel),
            "--sdist",
            str(self.sdist),
            "--npm",
            str(self.npm),
        ]
        return subprocess.run(cmd, cwd=elsewhere, env=env, text=True, capture_output=True, timeout=60)

    def release_env(self, tmp: Path, **overrides: str) -> dict[str, str]:
        env = self.plan_env(tmp, **self.absent_reads(tmp), **overrides)
        env.pop("GS_GITHUB_READ", None)
        env.pop("GS_GITHUB_PUSH", None)
        env["GIT_TERMINAL_PROMPT"] = "0"
        return env

    def matching_reads(self, tmp: Path) -> dict[str, str]:
        github = tmp / "github-read"
        pypi = tmp / "pypi-read"
        npm = tmp / "npm-read"
        sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
        write_exe(
            github,
            "#!/bin/sh\nprintf '%s\\trefs/heads/main\\n%s\\trefs/tags/v0.3.9\\n' "
            + repr(sha)[1:-1]
            + " "
            + repr(sha)[1:-1]
            + "\n",
        )
        write_exe(
            pypi,
            "#!/bin/sh\nprintf 'wheel %s\\nsdist %s\\n' "
            + po.PINS["wheel"][1]
            + " "
            + po.PINS["sdist"][1]
            + "\n",
        )
        write_exe(npm, "#!/bin/sh\nprintf 'tarball %s\\n' " + po.PINS["npm"][1] + "\n")
        return {
            "GS_GITHUB_READ": str(github),
            "GS_PYPI_READ": str(pypi),
            "GS_NPM_READ": str(npm),
        }

    def test_source_reads_check_option(self):
        packages = (ROOT / "scripts" / "publish_order.py").read_text(encoding="utf-8")
        registry = (ROOT / "scripts" / "registry_publish.py").read_text(encoding="utf-8")
        shell = (ROOT / "scripts" / "registry_publish.sh").read_text(encoding="utf-8")
        self.assertIn('add_argument("--check"', packages)
        self.assertIn("if args.check:", packages)
        self.assertIn('args == ["--check"]', registry)
        self.assertIn('"--check"', shell)
        for text in (packages, registry):
            self.assertNotIn("identical", text)
            self.assertNotIn("pending", text)
            self.assertNotIn('"409"', text)
            self.assertNotIn("'409'", text)

    def test_check_changes_nothing(self):
        tmp = Path(tempfile.mkdtemp(prefix="gs-check-"))
        repo, bare, elsewhere, _head = self.make_release_repo(tmp)
        env = self.release_env(tmp)
        proc = self.run_repo(repo, elsewhere, env, ["--check"])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("option --check", proc.stdout)
        self.assertIn("changes none", proc.stdout)
        self.assertIn("github would push", proc.stdout)
        self.assertIn("pypi would push", proc.stdout)
        self.assertIn("npm would push", proc.stdout)
        self.assertIn("tag v0.3.9", proc.stdout)
        self.assertIn(po.PINS["wheel"][1], proc.stdout)
        self.assertIn(po.PINS["npm"][1], proc.stdout)
        self.assertNotIn("PACKAGES LIVE", proc.stdout)
        self.assertNotIn("BOMB", proc.stdout + proc.stderr)
        self.assertEqual(proc.stderr, "")
        self.assertEqual(self.bare_ref(bare, "refs/heads/main"), OLD_MAIN)
        self.assertEqual(self.bare_ref(bare, "refs/tags/v0.3.9"), "")
        self.assertFalse((tmp / "pushes").exists())
        self.assertFalse((elsewhere / ".git").exists())

    def test_bare_main_from_another_folder(self):
        tmp = Path(tempfile.mkdtemp(prefix="gs-bare-"))
        repo, bare, elsewhere, head = self.make_release_repo(tmp)
        env = self.release_env(tmp, **self.arm_uploads(tmp))
        self.assertFalse((elsewhere / ".git").exists())
        first = self.run_repo(repo, elsewhere, env)
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        self.assertIn("PACKAGES LIVE", first.stdout)
        self.assertNotIn("BOMB", first.stdout + first.stderr)
        self.assertEqual(self.bare_ref(bare, "refs/heads/main"), head)
        self.assertEqual(self.bare_ref(bare, "refs/tags/v0.3.9"), head)
        self.assertEqual((tmp / "pushes").read_text(encoding="utf-8").count("push"), 1)
        ancestor = subprocess.run(
            ["git", "--git-dir", str(bare), "merge-base", "--is-ancestor", OLD_MAIN, "refs/heads/main"]
        )
        self.assertEqual(ancestor.returncode, 0)
        calls = (tmp / "calls").read_text(encoding="utf-8")
        self.assertEqual(calls.count("pypi"), 1)
        self.assertEqual(calls.count("npm"), 1)
        second = self.run_repo(repo, elsewhere, env)
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        self.assertIn("github already done", second.stdout)
        self.assertIn("pypi already", second.stdout)
        self.assertIn("npm already", second.stdout)
        self.assertEqual((tmp / "pushes").read_text(encoding="utf-8").count("push"), 1)
        self.assertEqual((tmp / "calls").read_text(encoding="utf-8").count("pypi"), 1)
        self.assertEqual((tmp / "calls").read_text(encoding="utf-8").count("npm"), 1)
        subprocess.check_call(["git", "--git-dir", str(bare), "update-ref", "refs/tags/v0.3.9", OLD_MAIN])
        tagged = self.run_repo(repo, elsewhere, env)
        self.assertEqual(tagged.returncode, 1, tagged.stdout + tagged.stderr)
        self.assertIn("github would stop", tagged.stdout)
        self.assertIn("FAILED github stop", tagged.stdout)
        self.assertNotIn("PACKAGES LIVE", tagged.stdout)
        self.assertEqual(self.bare_ref(bare, "refs/heads/main"), head)
        self.assertEqual(self.bare_ref(bare, "refs/tags/v0.3.9"), OLD_MAIN)
        self.assertEqual((tmp / "pushes").read_text(encoding="utf-8").count("push"), 1)
        subprocess.check_call(["git", "--git-dir", str(bare), "update-ref", "refs/tags/v0.3.9", head])
        mover = tmp / "mover"
        subprocess.check_call(["git", "clone", "--quiet", str(bare), str(mover)])
        moved_env = os.environ.copy()
        moved_env.update(
            {
                "GIT_AUTHOR_NAME": "Publish Test",
                "GIT_AUTHOR_EMAIL": "publish-test@example.com",
                "GIT_COMMITTER_NAME": "Publish Test",
                "GIT_COMMITTER_EMAIL": "publish-test@example.com",
            }
        )
        moved = subprocess.run(
            ["git", "-C", str(mover), "commit", "--allow-empty", "-m", "moved on"],
            text=True,
            capture_output=True,
            env=moved_env,
        )
        self.assertEqual(moved.returncode, 0, moved.stdout + moved.stderr)
        pushed = subprocess.run(
            ["git", "-C", str(mover), "push", "origin", "HEAD:refs/heads/main"],
            text=True,
            capture_output=True,
        )
        self.assertEqual(pushed.returncode, 0, pushed.stdout + pushed.stderr)
        moved_sha = subprocess.check_output(["git", "-C", str(mover), "rev-parse", "HEAD"], text=True).strip()
        before = (tmp / "pushes").read_text(encoding="utf-8").count("push")
        third = self.run_repo(repo, elsewhere, env)
        self.assertEqual(third.returncode, 1, third.stdout + third.stderr)
        self.assertIn("github would stop", third.stdout)
        self.assertIn("FAILED github stop", third.stdout)
        self.assertNotIn("PACKAGES LIVE", third.stdout)
        self.assertEqual(self.bare_ref(bare, "refs/heads/main"), moved_sha)
        self.assertNotEqual(moved_sha, head)
        self.assertEqual(self.bare_ref(bare, "refs/tags/v0.3.9"), head)
        self.assertEqual((tmp / "pushes").read_text(encoding="utf-8").count("push"), before)
        self.assertEqual((tmp / "calls").read_text(encoding="utf-8").count("pypi"), 1)

    def test_failure_text_with_409_is_not_done(self):
        tmp = Path(tempfile.mkdtemp(prefix="gs-409-"))
        upload = tmp / "pypi-upload"
        write_exe(upload, "#!/bin/sh\necho 'status 409 from the upload'\nexit 1\n")
        env = self.plan_env(tmp, GS_PYPI_UPLOAD=str(upload), **self.matching_reads(tmp))
        absent = tmp / "pypi-absent"
        write_exe(absent, "#!/bin/sh\necho absent\n")
        env["GS_PYPI_READ"] = str(absent)
        proc = self.run_packages(env)
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("status 409 from the upload", proc.stdout)
        self.assertIn("FAILED pypi upload", proc.stdout)
        self.assertNotIn("PACKAGES LIVE", proc.stdout)
        self.assertNotIn("BOMB", proc.stdout)

    def test_slow_npm_then_same_hash(self):
        tmp = Path(tempfile.mkdtemp(prefix="gs-slow-"))
        state = tmp / "reads"
        state.write_text("0", encoding="utf-8")
        reads = self.matching_reads(tmp)
        npm_read = tmp / "npm-slow"
        write_exe(
            npm_read,
            "#!/bin/sh\nn=$(cat "
            + str(state)
            + ")\nn=$((n+1))\necho \"$n\" > "
            + str(state)
            + "\nif [ \"$n\" -lt 4 ]; then echo absent; exit 0; fi\nprintf 'tarball %s\\n' "
            + po.PINS["npm"][1]
            + "\n",
        )
        npm_pub = tmp / "npm-pub"
        write_exe(npm_pub, "#!/bin/sh\nexit 0\n")
        reads["GS_NPM_READ"] = str(npm_read)
        env = self.plan_env(tmp, GS_NPM_PUBLISH=str(npm_pub), **reads)
        proc = self.run_packages(env)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(proc.stdout.count("waiting npm"), 2)
        self.assertIn("PACKAGES LIVE", proc.stdout)
        self.assertLess(int(state.read_text(encoding="utf-8")), 10)

    def test_second_run_skips_commands(self):
        tmp = Path(tempfile.mkdtemp(prefix="gs-again-"))
        calls = tmp / "calls"
        write_exe(calls, "#!/bin/sh\necho called >> " + str(tmp / "log") + "\nexit 0\n")
        env = self.plan_env(
            tmp,
            GS_GITHUB_PUSH=str(calls),
            GS_PYPI_UPLOAD=str(calls),
            GS_NPM_PUBLISH=str(calls),
            **self.matching_reads(tmp),
        )
        proc = self.run_packages(env)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("github already", proc.stdout)
        self.assertIn("pypi already", proc.stdout)
        self.assertIn("npm already", proc.stdout)
        self.assertIn("PACKAGES LIVE", proc.stdout)
        self.assertFalse((tmp / "log").exists())

    def test_stop_then_new_run(self):
        tmp = Path(tempfile.mkdtemp(prefix="gs-stop-"))
        calls = tmp / "calls"
        calls.write_text("", encoding="utf-8")
        github_state = tmp / "github-state"
        github_state.write_text("absent\n", encoding="utf-8")
        pypi_state = tmp / "pypi-state"
        pypi_n = tmp / "pypi-n"
        pypi_n.write_text("0", encoding="utf-8")
        sha_line = "printf '%s\\trefs/heads/main\\n%s\\trefs/tags/v0.3.9\\n'"
        write_exe(
            tmp / "github-push",
            "#!/bin/sh\necho push >> "
            + str(calls)
            + "\nsha=\"${1%%:*}\"\n"
            + sha_line
            + " \"$sha\" \"$sha\" > "
            + str(github_state)
            + "\nexit 0\n",
        )
        write_exe(tmp / "github-read", "#!/bin/sh\ncat " + str(github_state) + "\n")
        write_exe(
            tmp / "pypi-upload",
            "#!/bin/sh\necho pypi >> "
            + str(calls)
            + "\nn=$(cat "
            + str(pypi_n)
            + ")\nn=$((n+1))\necho \"$n\" > "
            + str(pypi_n)
            + "\nif [ \"$n\" = 1 ]; then echo stopped; exit 1; fi\nprintf 'wheel %s\\nsdist %s\\n' "
            + po.PINS["wheel"][1]
            + " "
            + po.PINS["sdist"][1]
            + " > "
            + str(pypi_state)
            + "\nexit 0\n",
        )
        write_exe(
            tmp / "pypi-read",
            "#!/bin/sh\nif [ -f " + str(pypi_state) + " ]; then cat " + str(pypi_state) + "; else echo absent; fi\n",
        )
        npm_state = tmp / "npm-state"
        write_exe(
            tmp / "npm-pub",
            "#!/bin/sh\necho npm >> "
            + str(calls)
            + "\nprintf 'tarball %s\\n' "
            + po.PINS["npm"][1]
            + " > "
            + str(npm_state)
            + "\nexit 0\n",
        )
        write_exe(
            tmp / "npm-read",
            "#!/bin/sh\nif [ -f " + str(npm_state) + " ]; then cat " + str(npm_state) + "; else echo absent; fi\n",
        )
        env = self.plan_env(
            tmp,
            GS_GITHUB_PUSH=str(tmp / "github-push"),
            GS_GITHUB_READ=str(tmp / "github-read"),
            GS_PYPI_UPLOAD=str(tmp / "pypi-upload"),
            GS_PYPI_READ=str(tmp / "pypi-read"),
            GS_NPM_PUBLISH=str(tmp / "npm-pub"),
            GS_NPM_READ=str(tmp / "npm-read"),
        )
        first = self.run_packages(env)
        self.assertEqual(first.returncode, 1, first.stdout + first.stderr)
        self.assertIn("FAILED pypi upload", first.stdout)
        self.assertNotIn("npm", calls.read_text(encoding="utf-8"))
        self.assertEqual(calls.read_text(encoding="utf-8").count("push"), 1)
        second = self.run_packages(env)
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        self.assertIn("PACKAGES LIVE", second.stdout)
        text = calls.read_text(encoding="utf-8")
        self.assertEqual(text.count("push"), 1)
        self.assertEqual(text.count("pypi"), 2)
        self.assertEqual(text.count("npm"), 1)

    def test_wait_stops_at_ten_minutes(self):
        self.assertEqual(po.WAIT_S, 600)
        self.assertEqual(po.NPM_WAIT_S, 900)
        os.environ.pop("GS_WAIT_S", None)
        clock = {"now": 0.0}
        original = (po.time.monotonic, po.time.sleep)

        def monotonic():
            return clock["now"]

        def sleep_for(limit):
            def sleep(_seconds):
                clock["now"] = limit
            return sleep

        def run(step, limit):
            clock["now"] = 0.0
            po.time.sleep = sleep_for(limit)
            with self.assertRaises(SystemExit):
                with contextlib.redirect_stdout(io.StringIO()) as caught:
                    po.wait_until(lambda: "absent", step, True)
            return caught.getvalue()

        po.time.monotonic = monotonic
        try:
            npm_text = run("npm", 900.0)
            pypi_text = run("pypi", 600.0)
        finally:
            po.time.monotonic, po.time.sleep = original
        self.assertIn("FAILED npm waited", npm_text)
        self.assertIn("waiting npm", npm_text)
        self.assertIn("FAILED pypi waited", pypi_text)

    def test_npm_looks_for_the_tarball_file(self):
        saved = os.environ.pop("GS_NPM_READ", None)
        original = (po.fetch_json, po.file_sha256)

        def fetch(_url):
            return 404, {}

        def present(url):
            self.assertEqual(url, po.npm_tarball_url())
            return "file", po.PINS["npm"][1]

        def missing(_url):
            return "absent", ""

        po.fetch_json = fetch
        po.file_sha256 = present
        try:
            self.assertEqual(po.npm_view(po.PINS["npm"][1]), "match")
            po.file_sha256 = missing
            self.assertEqual(po.npm_view(po.PINS["npm"][1]), "absent")
        finally:
            po.fetch_json, po.file_sha256 = original
            if saved is not None:
                os.environ["GS_NPM_READ"] = saved

    def _registry_check(self, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", str(ROOT / "scripts" / "registry_publish.sh"), "--check"],
            cwd=ROOT,
            env=env,
            text=True,
            capture_output=True,
            timeout=30,
        )

    def test_registry_check_does_not_login(self):
        tmp = Path(tempfile.mkdtemp(prefix="gs-reg-check-"))
        fake = tmp / "publisher"
        write_exe(fake, "#!/bin/sh\necho BOMB\nexit 99\n")
        server = ThreadingHTTPServer(("127.0.0.1", 0), _RegistryHandler)
        server.force_absent = True
        server.state = {"schema": {"type": "object"}, "tools": ["extract_preview", "screen_preview"]}
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        port = server.server_address[1]
        base = f"http://127.0.0.1:{port}"
        env = os.environ.copy()
        env.update(
            {
                "MCP_PUBLISHER_BIN": str(fake),
                "REGISTRY_PYPI_URL": base + "/pypi",
                "REGISTRY_NPM_URL": base + "/npm",
                "REGISTRY_ENTRY_URL": base + "/entry",
                "REGISTRY_LIVE_URL": base + "/live",
            }
        )
        try:
            absent = self._registry_check(env)
            server.force_absent = False
            stopped = self._registry_check(env)
            server.entry_body = {"server": json.loads((ROOT / "server.json").read_text(encoding="utf-8"))}
            done = self._registry_check(env)
        finally:
            server.shutdown()
            server.server_close()
        self.assertEqual(absent.returncode, 0, absent.stdout + absent.stderr)
        self.assertIn("option --check", absent.stdout)
        self.assertIn("changes none", absent.stdout)
        self.assertIn("version 0.3.10", absent.stdout)
        self.assertIn("public description", absent.stdout)
        self.assertIn("public websiteUrl", absent.stdout)
        self.assertIn("publisher pin 1.8.68", absent.stdout)
        self.assertIn("login github", absent.stdout)
        self.assertIn("pypi would push", absent.stdout)
        self.assertIn("npm would push", absent.stdout)
        self.assertIn("registry would push", absent.stdout)
        self.assertNotIn("REGISTRY LIVE", absent.stdout)
        self.assertNotIn("BOMB", absent.stdout + absent.stderr)
        self.assertEqual(stopped.returncode, 1, stopped.stdout + stopped.stderr)
        self.assertIn("pypi already done", stopped.stdout)
        self.assertIn("npm already done", stopped.stdout)
        self.assertIn("registry would stop", stopped.stdout)
        self.assertNotIn("BOMB", stopped.stdout + stopped.stderr)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("registry already done", done.stdout)
        self.assertNotIn("BOMB", done.stdout + done.stderr)

    def test_missing_publisher(self):
        env = os.environ.copy()
        env["MCP_PUBLISHER_BIN"] = str(Path(tempfile.mkdtemp(prefix="gs-miss-")) / "missing-publisher")
        proc = subprocess.run(
            ["bash", str(ROOT / "scripts" / "registry_publish.sh")],
            cwd=ROOT,
            env=env,
            text=True,
            capture_output=True,
            timeout=30,
        )
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertEqual(proc.stdout, "FAILED publisher missing\n")
        self.assertEqual(proc.stderr, "")

    def test_registry_409_text_is_not_live(self):
        work = Path(tempfile.mkdtemp(prefix="gs-reg-409-"))
        log_path = work / "publisher.log"
        fake = work / "fake-publisher"
        write_exe(
            fake,
            """#!/usr/bin/env python3
import json, os, sys
log_path = os.environ.get("FAKE_LOG", "")
argv = sys.argv[1:]
record = {"argv": argv, "token_env": "yes" if os.environ.get("MCP_GITHUB_TOKEN") else "no"}
if log_path:
    with open(log_path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(record) + "\\n")
kind = argv[0] if argv else ""
if kind == "login":
    sys.stdout.write("To authenticate, please:\\n")
    raise SystemExit(0)
if kind == "publish":
    sys.stdout.write("registry-token-do-not-print\\n")
    sys.stdout.write("status 409 from the upload\\n")
    raise SystemExit(1)
if kind == "logout":
    raise SystemExit(0)
raise SystemExit(4)
""",
        )
        server = ThreadingHTTPServer(("127.0.0.1", 0), _RegistryHandler)
        server.entry_mode = "absent"
        server.state = {
            "schema": {"type": "object"},
            "tools": ["extract_preview", "screen_preview"],
        }
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        port = server.server_address[1]
        env = os.environ.copy()
        for key in ("GITHUB_TOKEN", "GH_TOKEN", "NPM_TOKEN", "NODE_AUTH_TOKEN", "MCP_PRIVATE_KEY"):
            env.pop(key, None)
        env.update(
            {
                "MCP_GITHUB_TOKEN": SECRET,
                "MCP_PUBLISHER_BIN": str(fake),
                "FAKE_LOG": str(log_path),
                "REGISTRY_PYTHON": sys.executable,
                "REGISTRY_SCHEMA_URL": f"http://127.0.0.1:{port}/schema",
                "REGISTRY_PYPI_URL": f"http://127.0.0.1:{port}/pypi",
                "REGISTRY_NPM_URL": f"http://127.0.0.1:{port}/npm",
                "REGISTRY_MCP_URL": f"http://127.0.0.1:{port}/mcp",
                "REGISTRY_ENTRY_URL": f"http://127.0.0.1:{port}/entry",
                "REGISTRY_READ_TRIES": "1",
                "REGISTRY_READ_WAIT": "0",
            }
        )
        try:
            proc = subprocess.run(
                ["bash", str(ROOT / "scripts" / "registry_publish.sh")],
                cwd=ROOT,
                env=env,
                text=True,
                capture_output=True,
                timeout=30,
            )
        finally:
            server.shutdown()
            server.server_close()
        combined = proc.stdout + proc.stderr
        self.assertNotIn(SECRET, combined)
        self.assertNotIn(MARKER, combined)
        self.assertIn("FAILED publish rejected", proc.stdout)
        self.assertNotIn("REGISTRY LIVE", proc.stdout)
        rows = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(rows[0]["argv"], ["login", "github"])
        self.assertEqual(rows[0]["token_env"], "no")
        self.assertEqual(rows[1]["argv"][0], "publish")
        self.assertEqual(rows[2]["argv"], ["logout"])
        self.assertEqual(proc.returncode, 1)

    def test_registry_different_record_stops(self):
        work = Path(tempfile.mkdtemp(prefix="gs-reg-stop-"))
        log_path = work / "publisher.log"
        fake = work / "fake-publisher"
        write_exe(
            fake,
            """#!/usr/bin/env python3
import json, os, sys
log_path = os.environ.get("FAKE_LOG", "")
argv = sys.argv[1:]
if log_path:
    with open(log_path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps({"argv": argv}) + "\\n")
if argv and argv[0] == "publish":
    sys.stdout.write("must-not-publish\\n")
raise SystemExit(0)
""",
        )
        server = ThreadingHTTPServer(("127.0.0.1", 0), _RegistryHandler)
        server.state = {"schema": {"type": "object"}, "tools": ["extract_preview", "screen_preview"]}
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        port = server.server_address[1]
        env = os.environ.copy()
        for key in ("GITHUB_TOKEN", "GH_TOKEN", "NPM_TOKEN", "NODE_AUTH_TOKEN", "MCP_PRIVATE_KEY"):
            env.pop(key, None)
        env.update(
            {
                "MCP_GITHUB_TOKEN": SECRET,
                "MCP_PUBLISHER_BIN": str(fake),
                "FAKE_LOG": str(log_path),
                "REGISTRY_PYTHON": sys.executable,
                "REGISTRY_SCHEMA_URL": f"http://127.0.0.1:{port}/schema",
                "REGISTRY_PYPI_URL": f"http://127.0.0.1:{port}/pypi",
                "REGISTRY_NPM_URL": f"http://127.0.0.1:{port}/npm",
                "REGISTRY_MCP_URL": f"http://127.0.0.1:{port}/mcp",
                "REGISTRY_ENTRY_URL": f"http://127.0.0.1:{port}/entry",
            }
        )
        try:
            proc = subprocess.run(
                ["bash", str(ROOT / "scripts" / "registry_publish.sh")],
                cwd=ROOT,
                env=env,
                text=True,
                capture_output=True,
                timeout=30,
            )
        finally:
            server.shutdown()
            server.server_close()
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("FAILED registry stop", proc.stdout)
        self.assertNotIn("REGISTRY LIVE", proc.stdout)
        self.assertNotIn("must-not-publish", proc.stdout + proc.stderr)
        self.assertNotIn(SECRET, proc.stdout + proc.stderr)
        rows = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([row["argv"][0] for row in rows], ["login", "logout"])

    def test_required_key_stops_before_publish(self):
        work = Path(tempfile.mkdtemp(prefix="gs-key-"))
        log_path = work / "publisher.log"
        fake = work / "fake-publisher"
        write_exe(
            fake,
            """#!/usr/bin/env python3
import json, os, sys
log_path = os.environ.get("FAKE_LOG", "")
argv = sys.argv[1:]
if log_path:
    with open(log_path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps({"argv": argv}) + "\\n")
raise SystemExit(0)
""",
        )
        document = json.loads((ROOT / "server.json").read_text(encoding="utf-8"))
        for package in document["packages"]:
            for item in package["environmentVariables"]:
                if item["name"] == "GROUNDED_SCREEN_KEY":
                    item["isRequired"] = True
        bad = work / "required.json"
        bad.write_text(json.dumps(document), encoding="utf-8")
        env = os.environ.copy()
        for key in ("GITHUB_TOKEN", "GH_TOKEN", "NPM_TOKEN", "NODE_AUTH_TOKEN", "MCP_PRIVATE_KEY"):
            env.pop(key, None)
        env.update({"MCP_PUBLISHER_BIN": str(fake), "FAKE_LOG": str(log_path), "REGISTRY_SERVER": str(bad)})
        proc = subprocess.run(
            ["bash", str(ROOT / "scripts" / "registry_publish.sh")],
            cwd=ROOT,
            env=env,
            text=True,
            capture_output=True,
            timeout=30,
        )
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("FAILED wallet key is required", proc.stdout)
        self.assertNotIn("REGISTRY LIVE", proc.stdout)
        rows = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([row["argv"][0] for row in rows], ["login", "logout"])


class _RegistryHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        return

    def _json(self, payload, status=200):
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/live":
            body = getattr(self.server, "live_body", None) or {
                "server": {
                    "description": "Find hidden prompt injection in text and pull out fields as JSON. Free to try, no wallet or key.",
                    "websiteUrl": "https://extract.sentinelintel.org",
                    "packages": [
                        {
                            "registryType": "pypi",
                            "environmentVariables": [
                                {
                                    "name": "GROUNDED_SCREEN_KEY",
                                    "description": "Base wallet private key. Needed only for the two paid tools. Read at call time. Never logged.",
                                    "isRequired": False,
                                }
                            ],
                        }
                    ],
                }
            }
            self._json(body)
            return
        if getattr(self.server, "force_absent", False):
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        path = urlparse(self.path).path
        if path == "/schema":
            self._json(self.server.state["schema"])
            return
        if path == "/pypi":
            self._json({"info": {"version": "0.3.9"}})
            return
        if path == "/npm":
            self._json({"version": "0.1.8"})
            return
        if path == "/entry":
            if getattr(self.server, "entry_mode", "") == "absent":
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            body = getattr(self.server, "entry_body", None)
            if body is not None:
                self._json(body)
                return
            self._json({"server": {"version": "0.0.1", "description": "other"}})
            return
        self.send_response(404)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length else b""
        payload = json.loads(raw.decode("utf-8"))
        method = payload.get("method")
        if method == "initialize":
            self._json({"jsonrpc": "2.0", "id": payload.get("id"), "result": {"protocolVersion": "2025-03-26"}})
            return
        if method == "notifications/initialized":
            self.send_response(202)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if method == "tools/list":
            tools = [{"name": name} for name in self.server.state["tools"]]
            self._json({"jsonrpc": "2.0", "id": payload.get("id"), "result": {"tools": tools}})
            return
        self.send_response(400)
        self.send_header("Content-Length", "0")
        self.end_headers()


if __name__ == "__main__":
    unittest.main()
