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
import importlib.util, json, stat, sys
from pathlib import Path

script_path, foundation_root, temp_root = map(Path, sys.argv[1:4])
spec = importlib.util.spec_from_file_location("route_s_incremental_test", script_path)
module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = module
spec.loader.exec_module(module)

ROBOTS_URL = "https://www.kangwon.ac.kr/robots.txt"
ROBOTS = "User-agent: *\nAllow: /ko/bbs/\n"
def list_url(board, page):
    return f"https://www.kangwon.ac.kr/ko/bbs/{board}/list.do?pageIndex={page}&pageItm=10&searchGbn=0&searchOrderSort=0"
def detail_url(board, number):
    return f"https://www.kangwon.ac.kr/ko/bbs/{board}/detail.do?pstSn={number}"
def response(status, body=b"", content_type="text/html; charset=utf-8"):
    return module.HttpResponse(status, {"Content-Type": content_type}, body if isinstance(body, bytes) else body.encode())
def list_html(board, numbers, next_page=None):
    rows = "".join(
        f'<tr><td>{number}</td><td>춘천</td><td><a href="/ko/bbs/{board}/detail.do?pstSn={number}">Synthetic {number}</a></td><td>학사지원</td><td>2026.07.{index:02d}</td><td>1</td></tr>'
        for index, number in enumerate(numbers, 1)
    )
    pagination = "" if next_page is None else f'<div class="pagination"><a href="/ko/bbs/{board}/list.do?pageIndex={next_page}&pageItm=10&searchGbn=0&searchOrderSort=0">next</a></div>'
    return f'<table><tr><th>번호</th><th>캠퍼스</th><th>제목</th><th>작성자</th><th>등록일</th><th>조회</th></tr>{rows}</table>{pagination}'
def detail_html(board, number):
    return f'<div class="editor-wrap">Synthetic detail {board}-{number} with sufficient text for normalization.</div><a href="/ko/cmmn/download.do?dn={number}.pdf">attachment</a>'
class Transport:
    def __init__(self, values):
        self.values = {key:list(value) for key,value in values.items()}
        self.calls = []
    def __call__(self, url, hostname, address, target):
        self.calls.append(url)
        if url not in self.values or not self.values[url]:
            raise AssertionError(f"unexpected request: {url}")
        return self.values[url].pop(0)
def make_transport():
    values = {ROBOTS_URL:[response(200, ROBOTS, "text/plain"), response(200, ROBOTS, "text/plain")]}
    for board, numbers in (("720", ("7205","7204","7203","7202","7201")), ("721", ("7215","7214","7213","7212","7211"))):
        values[list_url(board, 1)] = [response(200, list_html(board, numbers[:3], 2))]
        values[list_url(board, 2)] = [response(200, list_html(board, numbers[3:]))]
        for number in numbers:
            values[detail_url(board, number)] = [response(200, detail_html(board, number))]
    return Transport(values)
def run_v2(
    root,
    transport,
    *,
    bootstrap=False,
    completed_at="2026-07-29T00:00:00+00:00",
):
    return module.run_ingestion(
        foundation_root=str(foundation_root),
        state_root=str(root),
        source_registry=str(registry_v2),
        confirm_live=True,
        confirm_bootstrap=bootstrap,
        resolver=lambda _: ["8.8.8.8"],
        transport=transport,
        sleep=lambda _: None,
        now=lambda: completed_at,
    )
def batch_directories(root):
    batches = root / "batches"
    if not batches.exists():
        return []
    return sorted(
        path for path in batches.iterdir()
        if path.name.startswith("batch-")
    )
def load_json(path):
    return json.loads(path.read_text())

private = temp_root / "private"
private.mkdir(mode=0o700); private.chmod(0o700)
registry_v2 = private / "sources-v2.json"
registry_v2_value = {
    "schemaVersion":"noticepilot.routeS.sourceRegistry.v2",
    "institutionId":"kangwon.ac.kr",
    "sources":[
        {"sourceId":"knu-school-notice","boardId":"720","mode":"incremental","completeListSnapshot":False,"pageSize":10,"maximumPages":2,"maximumNotices":10,"maximumSourceHttpRequests":10,"frontierWindowSize":3},
        {"sourceId":"knu-scholarship","boardId":"721","mode":"incremental","completeListSnapshot":False,"pageSize":10,"maximumPages":2,"maximumNotices":10,"maximumSourceHttpRequests":10,"frontierWindowSize":3},
    ],
    "maximumRunHttpRequests":20,
}
registry_v2.write_text(json.dumps(registry_v2_value)); registry_v2.chmod(0o600)

