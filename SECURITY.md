# Security and support

## Which build do you have?

The desktop installers distributed by **quac88/ChemRefine** come from the fork.
Open **Host details** to find the build, then **Tools → Updates → Installed
revision** to identify the source. Include the edition (main or python) and
platform. The fork currently distributes development previews. Use the latest
reviewed refresh of the 2.0.x development line for fixes and keep project backups.

## Report a problem privately

For a possible security issue in this fork, contact the person or organization
that supplied the app through an established private channel. Where the fork
offers it, **Security → Report a vulnerability** also opens a private report.
If no private contact is available, ask the distributor for one without posting
the details. Keep credentials, logs, project contents, sensitive results and
reproduction details out of public discussion.

If an issue also affects an unmodified upstream installation, follow
[upstream's private reporting process](https://github.com/sterling-group/ChemRefine/security/advisories/new).
The upstream maintainers handle their own releases.

For ordinary support, record what you clicked, what happened and what you
expected. Use **Tools → Diagnostics → Preview report** to review a local
summary before choosing **Save private JSON**. Share it only with a trusted
recipient. The app has no automatic support upload. Rotate a disclosed
credential with its provider.

## Trust boundaries

A workflow may run scripts, scheduler headers, templates and external
programs with the user's permissions. Review them before execution even
when they came from a shared project. A hash identifies content. It
cannot establish that a calculation is safe, correct or free of secrets.
The native Builder rechecks the reviewed configuration, input files,
declared templates and target before starting a run. External programs,
additional files read by scripts and changes after that check are outside
this review. Only run trusted workflows in a suitable isolated environment.

Opening a workflow or reading a result must not run its templates. Access
across a project or desktop session boundary, leaking a credential and
unapproved job submission are examples of problems to report privately.
See [the upstream trust model](https://sterling-group.github.io/ChemRefine/internals/security/)
and the fork’s publisher runbook in `packaging/desktop/SIGNED-RELEASES.md`.

## Release checks

**Preview** builds lack Apple notarization and Windows publisher signatures.
Follow your organization's approval process. Keep normal operating system
protections enabled. Verify the expected repository, revision and artifact
digest before installing. GitHub build provenance records the workflow that
produced the files. OS publisher verification and signed update channels
remain separate checks.

The preview inventory discloses [GHSA-rr9w-vmjp-9cg9](https://github.com/advisories/GHSA-rr9w-vmjp-9cg9)
in the pinned Pillow 13.0.0. The affected image math operation can terminate
a process. ChemRefine's structure viewers do not use that operation. The
desktop audit blocks signed publication while a finding remains. Check
the inventory again before distributing a build.
