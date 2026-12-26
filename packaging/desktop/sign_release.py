"""Sign the five tested standalone assets on a protected release runner."""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path

from nacl.signing import SigningKey

TARGETS = (
    "macos-arm64.dmg",
    "macos-x86_64.dmg",
    "windows-x86_64.exe",
    "linux-x86_64.deb",
    "linux-x86_64.tar.gz",
)


def sign(
    folder: Path, *, channel: str, edition: str, build: str, revision: str, seed: str, public: str
) -> None:
    """Require the matching trust root, exact platform matrix and unique revision."""
    if (
        edition not in {"main", "python"}
        or channel not in {"stable", "beta", "nightly"}
        or not re.fullmatch("[0-9a-f]{40}", revision)
        or not re.fullmatch(
            r"[0-9]+\.[0-9]+\.[0-9]+(?:(?:\.dev|a|b|rc|\.post)[0-9]+)?(?:-r[0-9]+)?", build
        )
        or (channel == "stable" and not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:-r[0-9]+)?", build))
    ):
        raise ValueError("Invalid release identity.")
    if not re.fullmatch("[0-9a-f]{64}", seed):
        raise ValueError("Configure the signing seed in the protected release environment.")
    signer = SigningKey(bytes.fromhex(seed))
    if signer.verify_key.encode().hex() != public:
        raise ValueError("The signing key does not match the public key used by the app.")
    names = [f"ChemRefine-{build}-{edition}-{target}" for target in TARGETS]
    if sorted(x.name for x in folder.iterdir()) != sorted(names):
        raise ValueError("Release folder must contain exactly the five tested installers.")
    entries = {}
    checksums = []
    for name in names:
        path = folder / name
        if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= 1536 * 1024**2:
            raise ValueError("Invalid standalone installer.")
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        entries[name] = {"sha256": digest, "size": path.stat().st_size}
        checksums.append(f"{digest}  {name}\n")
    metadata = {
        "schema": "chemrefine.desktop/1",
        "edition": edition,
        "build": build,
        "revision": revision,
        "channel": channel,
        "files": entries,
    }
    proof = json.dumps(metadata, sort_keys=True, separators=(",", ":")).encode()
    signature = signer.sign(proof).signature
    signer.verify_key.verify(proof, signature)
    (folder / "SHA256SUMS").write_text("".join(checksums), encoding="ascii")
    (folder / "desktop-update.json").write_text(
        json.dumps({"proof": proof.decode(), "signature": signature.hex()}, sort_keys=True) + "\n",
        encoding="ascii",
    )


if __name__ == "__main__":
    sign(
        Path("installers"),
        channel=os.environ["CHEMREFINE_CHANNEL"],
        edition=os.environ["EDITION"],
        build=os.environ["DESKTOP_BUILD"],
        revision=os.environ["GITHUB_SHA"],
        seed=os.environ.pop("CHEMREFINE_UPDATE_SIGNING_SEED", ""),
        public=os.environ["CHEMREFINE_UPDATE_PUBLIC_KEY"],
    )