transport = make_transport()
result = module.run_ingestion(
    foundation_root=str(foundation_root),
    state_root=str(private / "v2-state"),
    source_registry=str(registry_v2),
    confirm_live=True,
    confirm_bootstrap=True,
    resolver=lambda _: ["8.8.8.8"],
    transport=transport,
    sleep=lambda _: None,
    now=lambda: "2026-07-29T00:00:00+00:00",
)
assert (result.exit_code, result.result, result.source_count, result.notice_count, result.changed_count) == (0, "clean", 2, 10, 10)
stdout = json.loads(result.stdout_json())
assert stdout == {
    "status":"ingested", "result":"clean", "sourceCount":2,
    "cleanSourceCount":2, "partialSourceCount":0, "failedSourceCount":0,
    "noticeCount":10, "changedCount":10,
}
assert not any(value in result.stdout_json() for value in ("knu-school-notice", "7205", str(private)))
assert len(transport.calls) == 16

# A completed bootstrap publishes exactly one aggregate immutable v2 batch,
# then a v2 non-authoritative handoff, then its checkpoint.
state_root = private / "v2-state"
bootstrap_batches = batch_directories(state_root)
assert len(bootstrap_batches) == 1
bootstrap_batch = bootstrap_batches[0]
bootstrap_manifest = load_json(bootstrap_batch / "manifest.json")
assert bootstrap_manifest["schemaVersion"] == "noticepilot.routeS.repeatableBatchManifest.v2"
assert bootstrap_manifest["batchId"] == bootstrap_batch.name
assert bootstrap_manifest["eligibleForDownstream"] is False
assert bootstrap_manifest["observationOnly"] is True
assert len(bootstrap_manifest["receipt"]) == 2
assert all(receipt["batchId"] == bootstrap_batch.name for receipt in bootstrap_manifest["receipt"])
assert all(
    receipt["registrySchemaVersion"]
    == "noticepilot.routeS.sourceRegistry.v2"
    for receipt in bootstrap_manifest["receipt"]
)
assert all(
    receipt["limits"]["maximumRunHttpRequests"] == 20
    for receipt in bootstrap_manifest["receipt"]
)
bootstrap_handoff = load_json(state_root / "handoff.json")
assert bootstrap_handoff["schemaVersion"] == "noticepilot.routeS.observationHandoff.v2"
assert bootstrap_handoff["batchId"] == bootstrap_batch.name
bootstrap_observations = [
    observation
    for source in bootstrap_handoff["sources"]
    for observation in source["observations"]
]
assert len(bootstrap_observations) == 10
assert {value["observationState"] for value in bootstrap_observations} == {"observed_new"}
assert all(value["authoritative"] is False for value in bootstrap_observations)
assert all(value["downstreamEligibleForCancellation"] is False for value in bootstrap_observations)
bootstrap_checkpoint = load_json(state_root / "checkpoint.json")
assert bootstrap_checkpoint["schemaVersion"] == "noticepilot.routeS.repeatableCheckpoint.v2"
assert bootstrap_checkpoint["institutionId"] == "kangwon.ac.kr"
assert set(bootstrap_checkpoint["sources"]) == {"knu-school-notice", "knu-scholarship"}
assert all(
    source["lastCleanBatchId"] == bootstrap_batch.name
    and source["lastSuccessfulBatchId"] == bootstrap_batch.name
    for source in bootstrap_checkpoint["sources"].values()
)
assert stat.S_IMODE(state_root.stat().st_mode) == 0o700
assert stat.S_IMODE(bootstrap_batch.stat().st_mode) == 0o700
assert all(
    stat.S_IMODE(path.stat().st_mode) == (0o700 if path.is_dir() else 0o600)
    for path in state_root.rglob("*")
)

# An unchanged revalidation may publish its evidence once, but it must not
# rewrite source state. An exact retry reuses that receipt and batch byte-for-byte.
first_revalidation = run_v2(state_root, make_transport())
assert first_revalidation.changed_count == 0
first_revalidation_batch_count = len(batch_directories(state_root))
first_revalidation_checkpoint_bytes = (state_root / "checkpoint.json").read_bytes()
unchanged_handoff = load_json(state_root / "handoff.json")
unchanged_observations = [
    observation
    for source in unchanged_handoff["sources"]
    for observation in source["observations"]
]
assert {value["observationState"] for value in unchanged_observations} == {
    "observed_unchanged_revalidated"
}
second_revalidation = run_v2(state_root, make_transport())
second_batch_count = len(batch_directories(state_root))
second_checkpoint_bytes = (state_root / "checkpoint.json").read_bytes()
assert second_revalidation.changed_count == 0
assert second_batch_count == first_revalidation_batch_count
assert second_checkpoint_bytes == first_revalidation_checkpoint_bytes

