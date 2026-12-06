#!/usr/bin/env python3
"""Protocol-only bridge for the published-notice PostgreSQL subscription."""

from __future__ import annotations

import argparse
import base64
import json
import os
import sys
from pathlib import Path
from typing import Any, Mapping


class BridgeRequestError(ValueError):
    pass


class PublishedNoticeFeedNotFoundError(RuntimeError):
    pass


def _parse_args() -> argparse.Namespace:
    repository_root = Path(__file__).resolve().parents[2]
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument(
        "--foundation-root",
        type=Path,
        default=repository_root / "packages" / "noticepilot-knu-crawler",
    )
    return parser.parse_args()


def _require_exact_object(
    value: Any,
    *,
    keys: set[str],
    label: str,
) -> Mapping[str, Any]:
    if not isinstance(value, dict) or set(value) != keys:
        raise BridgeRequestError(f"invalid {label}")
    return value


def _require_string(value: object, *, label: str) -> str:
    if not isinstance(value, str):
        raise BridgeRequestError(f"invalid {label}")
    return value


def _require_board_ids(value: object, validator: Any) -> list[str]:
    if not isinstance(value, list):
        raise BridgeRequestError("invalid board selection")
    try:
        return list(validator(value))
    except (TypeError, ValueError):
        raise BridgeRequestError("invalid board selection") from None


