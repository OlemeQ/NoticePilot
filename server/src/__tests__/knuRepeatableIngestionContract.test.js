import assert from 'node:assert/strict'
import { mkdtemp, realpath, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { spawnSync } from 'node:child_process'
import { test } from 'node:test'

const PYTHON = process.env.NOTICEPILOT_PYTHON || 'python3'
const INGESTION_PATH = fileURLToPath(new URL('../../python/knu_repeatable_ingestion.py', import.meta.url))
const FOUNDATION_ROOT = fileURLToPath(new URL('../../../packages/noticepilot-knu-crawler/', import.meta.url))

const CONTRACT = String.raw`
import importlib.util, json, stat, subprocess, sys
from pathlib import Path

script_path, foundation_root, temp_root = map(Path, sys.argv[1:4])
spec = importlib.util.spec_from_file_location("route_s1b_test", script_path)
module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = module
spec.loader.exec_module(module)

ROBOTS_URL = "https://www.kangwon.ac.kr/robots.txt"
ROBOTS = "User-agent: *\nAllow: /ko/bbs/\n"
def list_url(board): return f"https://www.kangwon.ac.kr/ko/bbs/{board}/list.do?pageIndex=1&pageItm=10&searchGbn=0&searchOrderSort=0"
def detail_url(board, number): return f"https://www.kangwon.ac.kr/ko/bbs/{board}/detail.do?pstSn={number}"
def response(status, body=b"", content_type="text/html; charset=utf-8"):
    return module.HttpResponse(status, {"Content-Type": content_type}, body if isinstance(body, bytes) else body.encode())
def list_html(board, numbers):
    rows = "".join(f'<tr><td>{number}</td><td>춘천</td><td><a href="/ko/bbs/{board}/detail.do?pstSn={number}">N{number}</a></td><td>2026.07.{index:02d}</td></tr>' for index, number in enumerate(numbers, 1))
    return f'<table><tr><th>번호</th><th>캠퍼스</th><th>제목</th><th>등록일</th></tr>{rows}</table>'
def detail_html(body): return '<div class="editor-wrap">' + body + '</div><a href="/ko/cmmn/download.do?dn=x">attachment</a>'
class Transport:
    def __init__(self, data): self.data, self.calls = {key:list(value) for key,value in data.items()}, []
    def __call__(self, url, hostname, address, target):
        self.calls.append(url)
        if url not in self.data or not self.data[url]: raise AssertionError("unexpected request")
        return self.data[url].pop(0)
def make_transport(board_numbers, failures=(), bodies=None):
    values = {ROBOTS_URL: [response(200, ROBOTS, "text/plain") for _ in board_numbers]}
    for board, numbers in board_numbers.items():
        values[list_url(board)] = [response(200, list_html(board, numbers))]
        for number in numbers:
            body = (bodies or {}).get((board, number), f"detail {board}-{number} sufficiently long for parser")
            values[detail_url(board, number)] = [response(503) for _ in range(3)] if (board, number) in failures else [response(200, detail_html(body))]
    return Transport(values)

private = temp_root / "private"
private.mkdir(mode=0o700); private.chmod(0o700)
registry = private / "sources.json"
registry.write_text(json.dumps({"schemaVersion":"noticepilot.routeS.sourceRegistry.v1", "institutionId":"kangwon.ac.kr", "sources":[
    {"sourceId":"academic", "boardId":"720", "maxDetails":2, "completeListSnapshot":True},
    {"sourceId":"scholarship", "boardId":"721", "maxDetails":2, "completeListSnapshot":False}
]})); registry.chmod(0o600)
state = private / "state"
def run(board_numbers, failures=(), pauses=None, bodies=None):
    transport = make_transport(board_numbers, failures, bodies)
    pauses = [] if pauses is None else pauses
    result = module.run_ingestion(foundation_root=str(foundation_root), state_root=str(state), source_registry=str(registry), confirm_live=True, resolver=lambda _: ["8.8.8.8"], transport=transport, sleep=pauses.append, now=lambda: "2026-07-22T00:00:00+00:00")
    return result, transport

first, calls = run({"720":(101,102), "721":(201,)})
assert (first.exit_code, first.result, first.source_count, first.notice_count, first.changed_count) == (0, "clean", 2, 3, 3)
assert "academic" not in first.stdout_json() and "N101" not in first.stdout_json()
assert not any("download.do" in call for call in calls.calls)
assert stat.S_IMODE(state.stat().st_mode) == 0o700
assert stat.S_IMODE((state / "checkpoint.json").stat().st_mode) == 0o600
assert stat.S_IMODE((state / "handoff.json").stat().st_mode) == 0o600
assert stat.S_IMODE((state / "run.lock").stat().st_mode) == 0o600
batches = sorted((state / "batches").iterdir()); assert len(batches) == 1
manifest = json.loads((batches[0] / "manifest.json").read_text())
assert manifest["eligibleForDownstream"] is False and {row["sourceId"] for row in manifest["sources"]} == {"academic", "scholarship"}
checkpoint = (state / "checkpoint.json").read_bytes()

academic_spec = module._load_source_registry(registry, foundation_root, ("academic",))[0]
for url, resolver, expected in [
    (list_url("721"), lambda _: ["8.8.8.8"], "url_policy_rejected"),
    (list_url("720"), lambda _: ["127.0.0.1"], "dns_address_blocked"),
]:
    try: module._validate_source_url(url, "list", academic_spec, resolver)
    except module.IngestionError as error: assert error.code == expected
    else: raise AssertionError("source URL policy unexpectedly accepted")
redirect_client = module.SourceNetworkClient(source=academic_spec, resolver=lambda _: ["8.8.8.8"], transport=lambda *args: module.HttpResponse(302, {"Content-Type":"text/html", "Location":list_url("721")}, b""), sleep=lambda _: None)
try: redirect_client.fetch(list_url("720"), "list")
except module.IngestionError as error: assert error.code == "url_policy_rejected"
else: raise AssertionError("cross-board redirect unexpectedly accepted")

retry_pauses = []
retry_transport = Transport({list_url("720"): [response(503), response(503), response(503)]})
try: module.SourceNetworkClient(source=academic_spec, resolver=lambda _: ["8.8.8.8"], transport=retry_transport, sleep=retry_pauses.append).fetch(list_url("720"), "list")
except module.IngestionError as error: assert error.code == "transient_http_failure"
else: raise AssertionError("exhausted retry unexpectedly succeeded")
assert retry_transport.calls == [list_url("720")] * module.MAX_ATTEMPTS
assert retry_pauses == [1, 1, 1, 2, 1]
permanent_transport = Transport({list_url("720"): [response(500)]})
try: module.SourceNetworkClient(source=academic_spec, resolver=lambda _: ["8.8.8.8"], transport=permanent_transport, sleep=lambda _: None).fetch(list_url("720"), "list")
except module.IngestionError as error: assert error.code == "http_status_failure"
else: raise AssertionError("permanent failure unexpectedly retried")
assert permanent_transport.calls == [list_url("720")]

same, _ = run({"720":(101,102), "721":(201,)})
assert same.exit_code == 0 and same.changed_count == 0 and len(list((state / "batches").iterdir())) == 1
assert (state / "checkpoint.json").read_bytes() == checkpoint

changed, _ = run({"720":(101,102), "721":(201,)}, bodies={("720",101):"revised detail content sufficiently long for parser"})
assert changed.exit_code == 0 and changed.changed_count == 1 and len(list((state / "batches").iterdir())) == 2
# Simulate a process death after publication but before checkpoint replacement: the published batch is reused.
(state / "checkpoint.json").write_bytes(checkpoint)
checkpoint_recovered, _ = run({"720":(101,102), "721":(201,)}, bodies={("720",101):"revised detail content sufficiently long for parser"})
assert checkpoint_recovered.exit_code == 0 and checkpoint_recovered.changed_count == 1 and len(list((state / "batches").iterdir())) == 2

pauses = []
partial, _ = run({"720":(101,102), "721":(201,)}, failures=(("721",201),), pauses=pauses)
assert partial.exit_code == 2 and partial.result == "partial" and partial.clean_source_count == 1 and partial.failed_source_count == 1
assert 2 in pauses and pauses.count(1) >= 4
handoff = json.loads((state / "handoff.json").read_text())
scholarship = next(row for row in handoff["sources"] if row["sourceId"] == "scholarship")
assert any(
    row["observationState"] == "stale_unverified"
    and row["authoritative"] is False
    and row["downstreamEligibleForCancellation"] is False
    for row in scholarship["observations"]
)

missing, _ = run({"720":(101,), "721":(201,)})
assert missing.exit_code == 0
handoff = json.loads((state / "handoff.json").read_text())
academic = next(row for row in handoff["sources"] if row["sourceId"] == "academic")
assert {
    row.get("pstSn")
    for row in academic["observations"]
    if row["observationState"] == "missing_unverified"
    and row["authoritative"] is False
    and row["downstreamEligibleForCancellation"] is False
} == {"102"}

abandoned = state / "batches" / ".stage-interrupted"
abandoned.mkdir(mode=0o700); (abandoned / "private.txt").write_text("private"); (abandoned / "private.txt").chmod(0o600)
recovered, _ = run({"720":(101,), "721":(201,)})
assert recovered.exit_code == 0 and not abandoned.exists()

# A known atomic-write residue is private non-authoritative debris and is reclaimed under the lock.
checkpoint_temp = state / ".checkpoint.json.interrupted.tmp"
checkpoint_temp.write_text("partial"); checkpoint_temp.chmod(0o600)
temp_recovered, _ = run({"720":(101,), "721":(201,)})
assert temp_recovered.exit_code == 0 and not checkpoint_temp.exists()

# A sampled list can never become missing evidence merely because a later registry toggles the assertion on.
sample_registry = private / "sample-sources.json"
sample_state = private / "sample-state"
def sample_registry_value(complete):
    return {"schemaVersion":"noticepilot.routeS.sourceRegistry.v1", "institutionId":"kangwon.ac.kr", "sources":[{"sourceId":"sample", "boardId":"720", "maxDetails":2, "completeListSnapshot":complete}]}
sample_registry.write_text(json.dumps(sample_registry_value(False))); sample_registry.chmod(0o600)
sample_first_transport = make_transport({"720":(301,302)})
sample_first = module.run_ingestion(foundation_root=str(foundation_root), state_root=str(sample_state), source_registry=str(sample_registry), confirm_live=True, resolver=lambda _: ["8.8.8.8"], transport=sample_first_transport, sleep=lambda _: None, now=lambda: "2026-07-22T00:00:00+00:00")
assert sample_first.exit_code == 0
sample_registry.write_text(json.dumps(sample_registry_value(True))); sample_registry.chmod(0o600)
sample_second_transport = make_transport({"720":(301,)})
sample_second = module.run_ingestion(foundation_root=str(foundation_root), state_root=str(sample_state), source_registry=str(sample_registry), confirm_live=True, resolver=lambda _: ["8.8.8.8"], transport=sample_second_transport, sleep=lambda _: None, now=lambda: "2026-07-22T00:00:00+00:00")
assert sample_second.exit_code == 0
sample_handoff = json.loads((sample_state / "handoff.json").read_text())
assert not any(row["observationState"] == "missing_unverified" for row in sample_handoff["sources"][0]["observations"])

# Handoff precedes checkpoint replacement: a failed checkpoint write preserves the missing transition for recovery.
handoff_state = private / "handoff-state"
handoff_registry = private / "handoff-sources.json"
handoff_registry.write_text(json.dumps(sample_registry_value(True))); handoff_registry.chmod(0o600)
handoff_initial = module.run_ingestion(foundation_root=str(foundation_root), state_root=str(handoff_state), source_registry=str(handoff_registry), confirm_live=True, resolver=lambda _: ["8.8.8.8"], transport=make_transport({"720":(401,402)}), sleep=lambda _: None, now=lambda: "2026-07-22T00:00:00+00:00")
assert handoff_initial.exit_code == 0
original_atomic_write = module.base._atomic_write
def fail_checkpoint_write(path, data):
    if path.name == "checkpoint.json": raise module.IngestionError("private_write_failed")
    return original_atomic_write(path, data)
module.base._atomic_write = fail_checkpoint_write
try:
    module.run_ingestion(foundation_root=str(foundation_root), state_root=str(handoff_state), source_registry=str(handoff_registry), confirm_live=True, resolver=lambda _: ["8.8.8.8"], transport=make_transport({"720":(401,)}), sleep=lambda _: None, now=lambda: "2026-07-22T00:00:00+00:00")
except module.IngestionError as error: assert error.code == "private_write_failed"
else: raise AssertionError("checkpoint write failure unexpectedly succeeded")
finally: module.base._atomic_write = original_atomic_write
failed_handoff = json.loads((handoff_state / "handoff.json").read_text())
assert any(row.get("pstSn") == "402" and row["observationState"] == "missing_unverified" for row in failed_handoff["sources"][0]["observations"])
assert json.loads((handoff_state / "checkpoint.json").read_text())["sourceStates"]["sample"]["lastObservedPstSns"] == ["401", "402"]
handoff_recovered = module.run_ingestion(foundation_root=str(foundation_root), state_root=str(handoff_state), source_registry=str(handoff_registry), confirm_live=True, resolver=lambda _: ["8.8.8.8"], transport=make_transport({"720":(401,)}), sleep=lambda _: None, now=lambda: "2026-07-22T00:00:00+00:00")
assert handoff_recovered.exit_code == 0

# Existing content-addressed directories are never trusted without a matching receipt.
manifest_state = private / "manifest-state"
manifest_initial = module.run_ingestion(foundation_root=str(foundation_root), state_root=str(manifest_state), source_registry=str(handoff_registry), confirm_live=True, resolver=lambda _: ["8.8.8.8"], transport=make_transport({"720":()}), sleep=lambda _: None, now=lambda: "2026-07-22T00:00:00+00:00")
assert manifest_initial.exit_code == 0
manifest_path = next((manifest_state / "batches").iterdir()) / "manifest.json"
manifest_value = json.loads(manifest_path.read_text()); manifest_value["receipt"] = []
manifest_path.write_text(json.dumps(manifest_value)); manifest_path.chmod(0o600)
try:
    module.run_ingestion(foundation_root=str(foundation_root), state_root=str(manifest_state), source_registry=str(handoff_registry), confirm_live=True, resolver=lambda _: ["8.8.8.8"], transport=make_transport({"720":()}), sleep=lambda _: None, now=lambda: "2026-07-22T00:00:00+00:00")
except module.IngestionError as error: assert error.code == "batch_invalid"
else: raise AssertionError("mismatched batch manifest accepted")

# Empty selected-source receipts remain distinct, even though they contain no normalized notice hashes.
empty_state = private / "empty-state"
for source_id, board in (("academic", "720"), ("scholarship", "721")):
    empty_transport = make_transport({board:()})
    empty_result = module.run_ingestion(foundation_root=str(foundation_root), state_root=str(empty_state), source_registry=str(registry), source_ids=(source_id,), confirm_live=True, resolver=lambda _: ["8.8.8.8"], transport=empty_transport, sleep=lambda _: None, now=lambda: "2026-07-22T00:00:00+00:00")
    assert empty_result.exit_code == 0
assert len(list((empty_state / "batches").iterdir())) == 2

# Lock symlinks fail closed before a source request and never chmod their target.
lock_state = private / "lock-state"
module._prepare_state_root_for_lock(str(lock_state)); module._prepare_batches_root(lock_state)
lock_target = temp_root / "lock-target"; lock_target.write_text("target"); lock_target.chmod(0o644)
(lock_state / "run.lock").symlink_to(lock_target)
try:
    module.run_ingestion(foundation_root=str(foundation_root), state_root=str(lock_state), source_registry=str(registry), confirm_live=True, resolver=lambda _: ["8.8.8.8"], transport=make_transport({"720":(101,), "721":(201,)}), sleep=lambda _: None, now=lambda: "2026-07-22T00:00:00+00:00")
except module.IngestionError as error: assert error.code == "run_lock_invalid"
else: raise AssertionError("symlinked lock accepted")
assert stat.S_IMODE(lock_target.stat().st_mode) == 0o644

# Corrupt authoritative checkpoint state fails closed rather than suppressing missing semantics.
corrupt_state = private / "corrupt-state"
module._prepare_state_root_for_lock(str(corrupt_state)); module._prepare_batches_root(corrupt_state)
(corrupt_state / "checkpoint.json").write_text(json.dumps({"schemaVersion":"noticepilot.routeS.repeatableCheckpoint.v1", "institutionId":"kangwon.ac.kr", "sourceStates":{"academic":{"boardId":"720", "sourceNoticeContentHashes":{}, "completeListObserved":True}}})); (corrupt_state / "checkpoint.json").chmod(0o600)
try:
    module.run_ingestion(foundation_root=str(foundation_root), state_root=str(corrupt_state), source_registry=str(registry), confirm_live=True, resolver=lambda _: ["8.8.8.8"], transport=make_transport({"720":(101,), "721":(201,)}), sleep=lambda _: None, now=lambda: "2026-07-22T00:00:00+00:00")
except module.IngestionError as error: assert error.code == "checkpoint_invalid"
else: raise AssertionError("corrupt checkpoint accepted")

before_failed = (state / "checkpoint.json").read_bytes()
failed, _ = run({"720":(101,), "721":(201,)}, failures=(("720",101),("721",201)))
assert failed.exit_code == 1 and failed.result == "failed" and (state / "checkpoint.json").read_bytes() == before_failed

lock = module._RunLock(state); lock.acquire()
try:
    try: run({"720":(101,), "721":(201,)})
    except module.IngestionError as error: assert error.code == "run_locked"
    else: raise AssertionError("overlapping run accepted")
finally: lock.close()

try:
    with module._RunLock(state):
        raise KeyboardInterrupt()
except KeyboardInterrupt:
    pass
with module._RunLock(state):
    pass

import contextlib, io
original_run_ingestion = module.run_ingestion
module.run_ingestion = lambda **_: (_ for _ in ()).throw(RuntimeError("https://secret.example/N101"))
stderr = io.StringIO()
with contextlib.redirect_stderr(stderr):
    assert module.main(["run", "--foundation-root", "x", "--state-root", "y", "--source-registry", "z", "--confirm-live"]) == 1
module.run_ingestion = original_run_ingestion
assert stderr.getvalue() == "Route S ingestion failed.\n" and "secret" not in stderr.getvalue() and "traceback" not in stderr.getvalue().lower()

unsafe = temp_root / "unsafe.json"; unsafe.write_text("{}"); unsafe.chmod(0o644)
cli = subprocess.run([sys.executable, "-B", str(script_path), "run", "--foundation-root", str(foundation_root), "--state-root", str(private / "cli-state"), "--source-registry", str(unsafe), "--confirm-live"], capture_output=True, text=True)
assert cli.returncode == 1 and cli.stdout == "" and cli.stderr == "Route S ingestion failed.\n"
assert str(unsafe) not in cli.stderr and "traceback" not in cli.stderr.lower()
print('{"status":"contract_ok"}')
`

test('Route S S1-B repeatable ingestion is locked, recoverable, redacted, and multi-source', async (t) => {
  const directory = await mkdtemp(join(await realpath(tmpdir()), 'noticepilot-route-s1b-'))
  t.after(() => rm(directory, { recursive: true, force: true }))
  const result = spawnSync(PYTHON, ['-B', '-c', CONTRACT, INGESTION_PATH, FOUNDATION_ROOT, directory], { encoding: 'utf8' })
  assert.equal(result.status, 0, result.stderr)
  assert.equal(result.stdout, '{"status":"contract_ok"}\n')
  assert.equal(result.stderr, '')
})