# A partial source exposes changed, unchanged-revalidated, and stale states,
# updates successful caches and pending IDs, but cannot advance its frontier.
before_partial = load_json(state_root / "checkpoint.json")
partial_values = {
    ROBOTS_URL:[response(200, ROBOTS, "text/plain"), response(200, ROBOTS, "text/plain")],
}
for board, numbers in (("720", ("7205","7204","7203")), ("721", ("7215","7214","7213"))):
    partial_values[list_url(board, 1)] = [response(200, list_html(board, numbers, 2))]
    for number in numbers:
        if number == "7205":
            partial_values[detail_url(board, number)] = [
                response(
                    200,
                    detail_html(board, number).replace(
                        "normalization.",
                        "normalization changed.",
                    ),
                )
            ]
        elif number == "7203":
            partial_values[detail_url(board, number)] = [
                response(503), response(503), response(503)
            ]
        else:
            partial_values[detail_url(board, number)] = [
                response(200, detail_html(board, number))
            ]
partial_transport = Transport(partial_values)
partial_result = run_v2(state_root, partial_transport)
assert (
    partial_result.result == "partial"
    and partial_result.changed_count == 1
), (partial_result.stdout_json(), partial_transport.calls)
partial_handoff = load_json(state_root / "handoff.json")
partial_observations = [
    observation
    for source in partial_handoff["sources"]
    for observation in source["observations"]
]
partial_states = {value["observationState"] for value in partial_observations}
assert partial_states == {
    "observed_changed",
    "observed_unchanged_revalidated",
    "stale_unverified",
}
assert "missing_unverified" not in json.dumps(partial_handoff)
assert all(value["authoritative"] is False for value in partial_observations)
assert all(value["downstreamEligibleForCancellation"] is False for value in partial_observations)
after_partial = load_json(state_root / "checkpoint.json")
before_academic = before_partial["sources"]["knu-school-notice"]
after_academic = after_partial["sources"]["knu-school-notice"]
assert after_academic["frontierPstSns"] == before_academic["frontierPstSns"]
assert after_academic["lastCleanBatchId"] == before_academic["lastCleanBatchId"]
assert "7203" in after_academic["pendingPstSns"]
assert after_academic["sourceNoticeContentHashes"]["7205"] != before_academic["sourceNoticeContentHashes"]["7205"]

# Every staged directory is fsynced after its files are durable and before the
# stage is atomically renamed to its immutable batch name.
fsync_root = private / "nested-fsync-state"
fsync_events = []
original_fsync_directory = module.base._fsync_directory
original_os_replace = module.os.replace
def recording_fsync_directory(path):
    original_fsync_directory(path)
    path = module.Path(path)
    stage_parts = [
        index for index, part in enumerate(path.parts)
        if part.startswith(".stage-")
    ]
    if stage_parts:
        relative = module.Path(*path.parts[stage_parts[0] + 1:]).as_posix()
        fsync_events.append(("fsync", relative if relative != "." else "."))
def recording_replace(source, target):
    source_path = module.Path(source)
    target_path = module.Path(target)
    if source_path.name.startswith(".stage-") and target_path.name.startswith("batch-"):
        fsync_events.append(("rename", target_path.name))
    return original_os_replace(source, target)
module.base._fsync_directory = recording_fsync_directory
module.os.replace = recording_replace
try:
    run_v2(fsync_root, make_transport(), bootstrap=True)
finally:
    module.base._fsync_directory = original_fsync_directory
    module.os.replace = original_os_replace
fsync_batch = batch_directories(fsync_root)[0]
expected_fsynced_directories = {
    ".",
    *(
        path.relative_to(fsync_batch).as_posix()
        for path in fsync_batch.rglob("*")
        if path.is_dir()
    ),
}
rename_index = next(
    index for index, event in enumerate(fsync_events)
    if event[0] == "rename"
)
fsynced_before_rename = {
    event[1]
    for event in fsync_events[:rename_index]
    if event[0] == "fsync"
}
assert expected_fsynced_directories <= fsynced_before_rename, (
    expected_fsynced_directories - fsynced_before_rename,
    fsync_events,
)

# A crash after the batch rename leaves no handoff/checkpoint. The exact retry
# reuses that batch, removes abandoned/known temporary state, and completes.
rename_crash_root = private / "rename-crash-state"
original_atomic_write = module.base._atomic_write
def fail_first_atomic_write(path, data):
    raise OSError("synthetic crash before handoff")
module.base._atomic_write = fail_first_atomic_write
try:
    try:
        run_v2(
            rename_crash_root,
            make_transport(),
            bootstrap=True,
            completed_at="2026-07-29T00:00:00+00:00",
        )
    except module.IngestionError as error:
        assert error.code == "ingestion_failed"
    else:
        raise AssertionError("batch-before-handoff crash was not surfaced")
finally:
    module.base._atomic_write = original_atomic_write
renamed_batches = batch_directories(rename_crash_root)
assert len(renamed_batches) == 1
assert not (rename_crash_root / "handoff.json").exists()
assert not (rename_crash_root / "checkpoint.json").exists()
abandoned = rename_crash_root / "batches" / ".stage-abandoned"
abandoned.mkdir(mode=0o700); abandoned.chmod(0o700)
(abandoned / "manifest.json").write_text(json.dumps({
    "schemaVersion":"noticepilot.routeS.repeatableBatchManifest.v2"
}))
(abandoned / "manifest.json").chmod(0o600)
known_temps = [
    rename_crash_root / ".handoff.json.dead.tmp",
    rename_crash_root / ".checkpoint.json.dead.tmp",
]
for path in known_temps:
    path.write_text("temporary"); path.chmod(0o600)
