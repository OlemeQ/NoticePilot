#!/usr/bin/env python3
"""Build a local NoticePilot foundation from authored fixtures without network access."""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import shutil
import sys
import tempfile
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools.build_s27c_calendar_event_registry import FILES
from noticepilot_calendar_event_registry import (
    DeterministicTestIdIssuer,
    build_manifest,
    materialize_registry,
)
from noticepilot_feed_builder import (
    DeterministicFeedBuilder,
    load_default_profile_collection,
    load_feed_source_context,
)
from noticepilot_feed_eligibility import build_eligibility_input_views, load_feed_eligibility_policy
from noticepilot_feed_snapshot import materialize_feed_snapshot, write_snapshot_set
from noticepilot_ics_exporter import DEFAULT_DURATION_MINUTES, write_export
from noticepilot_mvp_policy_pipeline import candidate_document, run_pipeline
from noticepilot_reconciliation_candidate_view import (
    build_reconciliation_candidate_view,
    load_board_registry,
)
from noticepilot_registry_ics_projector import (
    FEEDS,
    read_jsonl,
    write_json,
    write_jsonl,
    write_projection_snapshot,
)
from noticepilot_subscription_profile import load_canonical_board_map

FIXTURE_TIME = "2026-12-06T09:00:00+09:00"
SYNTHETIC_REGISTRY_ID = "synthetic-example-registry-v1"
CONFIGS = (
    "knu_board_registry.v0.2.json",
    "noticepilot_default_subscription_profiles.v0.1.json",
    "noticepilot_feed_eligibility_policy.v0.2.json",
    "noticepilot_cross_notice_reconciliation_policy.v0.3.json",
)


def fixture_notices():
    samples = ROOT / "samples" / "synthetic" / "normalized"
    yield from (json.loads(path.read_text(encoding="utf-8")) for path in sorted(samples.glob("*.json")))
    text = "가상의 스튜디오에서 실습 도우미를 모집합니다."
    yield {
        "noticeId": "knu-716-900003",
        "sourceUrl": "https://noticepilot.example/fixtures/716/900003",
        "title": "예제 스튜디오 도우미 채용 공고",
        "publishedAt": "2026-12-06",
        "timezone": "Asia/Seoul",
        "extractedText": text,
        "attachments": [],
        "contentHash": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "board": {"boardId": "716", "category": "job_posting"},
        "listMetadata": {
            "application_period_start": "2026-12-10",
            "application_period_end": "2026-12-18",
        },
    }


def seed_decisions(output: Path) -> list[dict]:
    derived = output / "derived/mvp-policy-v0.1"
    notices = list(fixture_notices())
    with tempfile.TemporaryDirectory(prefix="noticepilot-fixture-input-") as directory:
        inputs = Path(directory)
        for notice in notices:
            write_json(inputs / "normalized" / "notices" / f"{notice['noticeId']}.json", notice)
        write_jsonl(
            inputs / "index" / "notices.jsonl",
            ({"noticeId": notice["noticeId"], "boardId": notice["board"]["boardId"]} for notice in notices),
        )
        args = argparse.Namespace(
            dataset_dir=inputs,
            output_dir=derived,
            policy_config=ROOT / "configs" / "noticepilot_mvp_policy.v0.1.json",
            boards="",
            limit=None,
            strict=True,
        )
        with redirect_stdout(io.StringIO()):
            if run_pipeline(args) != 0:
                raise RuntimeError("Synthetic notice classification failed")
    for scope, config in FEEDS.items():
        write_export(
            input_path=derived / "candidates" / scope,
            output_dir=(output / config["legacyReport"]).parent,
            calendar_name=config["calendarName"],
            filename=config["filename"],
            duration_minutes=DEFAULT_DURATION_MINUTES,
        )
    decisions = read_jsonl(derived / "decisions" / "notices.jsonl")
    candidates = output / "baseline/layered-s26-v1/candidates"
    documents = [candidate_document(decision) for decision in decisions]
    for document in documents:
        document["extractor"]["createdAt"] = FIXTURE_TIME
    write_jsonl(candidates / "notice-candidate-documents.jsonl", documents)
    write_jsonl(
        candidates / "layered-candidates.jsonl",
        (candidate for decision in decisions for candidate in decision["candidates"]),
    )
    return decisions


