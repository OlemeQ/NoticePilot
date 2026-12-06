#!/usr/bin/env python3
"""JSON-lines bridge for the internal PostgreSQL academic runtime.

Standard output is protocol-only.  The bridge deliberately reduces all
database failures to a small public error-code set and never serializes a DSN,
SQLSTATE, raw payload, source-link identifier, or traceback.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping


class BridgeRequestError(ValueError):
    pass


class AcademicDirectFeedNotFoundError(RuntimeError):
    pass


class AcademicDirectFeedConflictError(RuntimeError):
    pass


def _canonical_utc_timestamp(value: object) -> str:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        raise BridgeRequestError("invalid academic direct-feed provisioning result") from None
    if parsed.tzinfo is None:
        raise BridgeRequestError("invalid academic direct-feed provisioning result")
    return parsed.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _parse_args() -> argparse.Namespace:
    repository_root = Path(__file__).resolve().parents[2]
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument(
        "--foundation-root",
        type=Path,
        default=repository_root / "packages" / "noticepilot-knu-crawler",
    )
    return parser.parse_args()


def _require_exact_object(value: Any, *, keys: set[str], label: str) -> Mapping[str, Any]:
    if not isinstance(value, dict) or set(value) != keys:
        raise BridgeRequestError(f"invalid {label}")
    return value


class AcademicPostgresBridge:
    def __init__(self, foundation_root: Path) -> None:
        root = foundation_root.resolve()
        if not root.is_dir():
            raise RuntimeError("academic runtime is unavailable")
        sys.path.insert(0, str(root))
        self.database_url = os.environ.get("NOTICEPILOT_ACADEMIC_DATABASE_URL")
        if not isinstance(self.database_url, str) or not self.database_url:
            raise RuntimeError("academic runtime is unavailable")
        from persistence.postgres_academic_companion_store import (  # pylint: disable=import-outside-toplevel
            PostgresAcademicCompanionStore,
        )
        from noticepilot_postgres_direct_feed import (  # pylint: disable=import-outside-toplevel
            DirectFeedIntegrityError,
            DirectFeedUnavailableError,
            provision_direct_feed,
            render_direct_feed,
        )

        self.store = PostgresAcademicCompanionStore(foundation_root=root)
        self.direct_feed_integrity_error = DirectFeedIntegrityError
        self.direct_feed_unavailable_error = DirectFeedUnavailableError
        self.provision_direct_feed = provision_direct_feed
        self.render_direct_feed = render_direct_feed

    @staticmethod
    def _activation_dto(result: Any) -> dict[str, Any]:
        return {
            "schemaVersion": "noticepilot.academicActivationResult.v0.1",
            "status": result.status,
            "calendarEventId": result.calendar_event_id,
            "activeRevisionId": result.active_revision_id,
            "headGeneration": result.head_generation,
            "eligibilityDecision": dict(result.eligibility_decision),
        }

    def get_readiness(self, params: Any) -> dict[str, str]:
        _require_exact_object(params, keys=set(), label="readiness parameters")
        return {"status": "ready" if self.store.readiness() else "unavailable"}

    def activate_academic_revision(self, params: Any) -> dict[str, Any]:
        values = _require_exact_object(
            params,
            keys={
                "calendarEvent",
                "revision",
                "authority",
                "expectedActiveRevisionId",
                "expectedHeadGeneration",
            },
            label="academic activation parameters",
        )
        from persistence.academic_companion_store import (  # pylint: disable=import-outside-toplevel
            AcademicActivationRequest,
        )

        result = self.store.activate(
            AcademicActivationRequest(
                calendar_event=values["calendarEvent"],
                revision=values["revision"],
                authority=values["authority"],
                expected_active_revision_id=values["expectedActiveRevisionId"],
                expected_head_generation=values["expectedHeadGeneration"],
            )
        )
        return self._activation_dto(result)

    def get_academic_event_status(self, params: Any) -> dict[str, Any]:
        values = _require_exact_object(
            params,
            keys={"calendarEventId"},
            label="academic event status parameters",
        )
        calendar_event_id = values["calendarEventId"]
        if not isinstance(calendar_event_id, str):
            raise BridgeRequestError("invalid calendar event ID")
        context = self.store.load_active_context(calendar_event_id)
        from persistence.persisted_academic_eligibility import (  # pylint: disable=import-outside-toplevel
            evaluate_persisted_academic_eligibility,
        )

        return {
            "calendarEventId": calendar_event_id,
            "activeRevisionId": context["calendarEvent"]["activeRevisionId"],
            "headGeneration": context["headGeneration"],
            "eligibilityDecision": dict(evaluate_persisted_academic_eligibility(context)),
        }

    def render_academic_direct_feed(self, params: Any) -> dict[str, Any]:
        values = _require_exact_object(
            params,
            keys={"token"},
            label="academic direct-feed parameters",
        )
        if not isinstance(values["token"], str):
            raise BridgeRequestError("invalid capability token")
        result = self.render_direct_feed(
            database_url=self.database_url,
            token=values["token"],
        )
        if result is None:
            raise AcademicDirectFeedNotFoundError()
        return {
            "schemaVersion": "noticepilot.academicDirectFeedRender.v0.1",
            "eventCount": result.event_count,
            "bodyBase64": base64.b64encode(result.body).decode("ascii"),
        }

    def provision_academic_direct_feed(self, params: Any) -> dict[str, Any]:
        values = _require_exact_object(params, keys={"subscriptionProfile", "subscriptionBundles"}, label="academic direct-feed provisioning parameters")
        if not isinstance(values["subscriptionProfile"], dict) or not isinstance(values["subscriptionBundles"], list):
            raise BridgeRequestError("invalid academic direct-feed provisioning request")
        try:
            result = self.provision_direct_feed(database_url=self.database_url, subscription_profile=values["subscriptionProfile"], subscription_bundles=values["subscriptionBundles"])
        except ValueError:
            raise BridgeRequestError("invalid academic direct-feed provisioning request") from None
        except self.direct_feed_integrity_error:
            raise AcademicDirectFeedConflictError() from None
        return {
            "schemaVersion": "noticepilot.academicDirectFeedProvisionResult.v0.1",
            "profileId": result.profile_id, "profileRevision": result.profile_revision,
            "calendarName": values["subscriptionProfile"].get("calendarName"), "status": result.status,
            "tokenFingerprint": result.token_fingerprint, "subscriptionPath": result.subscription_path,
            "subscribedAt": _canonical_utc_timestamp(result.subscribed_at), "persistsAcrossRestart": True,
        }

    def dispatch(self, request: Any) -> tuple[str, Mapping[str, Any]]:
        values = _require_exact_object(
            request,
            keys={"id", "method", "params"},
            label="bridge request",
        )
        request_id = values["id"]
        method = values["method"]
        if not isinstance(request_id, str) or not request_id:
            raise BridgeRequestError("invalid request ID")
        if method == "get_readiness":
            return request_id, self.get_readiness(values["params"])
        if method == "activate_academic_revision":
            return request_id, self.activate_academic_revision(values["params"])
        if method == "get_academic_event_status":
            return request_id, self.get_academic_event_status(values["params"])
        if method == "render_academic_direct_feed":
            return request_id, self.render_academic_direct_feed(values["params"])
        if method == "provision_academic_direct_feed":
            return request_id, self.provision_academic_direct_feed(values["params"])
        raise BridgeRequestError("unsupported bridge method")


def _error_code(error: Exception) -> str:
    from persistence.academic_companion_store import (  # pylint: disable=import-outside-toplevel
        AcademicConflictError,
        AcademicIntegrityError,
        AcademicNotFoundError,
        AcademicStoreUnavailableError,
        AcademicStoreValidationError,
    )

    if isinstance(error, (BridgeRequestError, AcademicStoreValidationError)):
        return "invalid_request"
    if isinstance(error, AcademicDirectFeedNotFoundError):
        return "not_found"
    if isinstance(error, AcademicDirectFeedConflictError):
        return "conflict"
    if isinstance(error, AcademicNotFoundError):
        return "not_found"
    if isinstance(error, AcademicConflictError):
        return "conflict"
    if isinstance(error, AcademicIntegrityError):
        return "integrity_error"
    if isinstance(error, AcademicStoreUnavailableError):
        return "unavailable"
    try:
        from noticepilot_postgres_direct_feed import (  # pylint: disable=import-outside-toplevel
            DirectFeedIntegrityError,
            DirectFeedUnavailableError,
        )
        if isinstance(error, DirectFeedIntegrityError):
            return "integrity_error"
        if isinstance(error, DirectFeedUnavailableError):
            return "unavailable"
    except Exception:
        pass
    return "unavailable"


def _write_response(payload: Mapping[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def main() -> int:
    args = _parse_args()
    bridge = AcademicPostgresBridge(args.foundation_root)
    for line in sys.stdin:
        request_id: Any = None
        try:
            request = json.loads(line)
            if isinstance(request, dict):
                request_id = request.get("id")
            request_id, result = bridge.dispatch(request)
            _write_response({"id": request_id, "ok": True, "result": result})
        except Exception as error:  # Keep the framing process alive after a bad call.
            _write_response(
                {
                    "id": request_id if isinstance(request_id, str) else None,
                    "ok": False,
                    "error": {"code": _error_code(error)},
                }
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