recovered = run_v2(
    rename_crash_root,
    make_transport(),
    bootstrap=True,
    completed_at="2026-07-29T00:01:00+00:00",
)
assert recovered.result == "clean"
assert len(batch_directories(rename_crash_root)) == 1
assert not abandoned.exists() and all(not path.exists() for path in known_temps)
assert (rename_crash_root / "handoff.json").is_file()
assert (rename_crash_root / "checkpoint.json").is_file()
assert all(
    source["lastScanCompletedAt"] == "2026-07-29T00:01:00+00:00"
    for source in load_json(rename_crash_root / "checkpoint.json")["sources"].values()
)

# A crash after handoff but before checkpoint leaves the handoff durable; an
# exact retry reuses the batch and completes only the missing checkpoint write.
handoff_crash_root = private / "handoff-crash-state"
def fail_checkpoint_write(path, data):
    if path.name == "checkpoint.json":
        raise OSError("synthetic crash before checkpoint")
    return original_atomic_write(path, data)
module.base._atomic_write = fail_checkpoint_write
try:
    try:
        run_v2(
            handoff_crash_root,
            make_transport(),
            bootstrap=True,
            completed_at="2026-07-29T00:00:00+00:00",
        )
    except module.IngestionError as error:
        assert error.code == "ingestion_failed"
    else:
        raise AssertionError("handoff-before-checkpoint crash was not surfaced")
finally:
    module.base._atomic_write = original_atomic_write
handoff_crash_bytes = (handoff_crash_root / "handoff.json").read_bytes()
assert len(batch_directories(handoff_crash_root)) == 1
assert not (handoff_crash_root / "checkpoint.json").exists()
run_v2(
    handoff_crash_root,
    make_transport(),
    bootstrap=True,
    completed_at="2026-07-29T00:01:00+00:00",
)
assert len(batch_directories(handoff_crash_root)) == 1
assert (handoff_crash_root / "handoff.json").read_bytes() == handoff_crash_bytes
assert (handoff_crash_root / "checkpoint.json").is_file()
assert all(
    source["lastScanCompletedAt"] == "2026-07-29T00:01:00+00:00"
    for source in load_json(handoff_crash_root / "checkpoint.json")["sources"].values()
)

# Receipt equality cannot authorize reuse until every nested node in the
# existing immutable batch is verified as a private regular file/directory.
def published_before_handoff(name):
    root = private / name
    module.base._atomic_write = fail_first_atomic_write
    try:
        try:
            run_v2(root, make_transport(), bootstrap=True)
        except module.IngestionError as error:
            assert error.code == "ingestion_failed"
        else:
            raise AssertionError("synthetic pre-handoff crash did not occur")
    finally:
        module.base._atomic_write = original_atomic_write
    return root, batch_directories(root)[0]

private_tree_rejections = {}
for case in ("nested_directory_mode", "nested_file_mode", "symlink", "fifo"):
    corrupt_root, corrupt_batch = published_before_handoff(
        f"reuse-{case}-state"
    )
    nested_directory = (
        corrupt_batch / "raw" / "details" / "knu-school-notice"
    )
    nested_file = nested_directory / "7205.html"
    if case == "nested_directory_mode":
        nested_directory.chmod(0o755)
    elif case == "nested_file_mode":
        nested_file.chmod(0o644)
    elif case == "symlink":
        nested_file.unlink()
        nested_file.symlink_to(corrupt_batch / "manifest.json")
    else:
        nested_file.unlink()
        module.os.mkfifo(nested_file, 0o600)
    try:
        run_v2(
            corrupt_root,
            make_transport(),
            bootstrap=True,
            completed_at="2026-07-29T00:01:00+00:00",
        )
    except module.IngestionError as error:
        private_tree_rejections[case] = error.code
    else:
        private_tree_rejections[case] = None
assert private_tree_rejections == {
    "nested_directory_mode":"batch_not_private",
    "nested_file_mode":"batch_not_private",
    "symlink":"batch_not_private",
    "fifo":"batch_not_private",
}, private_tree_rejections

# Content-address reuse is exact: a matching batch receipt is reusable, while
# a receipt collision at the same batch ID fails closed without checkpointing.
mismatch_root = private / "receipt-mismatch-state"
module.base._atomic_write = fail_first_atomic_write
try:
    try:
        run_v2(mismatch_root, make_transport(), bootstrap=True)
    except module.IngestionError:
        pass
finally:
    module.base._atomic_write = original_atomic_write
