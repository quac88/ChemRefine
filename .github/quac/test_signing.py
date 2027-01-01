"""Exercise the preview signer with in-memory test keys and tiny offline installers."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

from nacl.exceptions import BadSignatureError
from nacl.signing import SigningKey

SPEC = importlib.util.spec_from_file_location("controller", Path(__file__).with_name("desktop.py"))
if SPEC is None or SPEC.loader is None:
    raise RuntimeError("Missing release controller")
controller = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(controller)
SOURCE = "4" * 40
BUILD = "2.0.0.dev4-r1004"


class PreviewSignature(unittest.TestCase):
    """Check the exact fork-to-desktop update contract before accessing a release key."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        source = base / "received"
        self.folder = base / "preview"
        self.key = SigningKey.generate()
        self.files = {}
        for target, ext in (
            ("macos-arm64", "dmg"),
            ("macos-x86_64", "dmg"),
            ("windows-x86_64", "exe"),
            ("linux-x86_64", "deb"),
            ("linux-x86_64", "tar.gz"),
        ):
            name = f"ChemRefine-{BUILD}-main-{target}.{ext}"
            path = source / f"quac-installer-{target}" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            raw = name.encode()
            path.write_bytes(raw)
            self.files[name] = {"size": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
        (source / "quac-audit").mkdir()
        (source / "quac-audit/desktop-dependencies.json").write_text(
            json.dumps({"format": "chemrefine.wheel-audit/1", "revision": SOURCE})
        )
        controller.prepare(
            source,
            self.folder,
            {
                "SOURCE_SHA": SOURCE,
                "BUILD": BUILD,
                "GITHUB_SHA": "3" * 40,
                "BRANCH_TIP": SOURCE,
                "GITHUB_RUN_ID": "12",
                "GITHUB_RUN_ATTEMPT": "1",
                "WORKER_REVISION": "1" * 40,
                "WORKER_SHA256": "1" * 64,
            },
        )
        self.manifest = self.folder / "desktop-update.json"
        self.inventory = self.folder / "SHA256SUMS"
        self.inputs = {
            "source_sha": SOURCE,
            "build": BUILD,
            "checksums": hashlib.sha256(self.inventory.read_bytes()).hexdigest(),
            "public_key": self.key.verify_key.encode().hex(),
            "seed": self.key.encode().hex(),
        }

    def test_verify_exact_five_installers_and_final_checksums(self):
        controller.sign_preview(self.folder, **self.inputs)
        envelope = json.loads(self.manifest.read_bytes())
        self.assertEqual(set(envelope), {"proof", "signature"})
        proof = envelope["proof"].encode("ascii")
        signature = bytes.fromhex(envelope["signature"])
        self.assertEqual(self.key.verify_key.verify(proof, signature), proof)
        reference = {
            "schema": "chemrefine.desktop/1",
            "channel": "preview",
            "edition": "main",
            "build": BUILD,
            "revision": SOURCE,
            "files": self.files,
        }
        self.assertEqual(
            proof, json.dumps(reference, sort_keys=True, separators=(",", ":")).encode()
        )
        with self.assertRaises(BadSignatureError):
            self.key.verify_key.verify(proof.replace(SOURCE.encode(), b"a" * 40), signature)
        with self.assertRaises(BadSignatureError):
            SigningKey.generate().verify_key.verify(proof, signature)
        self.assertNotIn(self.inputs["seed"], self.manifest.read_text())
        lines = self.inventory.read_text().splitlines()
        self.assertEqual(len(lines), 8)
        self.assertEqual(
            set(lines),
            {
                f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}"
                for p in self.folder.iterdir()
                if p != self.inventory
            },
        )

    def test_reject_unverified_inputs(self):
        for field, value in (
            ("public_key", SigningKey.generate().verify_key.encode().hex()),
            ("seed", ""),
            ("seed", "z" * 64),
            ("checksums", "a" * 64),
            ("build", "2.0.0.dev4-r1005"),
            ("source_sha", "3" * 40),
        ):
            with self.subTest(field=field), self.assertRaises(ValueError):
                controller.sign_preview(self.folder, **(self.inputs | {field: value}))
            self.assertFalse(self.manifest.exists())

    def test_tamper_after_verification(self):
        for asset in self.folder.iterdir():
            original = asset.read_bytes()
            asset.write_bytes(original + b"!")
            with self.subTest(asset=asset.name), self.assertRaises(ValueError):
                controller.sign_preview(self.folder, **self.inputs)
            asset.write_bytes(original)
            self.assertFalse(self.manifest.exists())

    def test_symlinks_and_extra_assets(self):
        image = next(self.folder.glob("*.dmg"))
        external = self.folder.parent / "copy"
        image.rename(external)
        image.symlink_to(external)
        with self.assertRaises(ValueError):
            controller.sign_preview(self.folder, **self.inputs)
        image.unlink()
        external.rename(image)
        self.manifest.write_bytes(b"stale")
        with self.assertRaises(ValueError):
            controller.sign_preview(self.folder, **self.inputs)
        self.assertEqual(self.manifest.read_bytes(), b"stale")


if __name__ == "__main__":
    unittest.main()
