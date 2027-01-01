# QUAC Desktop previews

Use **quac88/ChemRefine → Actions → QUAC Desktop** for installers of the Sterling
`feat/quac-desktop` branch. This workflow runs on request only. It writes
nothing to Sterling. All builds embed the fork's public update key. Only
publication uses the protected update signing key and the fork's built-in
write token. No personal token or compute cluster access is needed.

## Configure update verification

The fork owner sets these once under **Settings → Secrets and variables →
Actions** and **Settings → Environments** on `quac88/ChemRefine`.

1. Create the **quac-desktop-updates** environment. Restrict deployment
   to the **main** branch of the fork, excluding tags. Protect changes to
   the publisher and its dependency lock as carefully as the signing key.
2. Store the Ed25519 signing seed as the **environment secret**
   `QUAC_PREVIEW_SIGNING_SEED` in that environment. Keep the seed out of
   repository variables, workflow inputs, source, logs and chat.
3. Put the corresponding Ed25519 verification key in the **repository
   variable** `QUAC_PREVIEW_PUBLIC_KEY`. Both values use 64 lowercase
   hexadecimal characters. Only the verification key may be shared.

Every build pins the verification key once and checks that the packaged
manifest contains it. A missing key stops the build. A mismatched signing
seed stops publication. Keep the pair stable across updates. Replacing
the key may require users to install a fresh trusted build manually.

## Build or release

1. Open the fork's **Actions** tab and select **QUAC Desktop**.
2. Click **Run workflow**. Leave the workflow branch set to **main** in the
   **fork**. This selects the build instructions.
3. Leave **Full SHA** blank to build Sterling's latest `feat/quac-desktop` commit,
   or enter a reviewed full 40-character lowercase commit ID on that branch's
   first-parent history. Only revisions supporting the numbered QUAC build
   format, embedded preview verification key and pinned main-edition
   worker qualify.
4. Keep **Publish tested installers** unchecked for a build only. Check it to
   create a **prerelease** on **quac88/ChemRefine** after the checks pass.
   Click **Run workflow** to confirm. Review the pinned revision in the summary.
5. For a build-only run, find the combined `QUAC-desktop-main-…` bundle in the
   run's **Artifacts** for 14 days. These bundles do not contain a signed
   update manifest. Actions artifacts in a public repository can
   be downloaded by signed-in readers. For distribution use the uploaded
   installer assets on the fork's **Releases** page.

From a GitHub CLI session with write access to the fork, a build-only run is

```bash
gh workflow run quac-desktop.yml --repo quac88/ChemRefine --ref main -f publish=false
gh run list --repo quac88/ChemRefine --workflow quac-desktop.yml --limit 5
```

For a release of one reviewed commit, set `REVISION` to the full Sterling
commit ID and run

```bash
gh workflow run quac-desktop.yml --repo quac88/ChemRefine --ref main \
  -f revision="${REVISION:?Set REVISION to the reviewed Sterling commit}" -f publish=true
```

Each dispatch builds the selected source afresh. To publish the same source
after a build-only run, specify the SHA recorded in its summary. The release
will have a new build number. A rerun of a run with a blank revision could
resolve a newer tip. For reproducibility always dispatch a pinned SHA.

## Results and checks

- **Mac** has separate Apple silicon and Intel disk images. **Windows** has
  one x64 EXE installer. **Linux** has x64 DEB and portable tar.gz packages.
- A fresh runner reproduces the portable worker and verifies its checksum.
  Each runner checks out the same Sterling SHA. The build uses the
  application and desktop scripts from that checkout, runs the dependency
  audit, tests the installed packages and runs CPU reference checks on
  Linux and both Macs. No research job is scheduled.
- The protected publisher verifies the read-only job's inventory again.
  The signing step adds `desktop-update.json` with a signed proof covering
  exactly five installers, their sizes and SHA-256 digests, the application
  revision, build, edition and channel. It rebuilds `SHA256SUMS` to include
  that proof. The workflow verifies and attests the complete nine-file set.
- The update signature authenticates the installer files to ChemRefine.
  macOS uses ad-hoc signing without Apple notarization.
  Windows lacks an Authenticode signature. The OS can block installation.
  Compute engines are installed separately.
- Only the fork controller produces a release, using the exact verified
  artifact from this run. The release job runs only trusted scripts from
  the pinned fork controller and a hash-locked signing library. It never
  executes code from Sterling or an installer. The built-in token prevents the tag and release from
  triggering follow-on publish workflows. No PyPI package is published.
- Download `SHA256SUMS` and the files to verify into one directory.
  Compare the output from `shasum -a 256 <filename>` with the corresponding
  line. The GitHub artifact attestations identify the fork's workflow.
  Review `desktop-dependencies.json` for the lockfile audit and any
  disclosed preview advisory.

## Two revisions

The `desktop-main-<12 hexadecimal characters>` tag names the preview using the
first 12 digits of the **Sterling application SHA**. The GitHub tag target and
automatically generated source archives identify the **fork controller**.
Use the Sterling link in the notes to retrieve the application source.
`sterling-source-<40 hexadecimal characters>.json` records both full revisions,
the run, the worker pin and artifact digests. New QUAC builds read this source
marker for preview updates. Use a manual download for the first upgrade from
a legacy installer. The refresh number is 1000 plus this workflow's run number.

Each source revision has one immutable naming slot. Repeating a build-only
run is safe. Publishing again for an existing tag is blocked. After a
failure inspect the failed step and any existing tag or draft before retrying.
Use a fresh reviewed source commit for any replacement release. Do not move
tags or change release assets in place.

For changes to this fork workflow, run the offline tests before deployment

```bash
python3 -I .github/quac/test_desktop.py
actionlint .github/workflows/quac-desktop.yml
```

Run `python3 -I .github/quac/test_signing.py` in Python 3.12 with PyNaCl
installed to exercise the complete proof, checksum and tamper tests. They
generate disposable keys in memory. No signing secret is needed for tests.