mismatch_batch = batch_directories(mismatch_root)[0]
mismatch_manifest_path = mismatch_batch / "manifest.json"
mismatch_manifest = load_json(mismatch_manifest_path)
mismatch_manifest["receipt"][0]["physicalRequestCount"] += 1
mismatch_manifest_path.write_bytes(module.base._canonical_json(mismatch_manifest) + b"\n")
mismatch_manifest_path.chmod(0o600)
try:
    run_v2(mismatch_root, make_transport(), bootstrap=True)
except module.IngestionError as error:
    assert error.code == "batch_invalid"
else:
    raise AssertionError("batch receipt mismatch was reused")
assert not (mismatch_root / "handoff.json").exists()
assert not (mismatch_root / "checkpoint.json").exists()

# A concurrent run is rejected under the process lock before any network call.
overlap_root = private / "overlap-state"
overlap_root.mkdir(mode=0o700); overlap_root.chmod(0o700)
overlap_transport = make_transport()
with module._RunLock(overlap_root):
    try:
        run_v2(overlap_root, overlap_transport, bootstrap=True)
    except module.IngestionError as error:
        assert error.code == "run_locked"
    else:
        raise AssertionError("overlapping run was accepted")
assert overlap_transport.calls == []

# The integration helper stores each fetched page and detail under the specified
# relative layout, uses the real writer, and keeps collection hashes external.
stage = private / "inspect-stage"
stage.mkdir(mode=0o700); stage.chmod(0o700)
foundation = module.base._load_foundation(foundation_root)
registry = module.load_incremental_registry(registry_v2)
budget = module.RequestBudget(run_limit=registry.maximum_run_http_requests)
inspect_transport = make_transport()
outcome = module._run_incremental_source(
    stage,
    foundation,
    registry.sources[0],
    prior_state=None,
    confirm_bootstrap=True,
    request_budget=budget,
    registry_schema="noticepilot.routeS.sourceRegistry.v2",
    maximum_run_http_requests=registry.maximum_run_http_requests,
    resolver=lambda _: ["8.8.8.8"],
    transport=inspect_transport,
    sleep=lambda _: None,
    now=lambda: "2026-07-29T00:00:00+00:00",
)
assert outcome.result == "clean" and len(outcome.normalized) == 5
assert budget.run_used == 8 and budget.source_used == 8
pages = outcome.scan_result.receipt["listPages"]
assert pages == [
    {"pageIndex":1,"rawPath":"raw/lists/knu-school-notice/page-0001.html","rawSha256":module.base._sha256((stage / "raw/lists/knu-school-notice/page-0001.html").read_bytes()),"parsedRowCount":3,"diagnostics":[]},
    {"pageIndex":2,"rawPath":"raw/lists/knu-school-notice/page-0002.html","rawSha256":module.base._sha256((stage / "raw/lists/knu-school-notice/page-0002.html").read_bytes()),"parsedRowCount":2,"diagnostics":[]},
]
for number in ("7205","7204","7203","7202","7201"):
    assert (stage / f"raw/details/knu-school-notice/{number}.html").is_file()
    normalized = json.loads((stage / f"normalized/notices/knu-720-{number}.json").read_text())
    assert normalized["contentHash"] == outcome.scan_result.content_hashes[number]
    assert "metadataFingerprint" not in normalized and "observationHash" not in normalized
    assert normalized["rawHtml"]["path"] == f"raw/details/knu-school-notice/{number}.html"
assert set(outcome.scan_result.observation_hashes) == {"7205","7204","7203","7202","7201"}

# List query authority is exact and remains bound to the originally requested
# page across redirects.
academic_source = registry.sources[0]
for rejected_url in (
    list_url("720", 1) + "&extra=1",
    list_url("720", 1) + "&extra=",
    list_url("720", 1) + "&pageIndex=",
    list_url("720", 1).replace("pageItm=10", "pageItm=9"),
    list_url("720", 1).replace("pageIndex=1", "pageIndex=0"),
    list_url("720", 1).replace("searchGbn=0", "searchGbn=1"),
):
    try:
        module._validate_source_url(rejected_url, "list", academic_source, lambda _: ["8.8.8.8"])
    except module.IngestionError as error:
        assert error.code == "url_policy_rejected"
    else:
        raise AssertionError(f"malformed list query accepted: {rejected_url}")
for location in (
    list_url("720", 2),
    list_url("720", 1) + "&extra=1",
    list_url("720", 1) + "&extra=",
    list_url("720", 1) + "&pageItm=",
    list_url("720", 1).replace("pageItm=10", "pageItm=9"),
):
    redirect_transport = Transport({
        list_url("720", 1): [module.HttpResponse(302, {"Content-Type":"text/html", "Location":location}, b"")],
    })
    redirect_budget = module.RequestBudget(run_limit=3)
    redirect_budget.begin_source(3)
    client = module.SourceNetworkClient(source=academic_source, resolver=lambda _: ["8.8.8.8"], transport=redirect_transport, sleep=lambda _: None, request_budget=redirect_budget)
    try:
        client.fetch(list_url("720", 1), "list")
    except module.IngestionError as error:
        assert error.code == "url_policy_rejected"
    else:
        raise AssertionError(f"list redirect escaped requested query: {location}")
    assert redirect_transport.calls == [list_url("720", 1)]

