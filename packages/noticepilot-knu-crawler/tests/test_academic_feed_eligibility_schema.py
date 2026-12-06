from __future__ import annotations

import json
import sys
import unittest
from copy import deepcopy
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from runtime.academic_feed_eligibility import (
    AcademicEligibilityValidationError,
    validate_academic_feed_eligibility_decision,
    validate_academic_feed_eligibility_input_view,
)
from runtime.academic_revision_authority_adapter import (
    AcademicAuthorityValidationError,
    validate_academic_calendar_revision_authority,
)

FIXTURE = ROOT / "tests" / "fixtures" / "academic-feed-eligibility-v0.1.json"
SCHEMA_ROOT = ROOT / "schemas" / "academic-feed-eligibility"


class AcademicFeedEligibilitySchemaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
        cls.samples = {
            "authority": fixture["authorityBase"],
            "input": fixture["academicInputBase"],
            "decision": fixture["decisionBase"],
        }
        cls.schemas = {
            "authority": json.loads((SCHEMA_ROOT / "academic-calendar-revision-authority.v0.1.schema.json").read_text(encoding="utf-8")),
            "input": json.loads((SCHEMA_ROOT / "academic-feed-eligibility-input-view.v0.1.schema.json").read_text(encoding="utf-8")),
            "decision": json.loads((SCHEMA_ROOT / "academic-feed-eligibility-decision.v0.1.schema.json").read_text(encoding="utf-8")),
        }
        cls.runtime_validators = {
            "authority": validate_academic_calendar_revision_authority,
            "input": validate_academic_feed_eligibility_input_view,
            "decision": validate_academic_feed_eligibility_decision,
        }

    def test_schema_declarations_match_contract(self) -> None:
        expected_versions = {
            "authority": "noticepilot.academicCalendarRevisionAuthority.v0.1",
            "input": "noticepilot.academicFeedEligibilityInputView.v0.1",
            "decision": "noticepilot.academicFeedEligibilityDecision.v0.1",
        }

        def assert_strict(schema: dict[str, object]) -> None:
            if schema.get("type") == "object":
                self.assertIs(schema.get("additionalProperties"), False)
            for value in schema.values():
                if isinstance(value, dict):
                    assert_strict(value)
                elif isinstance(value, list):
                    for item in value:
                        if isinstance(item, dict):
                            assert_strict(item)

        for name, schema in self.schemas.items():
            self.assertEqual(schema["$schema"], "https://json-schema.org/draft/2020-12/schema")
            self.assertEqual(schema["type"], "object")
            self.assertEqual(set(schema["required"]), set(schema["properties"]))
            self.assertEqual(schema["properties"]["schemaVersion"]["const"], expected_versions[name])
            assert_strict(schema)

        authority_properties = self.schemas["authority"]["properties"]
        self.assertEqual(authority_properties["calendarEventId"]["pattern"], "^evt_[0-9a-f]{32}$")
        self.assertEqual(authority_properties["calendarEventRevisionId"]["pattern"], "^evrev_[0-9a-f]{32}$")
        self.assertEqual(
            authority_properties["academicCalendarScopeId"]["enum"],
            ["chuncheon_samcheok", "gangneung_wonju"],
        )
        self.assertEqual(authority_properties["reviewState"]["enum"], ["auto_confirmed", "requires_review", "unknown"])
        self.assertEqual(
            authority_properties["representativeSourcePublicationStatus"]["enum"],
            ["published_official_url", "published_safe_list_fallback", "withheld", "absent"],
        )
        self.assertEqual(
            authority_properties["representativeSourceLinkId"]["oneOf"],
            [
                {"type": "string", "pattern": "^evsrc_[0-9a-f]{32}$"},
                {"type": "null"},
            ],
        )
        self.assertEqual(
            self.schemas["authority"]["if"]["properties"]["representativeSourcePublicationStatus"],
            {"const": "absent"},
        )
        self.assertEqual(
            self.schemas["authority"]["then"]["properties"]["representativeSourceLinkId"],
            {"type": "null"},
        )
        self.assertEqual(
            self.schemas["authority"]["else"]["properties"]["representativeSourceLinkId"],
            {"type": "string", "pattern": "^evsrc_[0-9a-f]{32}$"},
        )
        input_properties = self.schemas["input"]["properties"]
        self.assertEqual(input_properties["calendarEventId"]["pattern"], "^evt_[0-9a-f]{32}$")
        self.assertEqual(input_properties["activeRevisionId"]["pattern"], "^evrev_[0-9a-f]{32}$")
        self.assertEqual(input_properties["authorityRevisionId"]["pattern"], "^evrev_[0-9a-f]{32}$")
        self.assertEqual(input_properties["activeRevisionReviewState"]["enum"], ["auto_confirmed", "requires_review", "unknown"])
        self.assertEqual(input_properties["academicCalendarScopeId"]["enum"], ["chuncheon_samcheok", "gangneung_wonju"])
        self.assertEqual(
            self.schemas["decision"]["properties"]["reason"]["enum"],
            [
                "review_state_requires_review",
                "review_state_unknown",
                "invalid_normalized_date",
                "missing_authoritative_operational_date",
                "representative_source_withheld",
                "eligible_active_revision_confirmed",
            ],
        )

    def test_valid_examples_pass_runtime_instance_validation(self) -> None:
        for name, sample in self.samples.items():
            with self.subTest(name=name):
                self.runtime_validators[name](sample)

    def test_unknown_property_is_rejected(self) -> None:
        for name, sample in self.samples.items():
            with self.subTest(name=name):
                invalid = deepcopy(sample)
                invalid["unknown"] = True
                with self.assertRaises((AcademicAuthorityValidationError, AcademicEligibilityValidationError)):
                    self.runtime_validators[name](invalid)

    def test_missing_required_field_is_rejected(self) -> None:
        for name, sample in self.samples.items():
            with self.subTest(name=name):
                invalid = deepcopy(sample)
                invalid.pop("schemaVersion")
                with self.assertRaises((AcademicAuthorityValidationError, AcademicEligibilityValidationError)):
                    self.runtime_validators[name](invalid)

    def test_wrong_schema_version_and_enum_are_rejected(self) -> None:
        enum_fields = {"authority": "reviewState", "input": "academicCalendarScopeId", "decision": "reason"}
        for name, sample in self.samples.items():
            with self.subTest(name=name, kind="version"):
                wrong_version = deepcopy(sample)
                wrong_version["schemaVersion"] = "noticepilot.wrong.v0.1"
                with self.assertRaises((AcademicAuthorityValidationError, AcademicEligibilityValidationError)):
                    self.runtime_validators[name](wrong_version)
            with self.subTest(name=name, kind="enum"):
                wrong_enum = deepcopy(sample)
                wrong_enum[enum_fields[name]] = "unsupported"
                with self.assertRaises((AcademicAuthorityValidationError, AcademicEligibilityValidationError)):
                    self.runtime_validators[name](wrong_enum)

    def test_wrong_type_and_invalid_id_are_rejected(self) -> None:
        type_fields = {"authority": "hasValidNormalizedDate", "input": "hasAuthoritativeOperationalDate", "decision": "eligible"}
        for name, sample in self.samples.items():
            with self.subTest(name=name, kind="type"):
                wrong_type = deepcopy(sample)
                wrong_type[type_fields[name]] = "true"
                with self.assertRaises((AcademicAuthorityValidationError, AcademicEligibilityValidationError)):
                    self.runtime_validators[name](wrong_type)
            if name != "decision":
                with self.subTest(name=name, kind="id"):
                    wrong_id = deepcopy(sample)
                    wrong_id["calendarEventId"] = "evt_not_an_opaque_id"
                    with self.assertRaises((AcademicAuthorityValidationError, AcademicEligibilityValidationError)):
                        self.runtime_validators[name](wrong_id)

    def test_representative_source_status_and_link_id_matrix(self) -> None:
        valid_source_link_id = "evsrc_cccccccccccccccccccccccccccccccc"
        valid_cases = [
            ("absent", None),
            ("published_official_url", valid_source_link_id),
            ("published_safe_list_fallback", valid_source_link_id),
            ("withheld", valid_source_link_id),
        ]
        for status, source_link_id in valid_cases:
            with self.subTest(valid=(status, source_link_id)):
                authority = deepcopy(self.samples["authority"])
                authority["representativeSourcePublicationStatus"] = status
                authority["representativeSourceLinkId"] = source_link_id
                validate_academic_calendar_revision_authority(authority)

        invalid_cases = [
            ("absent", valid_source_link_id),
            ("published_official_url", None),
            ("published_safe_list_fallback", None),
            ("withheld", None),
            ("published_official_url", "anything"),
            ("withheld", "evsrc_short"),
        ]
        for status, source_link_id in invalid_cases:
            with self.subTest(invalid=(status, source_link_id)):
                authority = deepcopy(self.samples["authority"])
                authority["representativeSourcePublicationStatus"] = status
                authority["representativeSourceLinkId"] = source_link_id
                with self.assertRaises(AcademicAuthorityValidationError):
                    validate_academic_calendar_revision_authority(authority)


if __name__ == "__main__":
    unittest.main()
