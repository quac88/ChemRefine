"""Offline checks for the fork publisher. No credentials, network or real installers."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
FLOW = (HERE.parent / "workflows" / "quac-desktop.yml").read_text(encoding="utf-8")
SPEC = importlib.util.spec_from_file_location("controller", HERE / "desktop.py")
if SPEC is None or SPEC.loader is None:
    raise RuntimeError("Missing release controller")
controller = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(controller)
TIP = "1" * 40
EARLIER = "2" * 40
WORKER = "3" * 40
CONTROLLER = "4" * 40
OTHER = "5" * 40
VERSION = "2.0.0.dev4"
BUILD = VERSION + "-r1012"


class Source(unittest.TestCase):
    """Test fork dispatch inputs against a fake repository graph."""

    def setUp(self):
        self.helper = "QUAC_DESKTOP_BUILD_NUMBER"
        self.bundle = "QUAC_PREVIEW_PUBLIC_KEY"
        self.pin = {"revision": WORKER, "sha256": "6" * 64}
        self.existing = ""
        self.fake = patch.object(controller, "git", side_effect=self.git)
        self.fake.start()
        self.addCleanup(self.fake.stop)

    def git(self, root, *args):
        if args[0] in ("init", "remote", "fetch"):
            return ""
        if args[0] == "ls-remote":
            return self.existing
        if args[0] == "rev-parse":
            self.assertEqual(args[1], "refs/heads/feat/quac-desktop")
            return TIP
        if args[0] == "rev-list":
            self.assertEqual(args[1:], ("--first-parent", TIP))
            return TIP + "\n" + EARLIER
        if args[0] == "merge-base":
            if args[2] != WORKER:
                raise subprocess.CalledProcessError(1, "git")
            return ""
        if args[0] == "show":
            sha, file = args[1].split(":")
            self.assertIn(sha, [TIP, EARLIER])
            return {
                "pyproject.toml": f'[project]\nversion="{VERSION}"',
                "packaging/desktop/worker-releases.json": json.dumps({VERSION: {"main": self.pin}}),
                "packaging/desktop/portable_worker.py": self.helper,
                "packaging/desktop/bundle.py": self.bundle,
            }[file]
        return self.fail(args)

    def test_latest_or_pinned(self):
        for value, result in [("", TIP), (EARLIER, EARLIER)]:
            out = controller.select(HERE, value, "12")
            self.assertEqual(out["revision"], result)
            self.assertEqual(out["branch_tip"], TIP)
            self.assertEqual(out["worker_revision"], WORKER)
            self.assertEqual(out["tag"], "desktop-main-" + result[:12])
            self.assertEqual(out["build"], BUILD)

    def test_reject_unreachable_or_invalid(self):
        for bad in [OTHER, "main", "HEAD", "deadbeef", "c" * 40 + "\nx=y", "--all"]:
            with self.subTest(value=bad), self.assertRaises(ValueError):
                controller.select(HERE, bad, "1")
        self.pin["revision"] = OTHER
        with self.assertRaises(subprocess.CalledProcessError):
            controller.select(HERE, TIP, "12")

    def test_reject_legacy_build_without_update_key_support(self):
        self.bundle = ""
        with self.assertRaisesRegex(ValueError, "preview update key"):
            controller.select(HERE, TIP, "1")

    def test_bad_metadata(self):
        with self.assertRaises(ValueError):
            controller.select(HERE, TIP, "0")
        self.helper = ""
        with self.assertRaises(ValueError):
            controller.select(HERE, TIP, "1")
        self.helper = "QUAC_DESKTOP_BUILD_NUMBER"
        self.pin["sha256"] = "0" * 63 + "\n"
        with self.assertRaises(ValueError):
            controller.select(HERE, TIP, "1")

    def test_dispatch_outputs_and_existing_tag(self):
        self.existing = "present"
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp) / "output"
            settings = {
                "GITHUB_OUTPUT": str(out),
                "GITHUB_STEP_SUMMARY": str(Path(temp) / "summary"),
                "GITHUB_RUN_NUMBER": "12",
                "QUAC_PREVIEW_PUBLIC_KEY": "6" * 64,
                "PUBLISH": "true",
                "REQUESTED_REVISION": EARLIER,
            }
            with patch.dict(os.environ, settings):
                with self.assertRaisesRegex(ValueError, "already has a tag"):
                    controller.resolve()
                self.assertFalse(out.exists())
                os.environ["PUBLISH"] = "false"
                controller.resolve()
                self.assertIn("revision=" + EARLIER, out.read_text().splitlines())
                self.assertIn("build=" + BUILD, out.read_text().splitlines())
                self.assertIn("preview_public_key=" + "6" * 64, out.read_text().splitlines())

    def test_even_build_only_requires_a_well_formed_key(self):
        for value in ("", "2" * 63, "g" * 64, "a" * 64 + "\nx=y"):
            with (
                self.subTest(value=value),
                patch.dict(os.environ, QUAC_PREVIEW_PUBLIC_KEY=value, PUBLISH="false"),
                self.assertRaisesRegex(ValueError, "preview public key"),
            ):
                controller.resolve()


class Payload(unittest.TestCase):
    """Only the tested, expected release assets may reach the publisher."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.source = self.folder / "received"
        self.output = self.folder / "preview"
        self.env = {
            "GITHUB_SHA": CONTROLLER,
            "SOURCE_SHA": EARLIER,
            "BRANCH_TIP": TIP,
            "WORKER_REVISION": WORKER,
            "WORKER_SHA256": "6" * 64,
            "GITHUB_RUN_ID": "123",
            "GITHUB_RUN_ATTEMPT": "2",
            "BUILD": BUILD,
        }
        self.audit = self.source / "quac-audit/desktop-dependencies.json"
        self.audit.parent.mkdir(parents=True)
        self.audit.write_text(
            json.dumps({"format": "chemrefine.wheel-audit/1", "revision": EARLIER})
        )
        for target, ext in [
            ("macos-x86_64", "dmg"),
            ("macos-arm64", "dmg"),
            ("windows-x86_64", "exe"),
            ("linux-x86_64", "deb"),
            ("linux-x86_64", "tar.gz"),
        ]:
            folder = self.source / ("quac-installer-" + target)
            folder.mkdir(exist_ok=True)
            self.file = folder / f"ChemRefine-{BUILD}-main-{target}.{ext}"
            self.file.write_bytes(target.encode())

    def test_integrity(self):
        controller.prepare(self.source, self.output, self.env)
        self.assertEqual(len(list(self.output.iterdir())), 8)
        data = json.loads((self.output / f"sterling-source-{EARLIER}.json").read_bytes())
        self.assertEqual(data["source"], "sterling-group/ChemRefine")
        self.assertEqual(data["branch"], "feat/quac-desktop")
        self.assertEqual(data["revision"], EARLIER)
        self.assertEqual(data["controller_revision"], CONTROLLER)
        self.assertEqual(len(data["files"]), 6)
        checks = (self.output / "SHA256SUMS").read_text().splitlines()
        self.assertEqual(len(checks), 7)
        for line in checks:
            digest, name = line.split("  ")
            self.assertEqual(digest, hashlib.sha256((self.output / name).read_bytes()).hexdigest())

    def test_bad_payload(self):
        self.file.unlink()
        with self.assertRaises(ValueError):
            controller.prepare(self.source, self.output, self.env)
        self.file.touch()
        with self.assertRaises(ValueError):
            controller.prepare(self.source, self.output, self.env)
        self.file.unlink()
        self.file.symlink_to(self.audit)
        with self.assertRaises(ValueError):
            controller.prepare(self.source, self.output, self.env)
        self.file.unlink()
        self.file.write_bytes(b"archive")
        self.audit.write_text(self.audit.read_text().replace(EARLIER, TIP))
        with self.assertRaisesRegex(ValueError, "another build"):
            controller.prepare(self.source, self.output, self.env)
        self.assertFalse(self.output.exists())

    def test_stray_file_or_wrong_version(self):
        self.env["BUILD"] = VERSION + "-r1001"
        with self.assertRaises(ValueError):
            controller.prepare(self.source, self.output, self.env)
        self.env["BUILD"] = BUILD
        (self.file.parent / "stray.txt").touch()
        with self.assertRaises(ValueError):
            controller.prepare(self.source, self.output, self.env)
        self.assertFalse(self.output.exists())