# Fetched raw bytes remain receipt-bound when pagination parsing fails.
failed_stage = private / "failed-page-stage"
failed_stage.mkdir(mode=0o700); failed_stage.chmod(0o700)
failed_page_one_html = list_html("720", ("7299",), 2)
failed_page_two_html = list_html("720", ("7298",), 2)
failed_page_transport = Transport({
    ROBOTS_URL:[response(200, ROBOTS, "text/plain")],
    list_url("720", 1):[response(200, failed_page_one_html)],
    list_url("720", 2):[response(200, failed_page_two_html)],
    detail_url("720", "7299"):[response(200, detail_html("720", "7299"))],
})
failed_budget = module.RequestBudget(run_limit=10)
failed_outcome = module._run_incremental_source(
    failed_stage,
    foundation,
    academic_source,
    prior_state=None,
    confirm_bootstrap=True,
    request_budget=failed_budget,
    registry_schema="noticepilot.routeS.sourceRegistry.v2",
    maximum_run_http_requests=20,
    resolver=lambda _: ["8.8.8.8"],
    transport=failed_page_transport,
    sleep=lambda _: None,
    now=lambda: "2026-07-29T00:00:00+00:00",
)
failed_raw_one = failed_stage / "raw/lists/knu-school-notice/page-0001.html"
failed_raw_two = failed_stage / "raw/lists/knu-school-notice/page-0002.html"
assert failed_outcome.result == "partial" and len(failed_outcome.normalized) == 1
assert failed_raw_one.read_text() == failed_page_one_html
assert failed_raw_two.read_text() == failed_page_two_html
assert failed_outcome.scan_result.receipt["listPages"] == [
    {
        "pageIndex":1,
        "rawPath":"raw/lists/knu-school-notice/page-0001.html",
        "rawSha256":module.base._sha256(failed_page_one_html.encode()),
        "parsedRowCount":1,
        "diagnostics":[],
    },
    {
        "pageIndex":2,
        "rawPath":"raw/lists/knu-school-notice/page-0002.html",
        "rawSha256":module.base._sha256(failed_page_two_html.encode()),
        "parsedRowCount":0,
        "diagnostics":["pagination_invalid"],
    },
]

# v2 rejects sampled v1 keys and missing incremental keys before state or network mutation.
invalid_v2 = private / "invalid-v2.json"
invalid_value = json.loads(json.dumps(registry_v2_value))
invalid_value["sources"][0] = {"sourceId":"knu-school-notice","boardId":"720","maxDetails":5,"completeListSnapshot":False}
invalid_v2.write_text(json.dumps(invalid_value)); invalid_v2.chmod(0o600)
invalid_transport = make_transport()
try:
    module.run_ingestion(foundation_root=str(foundation_root), state_root=str(private / "invalid-state"), source_registry=str(invalid_v2), confirm_live=True, confirm_bootstrap=True, resolver=lambda _: ["8.8.8.8"], transport=invalid_transport, sleep=lambda _: None)
except module.IngestionError as error:
    assert error.code == "source_registry_invalid"
else:
    raise AssertionError("v2 registry accepted maxDetails")
assert invalid_transport.calls == [] and not (private / "invalid-state").exists()

# A registry-aware malformed checkpoint fails before resolver, transport, lock,
# recovery, or any other state mutation.
malformed_checkpoint_root = private / "malformed-checkpoint-state"
malformed_checkpoint_root.mkdir(mode=0o700)
malformed_checkpoint_root.chmod(0o700)
malformed_checkpoint_value = json.loads(json.dumps(bootstrap_checkpoint))
malformed_source = malformed_checkpoint_value["sources"]["knu-school-notice"]
malformed_source["frontierPstSns"].append("7999")
for field in (
    "sourceNoticeContentHashes",
    "sourceNoticeObservationHashes",
    "sourceNoticeMetadataFingerprints",
):
    malformed_source[field]["7999"] = "f" * 64
malformed_checkpoint_path = malformed_checkpoint_root / "checkpoint.json"
malformed_checkpoint_path.write_text(json.dumps(malformed_checkpoint_value))
malformed_checkpoint_path.chmod(0o600)
malformed_checkpoint_bytes = malformed_checkpoint_path.read_bytes()
malformed_transport = make_transport()
resolver_calls = []
def recording_resolver(hostname):
    resolver_calls.append(hostname)
    return ["8.8.8.8"]
try:
    module.run_ingestion(
        foundation_root=str(foundation_root),
        state_root=str(malformed_checkpoint_root),
        source_registry=str(registry_v2),
        confirm_live=True,
        resolver=recording_resolver,
        transport=malformed_transport,
        sleep=lambda _: None,
    )
