# Desktop publisher runbook

The default standalone workflow builds an unsigned preview. The optional
signed path is a manual dispatch on a reviewed commit of `main` or
`codex/integrated-python` in the fork. It produces a new revision tag.
It never submits a research job or publishes to a Python index.

## Configure once

Use protected GitHub environments with branch restrictions and reviewer
approval. Keep signing credentials in the corresponding environment.
Never put a signing seed, password, certificate bundle or API key in source,
workflow inputs, logs, issue text or chat.

| Scope | Material |
| --- | --- |
| Repository variable | `CHEMREFINE_UPDATE_PUBLIC_KEY`, the 64 lowercase hex digits of the Ed25519 verification key |
| desktop-sign-macos-arm64 and desktop-sign-macos-x86_64 | Secrets `CHEMREFINE_APPLE_CERTIFICATE` (base64 Developer ID Application P12), `CHEMREFINE_APPLE_PASSWORD`, `CHEMREFINE_APPLE_API_KEY` (base64 P8), `CHEMREFINE_APPLE_API_ID` and `CHEMREFINE_APPLE_ISSUER` |
| desktop-sign-windows-x86_64 | Secrets `CHEMREFINE_WINDOWS_CERTIFICATE` (base64 PFX) and `CHEMREFINE_WINDOWS_PASSWORD`. Environment variable `CHEMREFINE_SIGNER_THUMBPRINT` pins the publisher. |
| desktop-sign-linux-x86_64 | Protected approval for Linux package generation. The signed manifest authenticates both Linux artifacts. |
| desktop-publish | Secret `CHEMREFINE_UPDATE_SIGNING_SEED`, a 32-byte Ed25519 signing seed in lowercase hexadecimal, provisioned by the release owner. |
| desktop-preview | No production material. |

Use dedicated ephemeral builders. The signing steps import temporary
identities, clear certificate material from the build environment and
dispose of the temporary keys on exit. The Mac job signs nested code and
the app, signs the disk image, waits for notarization, staples and checks
the ticket, mounts the image and tests a copied installation. The Windows
job signs the launchers, installer and uninstaller, verifies the publisher
with Authenticode, and installs and removes the app for a clean account.

For background see [Apple notarization](https://developer.apple.com/documentation/security/notarizing-macos-software-before-distribution),
[GitHub's certificate guide](https://docs.github.com/en/actions/how-tos/deploy/deploy-to-third-party-platforms/sign-xcode-applications)
and [PyNaCl signatures](https://pynacl.readthedocs.io/en/latest/signing/).

## Qualify a candidate

1. Review the commit, dependency locks, worker pin and version. Give each
   distributed desktop build a distinct, increasing version or refresh number.
   Stable requires a final package version. Run the repository's
   [release checks](../../CONTRIBUTING.md#releases) on a trusted workstation
   with the real licensed and optional engines. Preserve the evidence before
   approving a production release.
2. Check that CI and Desktop portability passed on this exact commit.
   Run **Standalone desktop** with the desired channel. Leave publication
   off to exercise a signed package build without creating a release. The
   workflow checks all native packages and runs fixed core, CPU and exact
   quantum simulations on the packaged Linux interpreter. Download the
   `scientific-validation` artifact for full-precision measurements.
3. Confirm a fresh install, an in-place upgrade and a rollback on each
   supported system. Exercise recovery in a disposable environment. Check
   program identity, active work and personal-data integrity.
4. To publish, dispatch with the channel and publication enabled. Approve
   the protected environments for the reviewed revision. The publishing
   job checks both required workflows, validates the five filenames and
   signs the exact SHA-256 and size of every installer. It refuses a seed
   that does not match the application trust root. The published release
   includes `SHA256SUMS` and `desktop-update.json`.
5. Read the public downloads back. Verify the signature and checksums.
   A production client must reject a changed digest or a different key.
   Verify the current installer is saved before upgrading. Preserve prior
   releases to keep rollback available.

Stable, beta and nightly use independent channel tags. A preview is never
automatically promoted to a signed build. Install the first trusted build
through the normal platform installer. A new trust root requires an
independently verified installer. Never change the key from downloaded
update metadata.

## Release failure

Stop publication if a native signature, ticket, numerical case or release
identity fails. Investigate the failing job and prepare a distinct corrected
build. Do not retag an existing release. For a suspected key compromise,
pause publishing, revoke the affected credentials through their issuing
service, notify users through the established support channel, and distribute
a clean installer through a separately authenticated channel.

## Dependency inventory and build provenance

The standalone workflow audits the exact archive versions from the desktop
locks, the isolated builder and offline worker catalogs. A skip, conflicting
response, unavailable lookup or unresolved vulnerability blocks a signed
publication. Use `python -I packaging/desktop/audit.py` with pip-audit 2.10.1
on a connected machine to repeat this check. A preview permits only the
specific unfixed [Pillow 13.0.0 finding](https://github.com/advisories/GHSA-rr9w-vmjp-9cg9)
and prints the warning. A published fix ends that exception. Review
`desktop-dependencies.json` for the scope, source revision, runtime archives,
worker digests, named distributions and findings. Separately review system
libraries, interpreters, optional downloaded engines and external services.

GitHub Actions creates [artifact attestations](https://docs.github.com/en/actions/how-tos/secure-your-work/use-artifact-attestations/use-artifact-attestations)
for all five native installers and the inventory before publication. In a
trusted environment, use the [GitHub CLI](https://cli.github.com/manual/gh_attestation_verify)
to check each downloaded file.

```bash
gh attestation verify FILE --repo quac88/ChemRefine
```

Compare the verified source revision and workflow with the reviewed commit
and `.github/workflows/standalone.yml`. Check the digest in `SHA256SUMS`.
Production additionally requires OS signing, notarization where applicable,
and the protected update signature. Keep private signing identities out of
preview environments.