class Policy(unittest.TestCase):
    """Reject trigger, permission or artifact-routing regressions."""

    def test_manual_only(self):
        self.assertEqual(
            re.findall(r"^  (\w+):", FLOW.split("permissions:")[0], re.M), ["workflow_dispatch"]
        )
        self.assertIn("type: boolean\n        default: false", FLOW)
        self.assertIn("if: inputs.publish && github.repository == 'quac88/ChemRefine'", FLOW)
        self.assertEqual(FLOW.count("github.ref == 'refs/heads/main'"), 2)
        self.assertEqual(FLOW.count("environment:"), 1)
        self.assertIn("environment: quac-desktop-updates", FLOW)
        self.assertNotIn("pypi-publish", FLOW)

    def test_pinned_actions_and_isolation(self):
        for ref in re.findall(r"- uses: (\S+)", FLOW):
            self.assertRegex(ref, r"^actions/[a-z-]+@[0-9a-f]{40}$")
        source, publisher = FLOW.split("\n  publish:\n")
        self.assertIn("permissions:\n  contents: read", source)
        self.assertNotIn(": write", source)
        self.assertNotIn("GH_TOKEN:", source)
        self.assertNotIn("secrets.", source)
        self.assertNotIn("environment:", source)
        self.assertEqual(
            source.count("actions/checkout@"), source.count("persist-credentials: false")
        )
        self.assertEqual(source.count("repository: sterling-group/ChemRefine"), 3)
        self.assertEqual(source.count("ref: ${{ needs.source.outputs.revision }}"), 3)
        self.assertIn("contents: write", publisher)
        self.assertEqual(publisher.count("actions/checkout@"), 1)
        self.assertEqual(publisher.count("persist-credentials: false"), 1)
        self.assertIn("repository: quac88/ChemRefine\n          ref: ${{ github.sha }}", publisher)
        self.assertNotIn("repository: sterling-group/ChemRefine", publisher)
        self.assertIn("artifact-ids: ${{ needs.verify.outputs.artifact_id }}", publisher)
        self.assertIn('--target "$GITHUB_SHA" --prerelease --latest=false', publisher)
        self.assertEqual(publisher.count("gh release create"), 1)

    def test_signing_secret_scope_and_order(self):
        package = FLOW.split("\n  package:\n")[1].split("\n  verify:\n")[0]
        publisher = FLOW.split("\n  publish:\n")[1]
        public = "QUAC_PREVIEW_PUBLIC_KEY: ${{ needs.source.outputs.preview_public_key }}"
        self.assertIn("QUAC_PREVIEW_PUBLIC_KEY: ${{ vars.QUAC_PREVIEW_PUBLIC_KEY }}", FLOW)
        self.assertIn(public, package)
        self.assertIn('identity["update_public_key"] != args["QUAC_PREVIEW_PUBLIC_KEY"]', package)
        self.assertIn("environment: quac-desktop-updates", publisher)
        self.assertEqual(FLOW.count("secrets."), 1)
        key = "QUAC_PREVIEW_SIGNING_SEED: ${{ secrets.QUAC_PREVIEW_SIGNING_SEED }}"
        step = next(block for block in publisher.split("\n      - ") if key in block)
        self.assertIn(public, step)
        self.assertEqual(
            step.split("run: ")[1].strip(), "python -I controller/.github/quac/desktop.py sign"
        )
        self.assertIn("--no-deps --require-hashes", publisher)
        self.assertEqual(publisher.count("sha256sum --strict --check SHA256SUMS"), 2)
        self.assertLess(publisher.index("sha256sum --strict"), publisher.index(key))
        self.assertLess(publisher.index(key), publisher.rindex("sha256sum --strict"))
        self.assertLess(publisher.rindex("sha256sum --strict"), publisher.index("actions/attest@"))
        self.assertLess(publisher.index("actions/attest@"), publisher.index("gh release create"))


if __name__ == "__main__":
    unittest.main()
