from __future__ import annotations

from contextlib import redirect_stderr
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import knu_crawler_probe
import knu_observation_collector


class AttachmentLinkOnlyContractTests(unittest.TestCase):
    def test_safe_legacy_attachment_cli_options_remain_accepted(self) -> None:
        with redirect_stderr(StringIO()):
            try:
                probe_args = knu_crawler_probe.build_arg_parser().parse_args(
                    ["--download", "none"]
                )
            except SystemExit:
                self.fail("the safe legacy --download none option was rejected")
        self.assertEqual(probe_args.download, "none")

        observation_parser = knu_observation_collector.build_parser()
        for policy in ("none", "metadata"):
            with self.subTest(policy=policy):
                with redirect_stderr(StringIO()):
                    try:
                        args = observation_parser.parse_args(
                            ["--attachment-policy", policy]
                        )
                    except SystemExit:
                        self.fail(
                            f"the safe legacy attachment policy {policy!r} was rejected"
                        )
                self.assertEqual(args.attachment_policy, policy)

    def test_probe_cli_rejects_attachment_download_modes(self) -> None:
        parser = knu_crawler_probe.build_arg_parser()

        for mode in ("first", "all"):
            with self.subTest(mode=mode):
                with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                    parser.parse_args(["--download", mode])

    def test_observation_cli_rejects_attachment_download_policies(self) -> None:
        parser = knu_observation_collector.build_parser()

        for policy in ("selective", "all"):
            with self.subTest(policy=policy):
                with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                    parser.parse_args(["--attachment-policy", policy])

    def test_observation_profile_rejects_non_metadata_attachment_policy(self) -> None:
        with TemporaryDirectory() as temporary_directory:
            config_path = Path(temporary_directory) / "profiles.json"
            config_path.write_text(
                json.dumps(
                    {
                        "schemaVersion": "noticepilot.knuCollectionProfiles.v0.1",
                        "profiles": {
                            "unsafe": {
                                "boards": ["720"],
                                "publishedFrom": None,
                                "publishedThrough": None,
                                "attachmentPolicy": "selective",
                            }
                        },
                    }
                ),
                encoding="utf-8",
            )
            args = knu_observation_collector.build_parser().parse_args(
                ["--profiles-config", str(config_path), "--profile", "unsafe"]
            )

            with self.assertRaisesRegex(ValueError, "metadata-only"):
                knu_observation_collector.resolve_profile(args)

    def test_observation_profile_normalizes_safe_none_policy_to_metadata(self) -> None:
        with TemporaryDirectory() as temporary_directory:
            config_path = Path(temporary_directory) / "profiles.json"
            config_path.write_text(
                json.dumps(
                    {
                        "schemaVersion": "noticepilot.knuCollectionProfiles.v0.1",
                        "profiles": {
                            "safe": {
                                "boards": ["720"],
                                "publishedFrom": None,
                                "publishedThrough": None,
                                "attachmentPolicy": "none",
                            }
                        },
                    }
                ),
                encoding="utf-8",
            )
            args = knu_observation_collector.build_parser().parse_args(
                ["--profiles-config", str(config_path), "--profile", "safe"]
            )

            try:
                profile = knu_observation_collector.resolve_profile(args)
            except ValueError:
                self.fail("the safe none policy was rejected instead of normalized")

            self.assertEqual(profile["attachmentPolicy"], "metadata")

    def test_bundled_observation_profiles_are_metadata_only(self) -> None:
        package_root = Path(__file__).resolve().parents[1]
        profiles = knu_observation_collector.load_profiles(
            package_root / "configs" / "knu_collection_profiles.v0.1.json"
        )

        self.assertEqual(
            {profile.get("attachmentPolicy") for profile in profiles.values()},
            {"metadata"},
        )


if __name__ == "__main__":
    unittest.main()
