from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import tempfile
import textwrap
import unittest


ROOT = Path(__file__).resolve().parents[3]
TOOL = ROOT / "scripts" / "published-notice-postgres17.sh"


FAKE_DOCKER = r"""
#!/usr/bin/env python3
from __future__ import annotations

import json
import os
from pathlib import Path
import sys


args = sys.argv[1:]
log_path = Path(os.environ["FAKE_DOCKER_LOG"])
with log_path.open("a", encoding="utf-8") as handle:
    handle.write(json.dumps(args) + "\n")

scenario = os.environ.get("FAKE_DOCKER_SCENARIO", "valid")
state_path = Path(os.environ["FAKE_DOCKER_STATE"])
exists = scenario != "absent" or state_path.exists()

if not args:
    raise SystemExit(2)

command = args[0]
if command == "inspect":
    if not exists:
        raise SystemExit(1)
    template = args[2] if len(args) > 2 and args[1] == "--format" else ""
    image = "postgres:16" if scenario == "mismatch" else "postgres:17"
    if "Config.Image" in template:
        print(f"{image}|running|healthy|127.0.0.1|55432|1")
    elif "Config.Env" in template:
        print("POSTGRES_DB=noticepilot_test")
        print("POSTGRES_USER=noticepilot_test")
        print("POSTGRES_HOST_AUTH_METHOD=trust")
    elif "Mounts" in template:
        if scenario == "mounted":
            print("bind||/var/lib/postgresql/data")
        elif scenario == "named-volume":
            print("volume|noticepilot-postgres-data|/var/lib/postgresql/data")
        else:
            print(f"volume|{'a' * 64}|/var/lib/postgresql/data")
    else:
        print("{}")
elif command == "run":
    state_path.touch()
    print("fake-postgres-container-id")
elif command == "start":
    print("noticepilot-s68-postgres17-test")
elif command == "stop":
    print("noticepilot-s68-postgres17-test")
elif command == "exec":
    inner_command = args[2] if len(args) > 2 else ""
    if inner_command in {"dropdb", "createdb"}:
        pass
    else:
        sql = args[-1]
        if "server_version_num" in sql:
            print("170011")
        elif "current_database" in sql:
            print("noticepilot_test")
        else:
            raise SystemExit(2)
else:
    raise SystemExit(2)
"""


FAKE_PYTHON = r"""
#!/usr/bin/env python3
from __future__ import annotations

import json
import os
from pathlib import Path
import sys


payload = {
    "argv": sys.argv[1:],
    "cwd": os.getcwd(),
    "database_url": os.environ.get("NOTICEPILOT_ACADEMIC_DATABASE_URL"),
    "postgres_enabled": os.environ.get("NOTICEPILOT_TEST_POSTGRES"),
    "pythonpath": os.environ.get("PYTHONPATH"),
    "dont_write_bytecode": os.environ.get("PYTHONDONTWRITEBYTECODE"),
}
with Path(os.environ["FAKE_PYTHON_LOG"]).open("a", encoding="utf-8") as handle:
    handle.write(json.dumps(payload) + "\n")
"""


FAKE_NODE = r"""
#!/usr/bin/env python3
from __future__ import annotations

import json
import os
from pathlib import Path
import sys


payload = {
    "argv": sys.argv[1:],
    "cwd": os.getcwd(),
    "database_url": os.environ.get("NOTICEPILOT_PUBLISHED_NOTICE_DATABASE_URL"),
    "postgres_enabled": os.environ.get("NOTICEPILOT_TEST_POSTGRES"),
    "postgres_restart": os.environ.get("NOTICEPILOT_TEST_POSTGRES_RESTART"),
    "postgres_container": os.environ.get("NOTICEPILOT_TEST_POSTGRES_CONTAINER"),
    "python": os.environ.get("NOTICEPILOT_PYTHON"),
}
Path(os.environ["FAKE_NODE_LOG"]).write_text(
    json.dumps(payload),
    encoding="utf-8",
)
"""


class PublishedNoticePostgresDockerToolTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary_directory.cleanup)
        self.temp = Path(self.temporary_directory.name)
        self.bin = self.temp / "bin"
        self.bin.mkdir()
        self.docker_log = self.temp / "docker.log"
        self.docker_state = self.temp / "docker.state"
        self.python_log = self.temp / "python.log"
        self.node_log = self.temp / "node.log"

        self._write_executable(self.bin / "docker", FAKE_DOCKER)
        self._write_executable(self.bin / "fake-python", FAKE_PYTHON)
        self._write_executable(self.bin / "node", FAKE_NODE)

    def _write_executable(self, path: Path, source: str) -> None:
        path.write_text(textwrap.dedent(source).lstrip(), encoding="utf-8")
        path.chmod(0o755)

    def _environment(self, *, scenario: str) -> dict[str, str]:
        environment = os.environ.copy()
        environment.update(
            {
                "PATH": f"{self.bin}{os.pathsep}{environment['PATH']}",
                "FAKE_DOCKER_LOG": str(self.docker_log),
                "FAKE_DOCKER_SCENARIO": scenario,
                "FAKE_DOCKER_STATE": str(self.docker_state),
                "FAKE_PYTHON_LOG": str(self.python_log),
                "FAKE_NODE_LOG": str(self.node_log),
                "NOTICEPILOT_TEST_PYTHON": str(self.bin / "fake-python"),
            }
        )
        return environment

    def _run(self, command: str, *, scenario: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", str(TOOL), command],
            cwd=ROOT,
            env=self._environment(scenario=scenario),
            capture_output=True,
            check=False,
            text=True,
        )

    def _docker_calls(self) -> list[list[str]]:
        if not self.docker_log.exists():
            return []
        return [
            json.loads(line)
            for line in self.docker_log.read_text(encoding="utf-8").splitlines()
        ]

    def test_ensure_creates_loopback_postgres17_without_explicit_mount(self) -> None:
        result = self._run("ensure", scenario="absent")

        self.assertEqual(result.returncode, 0, result.stderr)
        run_calls = [call for call in self._docker_calls() if call[0] == "run"]
        self.assertEqual(len(run_calls), 1)
        run_call = run_calls[0]
        self.assertIn("postgres:17", run_call)
        self.assertIn("127.0.0.1:55432:5432", run_call)
        self.assertIn("POSTGRES_DB=noticepilot_test", run_call)
        self.assertIn("POSTGRES_USER=noticepilot_test", run_call)
        self.assertIn("POSTGRES_HOST_AUTH_METHOD=trust", run_call)
        self.assertNotIn("--volume", run_call)
        self.assertFalse(any(call[0] == "rm" for call in self._docker_calls()))

    def test_ensure_fails_closed_for_an_incompatible_existing_container(self) -> None:
        result = self._run("ensure", scenario="mismatch")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("incompatible", result.stderr.lower())
        mutating_commands = {"run", "start", "stop", "rm"}
        self.assertFalse(
            any(call[0] in mutating_commands for call in self._docker_calls())
        )

    def test_ensure_fails_closed_for_an_existing_host_mount(self) -> None:
        result = self._run("ensure", scenario="mounted")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("incompatible", result.stderr.lower())
        self.assertIn("mount", result.stderr.lower())
        mutating_commands = {"run", "start", "stop", "rm"}
        self.assertFalse(
            any(call[0] in mutating_commands for call in self._docker_calls())
        )

    def test_ensure_fails_closed_for_an_existing_named_volume(self) -> None:
        result = self._run("ensure", scenario="named-volume")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("incompatible", result.stderr.lower())
        self.assertIn("mount", result.stderr.lower())
        mutating_commands = {"run", "start", "stop", "rm"}
        self.assertFalse(
            any(call[0] in mutating_commands for call in self._docker_calls())
        )

    def test_test_command_passes_only_the_test_database_to_the_focused_suite(self) -> None:
        result = self._run("test", scenario="valid")

        self.assertEqual(result.returncode, 0, result.stderr)
        payloads = [
            json.loads(line)
            for line in self.python_log.read_text(encoding="utf-8").splitlines()
        ]
        self.assertEqual(len(payloads), 2)
        payload = payloads[0]
        self.assertEqual(payload["postgres_enabled"], "true")
        self.assertEqual(
            payload["database_url"],
            "postgresql://noticepilot_test@127.0.0.1:55432/noticepilot_test",
        )
        self.assertEqual(payload["dont_write_bytecode"], "1")
        self.assertIn("packages/noticepilot-knu-crawler", payload["cwd"])
        self.assertIn("test_academic_postgres_migrations.py", payload["argv"])
        self.assertIn("test_published_notice_calendar_contracts.py", payload["argv"])
        self.assertIn("test_published_notice_calendar_postgres.py", payload["argv"])
        self.assertIn("test_published_notice_subscription_postgres.py", payload["argv"])
        self.assertTrue(
            any(
                argument.endswith(
                    "test_published_notice_academic_isolation_fingerprint.py"
                )
                for argument in payloads[1]["argv"]
            )
        )

        self.assertTrue(self.node_log.exists(), "focused command did not run the Node HTTP gate")
        node_payload = json.loads(self.node_log.read_text(encoding="utf-8"))
        self.assertEqual(node_payload["postgres_enabled"], "true")
        self.assertEqual(node_payload["postgres_restart"], "true")
        self.assertEqual(
            node_payload["postgres_container"],
            "noticepilot-s68-postgres17-test",
        )
        self.assertEqual(
            node_payload["database_url"],
            "postgresql://noticepilot_test@127.0.0.1:55432/noticepilot_test",
        )
        self.assertEqual(node_payload["python"], str(self.bin / "fake-python"))
        self.assertEqual(node_payload["cwd"], str(ROOT))
        for filename in (
            "publishedNoticeSubscriptionBridge.test.js",
            "publishedNoticeSubscriptionGateway.test.js",
            "publishedNoticeSubscriptionRoutes.test.js",
            "publishedNoticeSubscriptionPostgresE2E.test.js",
        ):
            self.assertTrue(
                any(argument.endswith(filename) for argument in node_payload["argv"]),
                filename,
            )

    def test_stop_never_removes_the_compatible_container(self) -> None:
        result = self._run("stop", scenario="valid")

        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self._docker_calls()
        self.assertEqual(sum(call[0] == "stop" for call in calls), 1)
        self.assertFalse(any(call[0] == "rm" for call in calls))


if __name__ == "__main__":
    unittest.main()