except module.IngestionError as error:
    assert error.code == "checkpoint_invalid"
else:
    raise AssertionError("oversized checkpoint frontier was accepted")
assert resolver_calls == []
assert malformed_transport.calls == []
assert malformed_checkpoint_path.read_bytes() == malformed_checkpoint_bytes
assert sorted(path.name for path in malformed_checkpoint_root.iterdir()) == [
    "checkpoint.json"
]

# Bootstrap authority is v2-only and is required before any fetch.
unconfirmed_transport = make_transport()
try:
    module.run_ingestion(foundation_root=str(foundation_root), state_root=str(private / "unconfirmed-state"), source_registry=str(registry_v2), confirm_live=True, resolver=lambda _: ["8.8.8.8"], transport=unconfirmed_transport, sleep=lambda _: None)
except module.IngestionError as error:
    assert error.code == "bootstrap_confirmation_required"
else:
    raise AssertionError("v2 bootstrap ran without confirmation")
assert unconfirmed_transport.calls == []

registry_v1 = private / "sources-v1.json"
registry_v1.write_text(json.dumps({"schemaVersion":"noticepilot.routeS.sourceRegistry.v1","institutionId":"kangwon.ac.kr","sources":[{"sourceId":"sample","boardId":"720","maxDetails":1,"completeListSnapshot":False}]})); registry_v1.chmod(0o600)
assert module._load_source_registry(registry_v1, foundation_root, ())[0].max_details == 1
v1_authority_transport = make_transport()
try:
    module.run_ingestion(foundation_root=str(foundation_root), state_root=str(private / "v1-authority-state"), source_registry=str(registry_v1), confirm_live=True, confirm_bootstrap=True, resolver=lambda _: ["8.8.8.8"], transport=v1_authority_transport, sleep=lambda _: None)
except module.IngestionError as error:
    assert error.code == "argument_invalid"
else:
    raise AssertionError("v1 accepted --confirm-bootstrap authority")
assert v1_authority_transport.calls == []

# Opposite-version roots fail before mutation and v2 never rewrites v1 bytes.
v1_root = private / "v1-root"
v1_root.mkdir(mode=0o700); v1_root.chmod(0o700)
v1_checkpoint = v1_root / "checkpoint.json"
v1_checkpoint.write_text(json.dumps({"schemaVersion":"noticepilot.routeS.repeatableCheckpoint.v1","institutionId":"kangwon.ac.kr","sourceStates":{}})); v1_checkpoint.chmod(0o600)
v1_bytes = v1_checkpoint.read_bytes()
cross_v2_transport = make_transport()
try:
    module.run_ingestion(foundation_root=str(foundation_root), state_root=str(v1_root), source_registry=str(registry_v2), confirm_live=True, confirm_bootstrap=True, resolver=lambda _: ["8.8.8.8"], transport=cross_v2_transport, sleep=lambda _: None)
except module.IngestionError as error:
    assert error.code == "checkpoint_invalid"
else:
    raise AssertionError("v2 accepted a v1 state root")
assert cross_v2_transport.calls == [] and v1_checkpoint.read_bytes() == v1_bytes
assert sorted(path.name for path in v1_root.iterdir()) == ["checkpoint.json"]

v2_root = private / "v2-root"
v2_root.mkdir(mode=0o700); v2_root.chmod(0o700)
v2_checkpoint = v2_root / "checkpoint.json"
v2_checkpoint.write_text(json.dumps({"schemaVersion":"noticepilot.routeS.repeatableCheckpoint.v2","institutionId":"kangwon.ac.kr","sources":{}})); v2_checkpoint.chmod(0o600)
v2_bytes = v2_checkpoint.read_bytes()
cross_v1_transport = make_transport()
try:
    module.run_ingestion(foundation_root=str(foundation_root), state_root=str(v2_root), source_registry=str(registry_v1), confirm_live=True, resolver=lambda _: ["8.8.8.8"], transport=cross_v1_transport, sleep=lambda _: None)
except module.IngestionError as error:
    assert error.code == "checkpoint_invalid"
else:
    raise AssertionError("v1 accepted a v2 state root")
assert cross_v1_transport.calls == [] and v2_checkpoint.read_bytes() == v2_bytes
assert sorted(path.name for path in v2_root.iterdir()) == ["checkpoint.json"]

# Handoff and batch/stage manifests bind a root version even when a crash left
# no checkpoint. Opposite-version dispatch must not create a lock or recover
# (delete) any stage evidence.
def tree_snapshot(root):
    return [
        (path.relative_to(root).as_posix(), path.is_dir(), None if path.is_dir() else path.read_bytes())
        for path in sorted(root.rglob("*"))
    ]
