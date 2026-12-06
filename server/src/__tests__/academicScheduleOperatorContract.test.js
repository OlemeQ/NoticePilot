import assert from 'node:assert/strict'
import { mkdtemp, realpath, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { spawnSync } from 'node:child_process'
import { test } from 'node:test'

const PYTHON = process.env.NOTICEPILOT_PYTHON || 'python3'
const OPERATOR_PATH = fileURLToPath(
  new URL('../../python/academic_schedule_operator.py', import.meta.url),
)

function academicOperatorChildEnv(parentEnv) {
  const childEnv = { ...parentEnv }
  delete childEnv.NOTICEPILOT_ACADEMIC_DATABASE_URL
  delete childEnv.NOTICEPILOT_ACADEMIC_FEED_TOKEN
  return childEnv
}

const CONTRACT = String.raw`
import contextlib
import gzip
import importlib.util
import io
import json
import os
import stat
import sys
from pathlib import Path

script_path, temp_root = map(Path, sys.argv[1:3])
assert "NOTICEPILOT_ACADEMIC_DATABASE_URL" not in os.environ
assert "NOTICEPILOT_ACADEMIC_FEED_TOKEN" not in os.environ
spec = importlib.util.spec_from_file_location("academic_schedule_operator_test", script_path)
module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = module
spec.loader.exec_module(module)

DB_URL = "postgresql://operator:database-secret@db.example/noticepilot"
TOKEN = "raw-feed-token-secret"
ROBOTS_URL = "https://www.kangwon.ac.kr/robots.txt"
ROBOTS_ALLOW = "User-agent: *\nAllow: /ko/bbs/\n"
SECRET_HTML = b"<script>scheduleData.push({title:'private-title-secret'});</script>"

def list_url(board, year=2026):
    return f"https://www.kangwon.ac.kr/ko/bbs/{board}/list.do?searchYear={year}"

def response(status, body=b"", content_type="text/html; charset=utf-8", headers=None):
    values = {"Content-Type": content_type}
    if headers:
        values.update(headers)
    return module.HttpResponse(
        status,
        values,
        body if isinstance(body, bytes) else body.encode(),
    )

class Transport:
    def __init__(self, values):
        self.values = {key: list(items) for key, items in values.items()}
        self.calls = []

    def __call__(self, url, hostname, address, target):
        self.calls.append((url, hostname, address, target))
        items = self.values.get(url)
        if not items:
            raise AssertionError("unexpected request: " + url)
        return items.pop(0)

def valid_transport(*, first_robots=ROBOTS_ALLOW, body=SECRET_HTML):
    return Transport({
        ROBOTS_URL: [
            response(200, first_robots, "text/plain; charset=utf-8"),
            response(200, ROBOTS_ALLOW, "text/plain; charset=utf-8"),
        ],
        list_url("714"): [response(200, body)],
        list_url("873"): [response(200, body)],
    })

class FakeProcessor:
    def __init__(self, failures=()):
        self.failures = set(failures)
        self.calls = []

    def process_board(
        self, *, board_id, year, requested_url, body_bytes, content_type, fetched_at
    ):
        self.calls.append({
            "board_id": board_id,
            "year": year,
            "requested_url": requested_url,
            "body_bytes": body_bytes,
            "content_type": content_type,
            "fetched_at": fetched_at,
        })
        if board_id in self.failures:
            raise RuntimeError(
                "private-title-secret https://secret.example SQLSTATE XX999 traceback"
            )
        return module.AcademicBoardProcessResult(
            board_id=board_id,
            status="processed",
            capture_status="committed",
            fetched=1,
            normalized=12 if board_id == "714" else 7,
            unchanged=0,
            bound=12 if board_id == "714" else 7,
            activated=4 if board_id == "714" else 3,
            review_only=8 if board_id == "714" else 4,
            skipped=0,
            activation_statuses=("created",),
        )

processor_box = {"value": None, "database_urls": []}

class FakeProcessorFactory:
    @classmethod
    def from_database_url(cls, database_url):
        processor_box["database_urls"].append(database_url)
        if processor_box["value"] is None:
            raise AssertionError("processor not configured")
        return processor_box["value"]

module.AcademicScheduleBoardProcessor = FakeProcessorFactory

active_feed_box = {"count": 0, "calls": []}
snapshot_box = {"values": [], "calls": []}

def count_active_academic_feeds(*, database_url):
    active_feed_box["calls"].append(database_url)
    value = active_feed_box["count"]
    if isinstance(value, BaseException):
        raise value
    return value

def render_academic_feed_snapshot(*, database_url, token):
    snapshot_box["calls"].append((database_url, token))
    if not snapshot_box["values"]:
        raise AssertionError("unexpected feed render")
    value = snapshot_box["values"].pop(0)
    if isinstance(value, BaseException):
        raise value
    return value

module.count_active_academic_feeds = count_active_academic_feeds
module.render_academic_feed_snapshot = render_academic_feed_snapshot

case_number = 0

def run_case(
    *,
    transport=None,
    failures=(),
    active_count=0,
    token=None,
    snapshots=(),
    resolver=lambda _host: ["8.8.8.8"],
    database_url=DB_URL,
):
    global case_number
    case_number += 1
    processor = FakeProcessor(failures)
    processor_box["value"] = processor
    processor_box["database_urls"].clear()
    active_feed_box["count"] = active_count
    active_feed_box["calls"].clear()
    snapshot_box["values"] = list(snapshots)
    snapshot_box["calls"].clear()
    transport = transport or valid_transport()
    state = temp_root / f"state-{case_number}"
    result = module.run_operator(
        year=2026,
        state_root=str(state),
        confirm_live=True,
        database_url=database_url,
        verification_token=token,
        resolver=resolver,
        transport=transport,
        sleep=lambda _seconds: None,
        now=lambda: "2026-07-29T00:00:00+00:00",
    )
    report = json.loads(Path(result.report_path).read_text())
    return result, report, processor, transport, state

def assert_secret_free(value):
    serialized = value if isinstance(value, str) else json.dumps(value)
    for secret in (
        "private-title-secret",
        "<script>",
        DB_URL,
        "database-secret",
        TOKEN,
        "https://",
        "SQLSTATE",
        "XX999",
        "traceback",
        "secret.example",
    ):
        assert secret not in serialized

# Shared preflight gates fail before processor construction or network access.
def unexpected_network(*_args):
    raise AssertionError("network must not run")

for arguments in (
    {
        "year": 2025,
        "state_root": str(temp_root / "unsupported-year"),
        "confirm_live": True,
        "database_url": DB_URL,
    },
    {
        "year": 2026,
        "state_root": str(temp_root / "missing-confirmation"),
        "confirm_live": False,
        "database_url": DB_URL,
    },
    {
        "year": 2026,
        "state_root": "relative/private",
        "confirm_live": True,
        "database_url": DB_URL,
    },
    {
        "year": 2026,
        "state_root": str(temp_root / "missing-database-url"),
        "confirm_live": True,
        "database_url": None,
    },
):
    processor_box["value"] = FakeProcessor()
    processor_box["database_urls"].clear()
    try:
        module.run_operator(
            **arguments,
            resolver=lambda _host: ["8.8.8.8"],
            transport=unexpected_network,
            sleep=lambda _seconds: None,
        )
    except module.IngestionError:
        pass
    else:
        raise AssertionError("operator preflight unexpectedly succeeded")
    assert processor_box["database_urls"] == []

# The database URL environment fallback is used only when explicitly requested.
os.environ["NOTICEPILOT_ACADEMIC_DATABASE_URL"] = DB_URL
try:
    environment_database, environment_database_report, _, _, _ = run_case(
        database_url=None,
    )
finally:
    del os.environ["NOTICEPILOT_ACADEMIC_DATABASE_URL"]
assert environment_database.status == "completed"
assert processor_box["database_urls"] == [DB_URL]
assert_secret_free(environment_database_report)

# The exact annual URLs are fetched serially, and only redacted counters persist.
completed, completed_report, processor, transport, state = run_case()
assert (completed.exit_code, completed.status) == (0, "completed")
assert completed.feed_verification_status == "skipped_no_active_feed"
assert tuple(item.board_id for item in completed.board_results) == ("714", "873")
assert [item["board_id"] for item in processor.calls] == ["714", "873"]
assert [item["requested_url"] for item in processor.calls] == [
    list_url("714"),
    list_url("873"),
]
assert [call[0] for call in transport.calls] == [
    ROBOTS_URL,
    list_url("714"),
    ROBOTS_URL,
    list_url("873"),
]
assert stat.S_IMODE(state.stat().st_mode) == 0o700
assert stat.S_IMODE((state / "reports").stat().st_mode) == 0o700
assert stat.S_IMODE((state / "run.lock").stat().st_mode) == 0o600
assert stat.S_IMODE(Path(completed.report_path).stat().st_mode) == 0o600
assert completed_report["schemaVersion"] == "noticepilot.academicPrivateOperatorReport.v0.1"
assert completed_report["runId"].startswith("acadoprun_")
assert len(completed_report["runId"]) == len("acadoprun_") + 32
assert completed_report["status"] == "completed"
assert completed_report["year"] == 2026
assert completed_report["boards"][0] == {
    "boardId": "714",
    "status": "completed",
    "fetched": 1,
    "normalized": 12,
    "unchanged": 0,
    "bound": 12,
    "activated": 4,
    "reviewOnly": 8,
    "skipped": 0,
    "failed": 0,
}
assert completed_report["productionAuthorization"] is False
assert completed_report["schedulerEnabled"] is False
assert_secret_free(completed_report)
assert_secret_free(completed.stdout_json())

# Exact-host, board, year, scheme, credentials, query, path, and fragment policy
# is re-applied before following every redirect.
redirect_targets = (
    list_url("873"),
    list_url("714", 2025),
    "http://www.kangwon.ac.kr/ko/bbs/714/list.do?searchYear=2026",
    "https://user:pass@www.kangwon.ac.kr/ko/bbs/714/list.do?searchYear=2026",
    list_url("714") + "#private",
    "https://kangwon.ac.kr/ko/bbs/714/list.do?searchYear=2026",
    "https://www.kangwon.ac.kr/ko/bbs/714/detail.do?searchYear=2026",
    "https://www.kangwon.ac.kr/ko/bbs/714/list.do?searchYear=2026&extra=1",
    "https://www.kangwon.ac.kr/ko/bbs/714/list.do?searchYear=2026&extra=",
    "https://www.kangwon.ac.kr/ko/bbs/714/list.do?searchYear=2026&searchYear=",
    "https://www.kangwon.ac.kr/ko/bbs/714/list.do?searchYear=%32%30%32%36",
)
for target in redirect_targets:
    redirected = valid_transport()
    redirected.values[list_url("714")] = [
        response(302, headers={"Location": target}),
    ]
    partial, report, processor, redirected, _state = run_case(
        transport=redirected,
    )
    assert (partial.exit_code, partial.status) == (2, "partial")
    assert [row["status"] for row in report["boards"]] == ["failed", "completed"]
    assert [item["board_id"] for item in processor.calls] == ["873"]
    target_calls = [call[0] for call in redirected.calls].count(target)
    assert target_calls == (1 if target == list_url("873") else 0)

# DNS is re-resolved and a redirect to a newly private address is blocked.
dns_answers = iter((["8.8.8.8"], ["127.0.0.1"]))
dns_transport = Transport({
    list_url("714"): [
        response(302, headers={"Location": list_url("714")}),
    ],
})
client = module.AcademicAnnualNetworkClient(
    source=module.SOURCES[0],
    year=2026,
    resolver=lambda _host: next(dns_answers),
    transport=dns_transport,
    sleep=lambda _seconds: None,
)
try:
    client.fetch(list_url("714"), "list")
except module.IngestionError as error:
    assert error.code == "dns_address_blocked"
else:
    raise AssertionError("private redirect address unexpectedly accepted")
assert len(dns_transport.calls) == 1

# Robots fail closed independently, without requesting the disallowed board.
robots_partial, robots_report, robots_processor, robots_transport, _ = run_case(
    transport=valid_transport(
        first_robots="User-agent: *\nDisallow: /ko/bbs/714/list.do\n"
    )
)
assert (robots_partial.exit_code, robots_partial.status) == (2, "partial")
assert [row["status"] for row in robots_report["boards"]] == ["failed", "completed"]
assert list_url("714") not in [call[0] for call in robots_transport.calls]
assert [item["board_id"] for item in robots_processor.calls] == ["873"]

# Retry, request budget, redirect cap, and pacing remain inherited from S1-B.
retry_values = [
    response(503),
    response(503),
    response(302, headers={"Location": list_url("714")}),
    response(302, headers={"Location": list_url("714")}),
    response(302, headers={"Location": list_url("714")}),
    response(302, headers={"Location": list_url("714")}),
]
retry_transport = Transport({list_url("714"): retry_values})
pauses = []
retry_client = module.AcademicAnnualNetworkClient(
    source=module.SOURCES[0],
    year=2026,
    resolver=lambda _host: ["8.8.8.8"],
    transport=retry_transport,
    sleep=pauses.append,
)
try:
    retry_client.fetch(list_url("714"), "list")
except module.IngestionError as error:
    assert error.code == "redirect_rejected"
else:
    raise AssertionError("exhausted redirect/retry budget unexpectedly succeeded")
assert len(retry_transport.calls) == module.repeatable.MAX_HTTP_REQUESTS
assert pauses == [1, 1, 1, 2, 1, 1, 1, 1]

# Decompression, content-type, and response-size protections apply unchanged.
compressed = gzip.compress(SECRET_HTML)
compressed_client = module.AcademicAnnualNetworkClient(
    source=module.SOURCES[0],
    year=2026,
    resolver=lambda _host: ["8.8.8.8"],
    transport=Transport({
        list_url("714"): [
            response(
                200,
                compressed,
                headers={"Content-Encoding": "gzip"},
            )
        ]
    }),
    sleep=lambda _seconds: None,
)
body, content_type = compressed_client.fetch(list_url("714"), "list")
assert body == SECRET_HTML and content_type == "text/html; charset=utf-8"
for bad_response, code in (
    (response(200, SECRET_HTML, "application/json"), "content_type_rejected"),
    (
        response(200, b"x" * (module.repeatable.base.MAX_BODY_BYTES + 1)),
        "response_too_large",
    ),
):
    bad_client = module.AcademicAnnualNetworkClient(
        source=module.SOURCES[0],
        year=2026,
        resolver=lambda _host: ["8.8.8.8"],
        transport=Transport({list_url("714"): [bad_response]}),
        sleep=lambda _seconds: None,
    )
    try:
        bad_client.fetch(list_url("714"), "list")
    except module.IngestionError as error:
        assert error.code == code
    else:
        raise AssertionError("unsafe response unexpectedly accepted")

# Either board may fail without suppressing the other; both failures map to 1.
partial_714, report_714, processor_714, _, _ = run_case(failures=("873",))
assert (partial_714.exit_code, partial_714.status) == (2, "partial")
assert [row["status"] for row in report_714["boards"]] == ["completed", "failed"]
assert [item["board_id"] for item in processor_714.calls] == ["714", "873"]
assert report_714["boards"][0]["activated"] == 4

partial_873, report_873, processor_873, _, _ = run_case(failures=("714",))
assert (partial_873.exit_code, partial_873.status) == (2, "partial")
assert [row["status"] for row in report_873["boards"]] == ["failed", "completed"]
assert report_873["boards"][1]["activated"] == 3
assert [item["board_id"] for item in processor_873.calls] == ["714", "873"]

failed, failed_report, _, _, _ = run_case(failures=("714", "873"))
assert (failed.exit_code, failed.status) == (1, "failed")
assert [row["failed"] for row in failed_report["boards"]] == [1, 1]
assert_secret_free(failed_report)

# Feed verification is optional, read-only, and cannot undo board processing.
no_token, no_token_report, _, _, _ = run_case(active_count=1)
assert no_token.feed_verification_status == "skipped_no_verification_token"
assert no_token_report["feedVerification"] == {
    "status": "skipped_no_verification_token",
    "activeFeedCount": 1,
}
assert snapshot_box["calls"] == []

before = module.AcademicFeedRenderSnapshot(
    feed_id="feed_" + "a" * 32,
    profile_id="subprof_" + "b" * 32,
    token_fingerprint="c" * 12,
    event_count=0,
    ics_sha256="d" * 64,
)
after = module.AcademicFeedRenderSnapshot(
    feed_id=before.feed_id,
    profile_id=before.profile_id,
    token_fingerprint=before.token_fingerprint,
    event_count=7,
    ics_sha256="e" * 64,
)
verified, verified_report, _, _, _ = run_case(
    active_count=1,
    token=TOKEN,
    snapshots=(before, after),
)
assert verified.feed_verification_status == "verified"
assert verified_report["feedVerification"] == {
    "status": "verified",
    "activeFeedCount": 1,
    "feedId": before.feed_id,
    "profileId": before.profile_id,
    "tokenFingerprint": before.token_fingerprint,
    "beforeEventCount": 0,
    "afterEventCount": 7,
    "beforeIcsSha256": before.ics_sha256,
    "afterIcsSha256": after.ics_sha256,
}
assert snapshot_box["calls"] == [(DB_URL, TOKEN), (DB_URL, TOKEN)]
assert_secret_free(verified_report)

unknown_token, unknown_report, unknown_processor, _, _ = run_case(
    active_count=1,
    token=TOKEN,
    snapshots=(None,),
)
assert (unknown_token.exit_code, unknown_token.status) == (0, "completed")
assert unknown_token.feed_verification_status == "failed"
assert unknown_report["feedVerification"] == {
    "status": "failed",
    "activeFeedCount": 1,
}
assert [item["board_id"] for item in unknown_processor.calls] == ["714", "873"]
assert_secret_free(unknown_report)

# The optional token may come from the environment, but never from argv or files.
os.environ["NOTICEPILOT_ACADEMIC_FEED_TOKEN"] = TOKEN
try:
    environment_token, environment_report, _, _, environment_state = run_case(
        active_count=1,
        snapshots=(before, after),
    )
finally:
    del os.environ["NOTICEPILOT_ACADEMIC_FEED_TOKEN"]
assert environment_token.feed_verification_status == "verified"
assert snapshot_box["calls"] == [(DB_URL, TOKEN), (DB_URL, TOKEN)]
assert_secret_free(environment_report)
assert TOKEN not in "".join(
    path.read_text(errors="ignore")
    for path in environment_state.rglob("*")
    if path.is_file()
)

# CLI output is one compact redacted JSON line, while every failure is exact.
original_run_operator = module.run_operator
module.run_operator = lambda **_arguments: completed
stdout = io.StringIO()
with contextlib.redirect_stdout(stdout):
    assert module.main(
        ["run", "--year", "2026", "--state-root", str(state), "--confirm-live"]
    ) == 0
assert stdout.getvalue() == completed.stdout_json() + "\n"
assert "\n" not in completed.stdout_json()
assert_secret_free(stdout.getvalue())

module.run_operator = lambda **_arguments: (_ for _ in ()).throw(
    RuntimeError(
        "private-title-secret https://secret.example SQLSTATE XX999 traceback "
        + DB_URL
        + TOKEN
    )
)
stderr = io.StringIO()
with contextlib.redirect_stderr(stderr):
    assert module.main(
        ["run", "--year", "2026", "--state-root", str(state), "--confirm-live"]
    ) == 1
assert stderr.getvalue() == "Academic schedule operator failed.\n"
assert_secret_free(stderr.getvalue())

module.run_operator = lambda **_arguments: (_ for _ in ()).throw(KeyboardInterrupt())
stderr = io.StringIO()
with contextlib.redirect_stderr(stderr):
    assert module.main(
        ["run", "--year", "2026", "--state-root", str(state), "--confirm-live"]
    ) == 130
assert stderr.getvalue() == "Academic schedule operator failed.\n"

module.run_operator = original_run_operator
for argv in (
    ["invalid-command"],
    ["run", "--year", "2026", "--state-root", str(state)],
    ["run", "--year", "2025", "--state-root", str(state), "--confirm-live"],
):
    stderr = io.StringIO()
    with contextlib.redirect_stderr(stderr):
        assert module.main(argv) == 1
    assert stderr.getvalue() == "Academic schedule operator failed.\n"

print('{"status":"contract_ok"}')
`

test('academic schedule operator is annual-list-only, private, independent, and redacted', async (t) => {
  const directory = await mkdtemp(join(await realpath(tmpdir()), 'noticepilot-academic-operator-'))
  t.after(() => rm(directory, { recursive: true, force: true }))
  const ambientEnv = {
    ...process.env,
    NOTICEPILOT_ACADEMIC_DATABASE_URL: 'postgresql://ambient.invalid/noticepilot',
    NOTICEPILOT_ACADEMIC_FEED_TOKEN: 'ambient-feed-token',
  }
  const childEnv = academicOperatorChildEnv(ambientEnv)
  assert.equal(childEnv.PATH, ambientEnv.PATH)
  assert.equal('NOTICEPILOT_ACADEMIC_DATABASE_URL' in childEnv, false)
  assert.equal('NOTICEPILOT_ACADEMIC_FEED_TOKEN' in childEnv, false)
  const result = spawnSync(
    PYTHON,
    ['-B', '-c', CONTRACT, OPERATOR_PATH, directory],
    { encoding: 'utf8', env: childEnv },
  )
  assert.equal(result.status, 0, result.stderr)
  assert.equal(result.stdout, '{"status":"contract_ok"}\n')
  assert.equal(result.stderr, '')
})