class PublishedNoticeSubscriptionBridge:
    def __init__(self, foundation_root: Path) -> None:
        root = foundation_root.resolve()
        if not root.is_dir():
            raise RuntimeError("published-notice subscription runtime is unavailable")
        sys.path.insert(0, str(root))
        self.database_url = os.environ.get(
            "NOTICEPILOT_PUBLISHED_NOTICE_DATABASE_URL"
        )
        if not isinstance(self.database_url, str) or not self.database_url:
            raise RuntimeError("published-notice subscription runtime is unavailable")

        from noticepilot_published_notice_subscription import (  # pylint: disable=import-outside-toplevel
            create_published_notice_subscription,
            get_published_notice_subscription_status,
            replace_published_notice_subscription_profile,
            resolve_published_notice_subscription,
            revoke_published_notice_subscription,
            rotate_published_notice_subscription_capability,
            validate_published_notice_board_ids,
        )
        from noticepilot_published_notice_ics import (  # pylint: disable=import-outside-toplevel
            project_personal_published_notice_entries,
            serialize_personal_published_notice_calendar_ics,
        )
        from persistence.postgres_published_notice_calendar_store import (  # pylint: disable=import-outside-toplevel
            PostgresPublishedNoticeCalendarStore,
        )

        self.create_subscription = create_published_notice_subscription
        self.get_status = get_published_notice_subscription_status
        self.replace_profile = replace_published_notice_subscription_profile
        self.resolve_subscription = resolve_published_notice_subscription
        self.revoke_subscription = revoke_published_notice_subscription
        self.rotate_capability = rotate_published_notice_subscription_capability
        self.validate_board_ids = validate_published_notice_board_ids
        self.project_personal_entries = project_personal_published_notice_entries
        self.serialize_personal_ics = serialize_personal_published_notice_calendar_ics
        self.store_type = PostgresPublishedNoticeCalendarStore

    @staticmethod
    def _provision_dto(result: Any) -> dict[str, Any]:
        return {
            "schemaVersion": "noticepilot.publishedNoticeFeedProvisionResult.v0.1",
            "profileId": result.profile_id,
            "profileRevision": result.profile_revision,
            "feedId": result.feed_id,
            "calendarName": result.calendar_name,
            "selection": {"boardIds": list(result.board_ids)},
            "status": result.status,
            "tokenFingerprint": result.token_fingerprint,
            "subscriptionPath": result.subscription_path,
            "issuedAt": result.issued_at,
            "persistsAcrossRestart": result.persists_across_restart,
        }

    @staticmethod
    def _status_dto(result: Any) -> dict[str, Any]:
        return {
            "schemaVersion": "noticepilot.publishedNoticeFeedStatus.v0.1",
            "profileId": result.profile_id,
            "profileRevision": result.profile_revision,
            "feedId": result.feed_id,
            "calendarName": result.calendar_name,
            "selection": {"boardIds": list(result.board_ids)},
            "status": result.status,
            "tokenFingerprint": result.token_fingerprint,
            "createdAt": result.created_at,
            "updatedAt": result.updated_at,
            "tokenRotatedAt": result.token_rotated_at,
            "persistsAcrossRestart": result.persists_across_restart,
        }

    def create_published_notice_subscription(
        self,
        params: Any,
    ) -> dict[str, Any]:
        values = _require_exact_object(
            params,
            keys={"calendarName", "boardIds"},
            label="published-notice subscription parameters",
        )
        result = self.create_subscription(
            database_url=self.database_url,
            calendar_name=_require_string(
                values["calendarName"],
                label="calendar name",
            ),
            board_ids=_require_board_ids(
                values["boardIds"],
                self.validate_board_ids,
            ),
        )
        return self._provision_dto(result)

    def get_published_notice_subscription_status(
        self,
        params: Any,
    ) -> dict[str, Any]:
        values = _require_exact_object(
            params,
            keys={"profileId"},
            label="published-notice status parameters",
        )
        result = self.get_status(
            database_url=self.database_url,
            profile_id=_require_string(values["profileId"], label="profile ID"),
        )
        return self._status_dto(result)

    def replace_published_notice_subscription_profile(
        self,
        params: Any,
    ) -> dict[str, Any]:
        values = _require_exact_object(
            params,
            keys={
                "profileId",
                "expectedProfileRevision",
                "calendarName",
                "boardIds",
            },
            label="published-notice profile parameters",
        )
        expected_revision = values["expectedProfileRevision"]
        if isinstance(expected_revision, bool) or not isinstance(expected_revision, int):
            raise BridgeRequestError("invalid expected profile revision")
        result = self.replace_profile(
            database_url=self.database_url,
            profile_id=_require_string(values["profileId"], label="profile ID"),
            expected_profile_revision=expected_revision,
            calendar_name=_require_string(
                values["calendarName"],
                label="calendar name",
            ),
            board_ids=_require_board_ids(
                values["boardIds"],
                self.validate_board_ids,
            ),
        )
        return self._status_dto(result)

    def rotate_published_notice_subscription_capability(
        self,
        params: Any,
    ) -> dict[str, Any]:
        values = _require_exact_object(
            params,
            keys={"profileId"},
            label="published-notice rotation parameters",
        )
        result = self.rotate_capability(
            database_url=self.database_url,
            profile_id=_require_string(values["profileId"], label="profile ID"),
        )
        return self._provision_dto(result)

    def revoke_published_notice_subscription(
        self,
        params: Any,
    ) -> dict[str, Any]:
        values = _require_exact_object(
            params,
            keys={"profileId"},
            label="published-notice revocation parameters",
        )
        result = self.revoke_subscription(
            database_url=self.database_url,
            profile_id=_require_string(values["profileId"], label="profile ID"),
        )
        return self._status_dto(result)

    def render_published_notice_feed(self, params: Any) -> dict[str, Any]:
        values = _require_exact_object(
            params,
            keys={"token"},
            label="published-notice render parameters",
        )
        resolved = self.resolve_subscription(
            database_url=self.database_url,
            token=_require_string(values["token"], label="capability token"),
        )
        if resolved is None:
            raise PublishedNoticeFeedNotFoundError()
        store = self.store_type(self.database_url)
        entries = store.list_entries(
            "kangwon.ac.kr",
            resolved.board_ids,
        )
        preference = store.load_campus_preference(resolved.feed_id)
        projected = self.project_personal_entries(
            entries=entries,
            preference=preference,
        )
        body = self.serialize_personal_ics(
            calendar_name=resolved.calendar_name,
            entries=entries,
            preference=preference,
        )
        return {
            "schemaVersion": "noticepilot.publishedNoticeFeedRender.v0.1",
            "eventCount": len(projected),
            "bodyBase64": base64.b64encode(body).decode("ascii"),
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
        operations = {
            "create_published_notice_subscription": self.create_published_notice_subscription,
            "get_published_notice_subscription_status": self.get_published_notice_subscription_status,
            "replace_published_notice_subscription_profile": self.replace_published_notice_subscription_profile,
            "rotate_published_notice_subscription_capability": self.rotate_published_notice_subscription_capability,
            "revoke_published_notice_subscription": self.revoke_published_notice_subscription,
            "render_published_notice_feed": self.render_published_notice_feed,
        }
        operation = operations.get(method)
        if operation is None:
            raise BridgeRequestError("unsupported bridge method")
        return request_id, operation(values["params"])


def _error_code(error: Exception) -> str:
    from noticepilot_published_notice_subscription import (  # pylint: disable=import-outside-toplevel
        PublishedNoticeSubscriptionConflictError,
        PublishedNoticeSubscriptionIntegrityError,
        PublishedNoticeSubscriptionNotFoundError,
        PublishedNoticeSubscriptionUnavailableError,
        PublishedNoticeSubscriptionValidationError,
    )
    from noticepilot_published_notice_ics import (  # pylint: disable=import-outside-toplevel
        PublishedNoticeIcsError,
    )
    from persistence.postgres_published_notice_calendar_store import (  # pylint: disable=import-outside-toplevel
        PublishedNoticeCalendarStoreError,
        PublishedNoticeCalendarStoreIntegrityError,
    )

    if isinstance(error, (BridgeRequestError, PublishedNoticeSubscriptionValidationError)):
        return "invalid_request"
    if isinstance(error, (PublishedNoticeFeedNotFoundError, PublishedNoticeSubscriptionNotFoundError)):
        return "not_found"
    if isinstance(error, PublishedNoticeSubscriptionConflictError):
        return "conflict"
    if isinstance(
        error,
        (
            PublishedNoticeSubscriptionIntegrityError,
            PublishedNoticeCalendarStoreIntegrityError,
            PublishedNoticeIcsError,
        ),
    ):
        return "integrity_error"
    if isinstance(
        error,
        (
            PublishedNoticeSubscriptionUnavailableError,
            PublishedNoticeCalendarStoreError,
        ),
    ):
        return "unavailable"
    return "unavailable"


def _write_response(payload: Mapping[str, Any]) -> None:
    sys.stdout.write(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
    )
    sys.stdout.flush()


def main() -> int:
    args = _parse_args()
    bridge = PublishedNoticeSubscriptionBridge(args.foundation_root)
    for line in sys.stdin:
        request_id: Any = None
        try:
            request = json.loads(line)
            if isinstance(request, dict):
                request_id = request.get("id")
            request_id, result = bridge.dispatch(request)
            _write_response({"id": request_id, "ok": True, "result": result})
        except Exception as error:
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
