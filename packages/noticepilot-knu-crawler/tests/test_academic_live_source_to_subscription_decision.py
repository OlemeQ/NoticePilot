from __future__ import annotations

import hashlib
import json
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "academic-live-source-to-subscription-ics-decision-v1.json"
ARCHITECTURE_ROOT = ROOT.parents[1] / "docs" / "architecture"
DECISION_DOCUMENT = ARCHITECTURE_ROOT / "academic-live-source-to-subscription-ics-decision-v1.md"

# These are creator-authority records that predate Task 11-QRS.  This
# amendment may cite them, but must not rewrite their historical meaning.
HISTORICAL_AUTHORITY_SHA256 = {
    ARCHITECTURE_ROOT / "calendar-event-academic-runtime-decision-v1.md": "191faadfafa7666f1aa62eb371182e8eb3c41d7e48b794c6fe60fc898c5b848d",
    ROOT / "tests" / "fixtures" / "calendar-event-academic-runtime-decision-v1.json": "69f59184cea308ae93bc61fa839cc3b7e3eff1da4af3a18e8283d43b23a23514",
    ARCHITECTURE_ROOT / "common-calendar-event-academic-compatibility-authority.md": "0a430cd0925b4fbf76cfc3454a24fdfa08b1b7b560a89753f596b967255552dd",
    ARCHITECTURE_ROOT / "official-academic-calendar-contract.md": "9924dd85d17af0356c9d352cd72bf0175e081f3a060be677191ee9b4712391b9",
}

EXPECTED_FIXTURE = {
    "schemaVersion": "noticepilot.academicLiveSourceToSubscriptionIcsDecision.v1",
    "decisionStatus": "approved_for_task11_qrs_implementation",
    "authorizedImplementation": {
        "liveSourceCapture": {"institutionId": "kangwon.ac.kr", "boardIds": ["714", "873"]},
        "parentRepresentationAndResolution": True,
        "immutableSourceToParentBinding": True,
        "sourceProvenance": True,
        "approvedBindingActivation": True,
        "existingDirectFeedIntegration": True,
        "subscriptionIcs": True,
        "privateOperatorRun": True,
    },
    "preservedContracts": {
        "academicLiveSourceObservationMigration": "0006_academic_live_source_observation",
        "generalNotice": ["S27", "S28"],
        "strictSchemaVersions": True,
        "opaqueIds": True,
        "standardIcsUrl": "deferred",
    },
    "sourceIdentity": {
        "institutionId": "kangwon.ac.kr",
        "identityFields": ["institution_id", "board_id", "pst_sn"],
        "boardScopes": {"714": "chuncheon_samcheok", "873": "gangneung_wonju"},
    },
    "activationBoundary": {
        "automaticProfileCreationFromCapture": False,
        "automaticFeedCreationFromCapture": False,
        "automaticActivationFromCapture": False,
        "activationRequiresApprovedImmutableBinding": True,
    },
    "prohibitions": {
        "publicApi": False,
        "scheduler": False,
        "production": False,
        "productionDatabase": False,
        "generalRegistryExpansion": False,
        "missingObservationCancellation": False,
        "genericCorrectionAutoactivation": False,
        "profileSchemaChanges": False,
    },
}


class AcademicLiveSourceToSubscriptionDecisionTests(unittest.TestCase):
    def test_fixture_is_the_exact_creator_authority_amendment(self) -> None:
        fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
        self.assertEqual(fixture, EXPECTED_FIXTURE)

    def test_document_carries_the_same_status_and_boundaries(self) -> None:
        document = DECISION_DOCUMENT.read_text(encoding="utf-8")
        self.assertIn("`decisionStatus` is `approved_for_task11_qrs_implementation`", document)
        for required_text in (
            "boards 714 and 873",
            "parent representation and resolution",
            "immutable source-to-parent binding",
            "existing direct-feed integration",
            "subscription ICS",
            "private operator run",
            "0006_academic_live_source_observation",
            "general Notice S27/S28",
            "strict schema versions",
            "opaque IDs",
            "standard ICS `URL` property remains deferred",
            "public API",
            "scheduler",
            "production database",
            "missing-observation cancellation",
            "generic correction autoactivation",
            "profile schema changes",
        ):
            self.assertIn(required_text, document)

    def test_historical_authority_records_are_unchanged(self) -> None:
        for path, expected_sha256 in HISTORICAL_AUTHORITY_SHA256.items():
            self.assertEqual(
                hashlib.sha256(path.read_bytes()).hexdigest(),
                expected_sha256,
                path.name,
            )


if __name__ == "__main__":
    unittest.main()