def marker_root(name, marker_kind, schema):
    root = private / name
    root.mkdir(mode=0o700); root.chmod(0o700)
    if marker_kind == "handoff":
        path = root / "handoff.json"
    else:
        batches = root / "batches"
        batches.mkdir(mode=0o700); batches.chmod(0o700)
        batch_name = ".stage-crashed" if marker_kind == "stage" else "batch-" + "a" * 64
        batch = batches / batch_name
        batch.mkdir(mode=0o700); batch.chmod(0o700)
        path = batch / "manifest.json"
    path.write_text(json.dumps({"schemaVersion":schema})); path.chmod(0o600)
    return root
for marker_kind, v1_schema, v2_schema in (
    ("handoff", "noticepilot.routeS.observationHandoff.v1", "noticepilot.routeS.observationHandoff.v2"),
    ("batch", "noticepilot.routeS.repeatableBatchManifest.v1", "noticepilot.routeS.repeatableBatchManifest.v2"),
    ("stage", "noticepilot.routeS.repeatableBatchManifest.v1", "noticepilot.routeS.repeatableBatchManifest.v2"),
):
    v1_marker_root = marker_root(f"v1-{marker_kind}-root", marker_kind, v1_schema)
    before = tree_snapshot(v1_marker_root)
    marker_transport = make_transport()
    try:
        module.run_ingestion(foundation_root=str(foundation_root), state_root=str(v1_marker_root), source_registry=str(registry_v2), confirm_live=True, confirm_bootstrap=True, resolver=lambda _: ["8.8.8.8"], transport=marker_transport, sleep=lambda _: None)
    except module.IngestionError as error:
        assert error.code == "checkpoint_invalid"
    else:
        raise AssertionError(f"v2 accepted v1 {marker_kind} marker")
    assert marker_transport.calls == [] and tree_snapshot(v1_marker_root) == before

    v2_marker_root = marker_root(f"v2-{marker_kind}-root", marker_kind, v2_schema)
    before = tree_snapshot(v2_marker_root)
    marker_transport = make_transport()
    try:
        module.run_ingestion(foundation_root=str(foundation_root), state_root=str(v2_marker_root), source_registry=str(registry_v1), confirm_live=True, resolver=lambda _: ["8.8.8.8"], transport=marker_transport, sleep=lambda _: None)
    except module.IngestionError as error:
        assert error.code == "checkpoint_invalid"
    else:
        raise AssertionError(f"v1 accepted v2 {marker_kind} marker")
    assert marker_transport.calls == [] and tree_snapshot(v2_marker_root) == before

# Revalidate markers under the acquired lock: an opposite-version marker that
# appears after preflight but during lock acquisition must survive unchanged,
# while no recovery directory or network request is allowed.
race_root = private / "marker-race-root"
race_root.mkdir(mode=0o700); race_root.chmod(0o700)
race_handoff = race_root / "handoff.json"
race_handoff_bytes = json.dumps({"schemaVersion":"noticepilot.routeS.observationHandoff.v1"}).encode()
race_transport = make_transport()
original_acquire = module._RunLock.acquire
def inject_opposite_marker_then_lock(lock):
    race_handoff.write_bytes(race_handoff_bytes)
    race_handoff.chmod(0o600)
    original_acquire(lock)
module._RunLock.acquire = inject_opposite_marker_then_lock
try:
    try:
        module.run_ingestion(foundation_root=str(foundation_root), state_root=str(race_root), source_registry=str(registry_v2), confirm_live=True, confirm_bootstrap=True, resolver=lambda _: ["8.8.8.8"], transport=race_transport, sleep=lambda _: None)
    except module.IngestionError as error:
        assert error.code == "checkpoint_invalid"
    else:
        raise AssertionError("post-preflight opposite-version marker accepted")
finally:
    module._RunLock.acquire = original_acquire
assert race_transport.calls == []
assert race_handoff.read_bytes() == race_handoff_bytes
assert sorted(path.name for path in race_root.iterdir()) == ["handoff.json", "run.lock"]
assert stat.S_IMODE((race_root / "run.lock").stat().st_mode) == 0o600

assert stat.S_IMODE(stage.stat().st_mode) == 0o700
print('{"status":"incremental_contract_ok"}')
`

test('KNU incremental orchestration preserves v1 isolation and real-writer evidence', async () => {
  const tempRoot = await mkdtemp(join(await realpath(tmpdir()), 'noticepilot-knu-incremental-'))
  try {
    const result = spawnSync(
      PYTHON,
      ['-B', '-c', CONTRACT, INGESTION_PATH, FOUNDATION_ROOT, tempRoot],
      { encoding: 'utf8', timeout: 120_000 },
    )
    assert.equal(result.status, 0, `stdout=${result.stdout}\nstderr=${result.stderr}`)
    assert.equal(result.stderr, '')
    assert.deepEqual(JSON.parse(result.stdout.trim()), { status: 'incremental_contract_ok' })
  } finally {
    await rm(tempRoot, { recursive: true, force: true })
  }
})