def build_registry_and_projection(output: Path, decisions: list[dict]) -> None:
    registry = output / "registry/s27c-v1"
    board_registry = load_board_registry(output / "configs/knu_board_registry.v0.2.json")
    views = [
        build_reconciliation_candidate_view(candidate, decision, board_registry)
        for decision in decisions
        for candidate in decision["candidates"]
        if candidate["includeInCalendarFeed"]
    ]
    records = materialize_registry(
        views=views,
        relation_decisions=[],
        merge_plans=[],
        issuer=DeterministicTestIdIssuer("synthetic-release-fixture"),
        now=FIXTURE_TIME,
        registry_id=SYNTHETIC_REGISTRY_ID,
    )
    files = {key: registry / filename for key, filename in FILES.items()}
    for key, path in files.items():
        write_jsonl(path, records[key])
    manifest = build_manifest(
        registry_id=SYNTHETIC_REGISTRY_ID,
        created_at=FIXTURE_TIME,
        artifacts=records,
        artifact_files=files,
        publishable_candidate_count=len(views),
        s27b_merge_plan_count=0,
    )
    write_json(registry / "manifest.json", manifest)
    write_projection_snapshot(
        root=output,
        registry_dir=registry,
        output_dir=output / "projection/s27d-v1",
        created_at=FIXTURE_TIME,
        expected_counts=(3, 3, 3),
    )


def build_snapshots(output: Path) -> dict:
    config = output / "configs"
    board_map = load_canonical_board_map(config / CONFIGS[0])
    _, profiles = load_default_profile_collection(config / CONFIGS[1], canonical_board_map=board_map)
    builder = DeterministicFeedBuilder(
        policy=load_feed_eligibility_policy(config / CONFIGS[2]),
        canonical_board_map=board_map,
        source_context=load_feed_source_context(output),
    )
    views = build_eligibility_input_views(output)
    snapshots = {
        profile["eventSelection"]["includedFeedScopes"][0]: materialize_feed_snapshot(
            profile=profile,
            build_output=builder.build(profile, views),
            generated_at=FIXTURE_TIME,
            canonical_board_map=board_map,
        )
        for profile in profiles
    }
    return write_snapshot_set(
        root=output,
        output_dir=output / "snapshots/s28-v1",
        snapshots=snapshots,
        created_at=FIXTURE_TIME,
        upstream_artifacts={
            "registry": output / "registry/s27c-v1/manifest.json",
            "projection": output / "projection/s27d-v1/manifest.json",
        },
    )


def build(output: Path) -> dict:
    if output.exists() and (not output.is_dir() or any(output.iterdir())):
        raise FileExistsError("Choose an empty output directory for the synthetic foundation")
    output.mkdir(parents=True, exist_ok=True)
    (output / "configs").mkdir(exist_ok=True)
    for name in CONFIGS:
        shutil.copyfile(ROOT / "configs" / name, output / "configs" / name)
    # The S-Lite bridge loads the package modules from the supplied foundation root.
    for module in sorted(ROOT.glob("*.py")):
        if module.is_file() and not module.is_symlink():
            shutil.copyfile(module, output / module.name)
    decisions = seed_decisions(output)
    build_registry_and_projection(output, decisions)
    snapshots = build_snapshots(output)["artifacts"]
    return {
        "notices": len(decisions),
        "studentEvents": snapshots["student_default"]["eventCount"],
        "jobEvents": snapshots["job_application"]["eventCount"],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(build(args.output_dir.resolve())))


if __name__ == "__main__":
    main()

