"""Strict campus companion policy for personal published-notice feeds."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal
from unicodedata import category, normalize


CAMPUS_COMPANION_SCHEMA_VERSION = (
    "noticepilot.publishedNoticeCampusCompanion.v0.1"
)
CAMPUS_PREFERENCE_SCHEMA_VERSION = (
    "noticepilot.publishedNoticeCampusPreference.v0.1"
)
PHYSICAL_CAMPUS_ORDER = (
    "chuncheon",
    "samcheok",
    "dogye",
    "gangneung_wonju",
)
CAMPUS_LABELS = {
    "chuncheon": "춘천",
    "samcheok": "삼척",
    "dogye": "도계",
    "gangneung_wonju": "강릉원주",
}

CampusScope = Literal["specific", "all", "unknown"]


class PublishedNoticeCampusError(ValueError):
    """Stable fail-closed error for campus companion consumers."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _fail(code: str) -> None:
    raise PublishedNoticeCampusError(code)


def _normalized_source_label(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or any(
        category(character) == "Cc" for character in value
    ):
        _fail("campus_invalid")
    normalized = " ".join(normalize("NFC", value).split())
    if len(normalized) > 120:
        _fail("campus_invalid")
    return normalized or None


def _classified_fields(
    label: str | None,
) -> tuple[CampusScope, tuple[str, ...]]:
    if label is None:
        return "unknown", ()
    if label.upper() == "ALL" or "전체" in label:
        return "all", PHYSICAL_CAMPUS_ORDER
    detected = {
        campus
        for campus, present in (
            ("chuncheon", "춘천" in label),
            ("samcheok", "삼척" in label),
            ("dogye", "도계" in label),
            (
                "gangneung_wonju",
                "강릉" in label or "원주" in label,
            ),
        )
        if present
    }
    campuses = tuple(
        campus for campus in PHYSICAL_CAMPUS_ORDER if campus in detected
    )
    if not campuses:
        return "unknown", ()
    if campuses == PHYSICAL_CAMPUS_ORDER:
        return "all", PHYSICAL_CAMPUS_ORDER
    return "specific", campuses


def _validate_companion(value: object) -> "PublishedNoticeCampusCompanion":
    if not isinstance(value, PublishedNoticeCampusCompanion):
        _fail("campus_invalid")
    if value.schema_version != CAMPUS_COMPANION_SCHEMA_VERSION:
        _fail("campus_invalid")
    if not isinstance(value.campuses, tuple):
        _fail("campus_invalid")
    if value.source_label != _normalized_source_label(value.source_label):
        _fail("campus_invalid")
    expected_scope, expected_campuses = _classified_fields(value.source_label)
    if value.scope != expected_scope or value.campuses != expected_campuses:
        _fail("campus_invalid")
    return value


@dataclass(frozen=True, slots=True)
class PublishedNoticeCampusCompanion:
    schema_version: str
    scope: CampusScope
    campuses: tuple[str, ...]
    source_label: str | None

    def __post_init__(self) -> None:
        _validate_companion(self)


def _canonical_preference_selection(values: object) -> tuple[str, ...]:
    if (
        isinstance(values, (str, bytes, bytearray))
        or not isinstance(values, Sequence)
        or not values
        or any(
            not isinstance(campus, str)
            or campus not in PHYSICAL_CAMPUS_ORDER
            for campus in values
        )
        or len(set(values)) != len(values)
    ):
        _fail("preference_invalid")
    canonical = tuple(
        campus for campus in PHYSICAL_CAMPUS_ORDER if campus in values
    )
    if tuple(values) != canonical:
        _fail("preference_invalid")
    return canonical


@dataclass(frozen=True, slots=True)
class PublishedNoticeCampusPreference:
    schema_version: str
    selected_campuses: tuple[str, ...]
    include_all: bool
    include_unknown: bool

    def __post_init__(self) -> None:
        if (
            self.schema_version != CAMPUS_PREFERENCE_SCHEMA_VERSION
            or not isinstance(self.selected_campuses, tuple)
            or type(self.include_all) is not bool
            or type(self.include_unknown) is not bool
        ):
            _fail("preference_invalid")
        _canonical_preference_selection(self.selected_campuses)


def classify_published_notice_campus(
    source_label: object,
) -> PublishedNoticeCampusCompanion:
    """Classify only the reviewed list-metadata campus label vocabulary."""

    label = _normalized_source_label(source_label)
    scope, campuses = _classified_fields(label)
    return PublishedNoticeCampusCompanion(
        CAMPUS_COMPANION_SCHEMA_VERSION,
        scope,
        campuses,
        label,
    )


def published_notice_matches_campus_preference(
    companion: PublishedNoticeCampusCompanion,
    *,
    selected_campuses: Sequence[str],
    include_all: bool,
    include_unknown: bool,
) -> bool:
    """Apply a strict personal campus preference without title inference."""

    companion = _validate_companion(companion)
    if (
        type(include_all) is not bool
        or type(include_unknown) is not bool
    ):
        _fail("preference_invalid")
    canonical_selection = _canonical_preference_selection(selected_campuses)
    if companion.scope == "all":
        return include_all
    if companion.scope == "unknown":
        return include_unknown
    return bool(set(companion.campuses) & set(canonical_selection))


def _source_title(value: object) -> str:
    if not isinstance(value, str) or any(
        category(character) == "Cc" for character in value
    ):
        _fail("summary_invalid")
    normalized = " ".join(normalize("NFC", value).split())
    if not normalized or len(normalized) > 500 or normalized != value:
        _fail("summary_invalid")
    return normalized


def _campus_prefix(companion: PublishedNoticeCampusCompanion) -> str:
    if companion.scope == "all":
        return "[전체]"
    if companion.scope == "unknown":
        return "[캠퍼스 확인 필요]"
    labels = "·".join(CAMPUS_LABELS[campus] for campus in companion.campuses)
    return f"[{labels}]"


def format_published_notice_summary(
    source_title: object,
    companion: PublishedNoticeCampusCompanion,
) -> str:
    """Create the personal display summary while preserving the source title."""

    title = _source_title(source_title)
    companion = _validate_companion(companion)
    prefix = _campus_prefix(companion)
    return title if title.startswith(prefix) else f"{prefix} {title}"


__all__ = [
    "CAMPUS_COMPANION_SCHEMA_VERSION",
    "CAMPUS_PREFERENCE_SCHEMA_VERSION",
    "CAMPUS_LABELS",
    "PHYSICAL_CAMPUS_ORDER",
    "PublishedNoticeCampusCompanion",
    "PublishedNoticeCampusError",
    "PublishedNoticeCampusPreference",
    "classify_published_notice_campus",
    "format_published_notice_summary",
    "published_notice_matches_campus_preference",
]
