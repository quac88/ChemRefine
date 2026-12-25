# Work with projects in the GUI

Open `chemrefine gui` and choose **Projects**. A project groups versioned
workflows, results, datasets and artifacts. You can inspect them without
executing the workflow, launching a worker or submitting a hardware job.

## Choose where to work

- **Local projects** opens the private project store on the host serving the
  GUI. It uses the same local identity as the team CLI. This is the default
  every time you enter Projects.
- **Team service** contacts the configured service as the identity shown
  beside the project selector. The administrator sets `CHEMREFINE_TEAM_URL`
  and `CHEMREFINE_TEAM_TOKEN_FILE` in the GUI process's environment. The latter
  names a private file by absolute path. Keep its contents out of the browser
  and workflow files. If the service is unavailable, the request fails.
  Select **Local projects** to return to local storage.

Choose a project from the list, or click **New project** and give it a short
ID such as `water-study`. Choose **Review change**, check the destination
and account, tick the approval box and click **Create project**. Every write
has its own review. After changing an input, switching projects or restarting
the GUI, review the action again.

## Add a workflow and a result

1. Choose **Register workflow**, then select a bundled example. Review the
   file list, version and revision before choosing **Save workflow version**.
   The project receives a copy of those inputs. To start from the
   [workflow library](../tutorials/library.md), choose **Register in project**.
2. In [Results](catalog.md), archive the completed calculation on the GUI host.
   Select **Add to project** to start from that result in a local project.
   For a remote project, first open **Projects → Team service**.
3. Choose **Add local result**. Search the local archive by label, formula or
   run ID. Select the result and optionally choose a workflow revision from
   this project, or paste its complete revision. The link records your
   declaration of the relationship. It does not verify how the calculation
   was run.
4. Review the result label, source revision, size and destination, then
   choose **Add result**. This adds the full saved revision, including all
   retained observations and run history. For a remote project the transfer
   takes place on confirmation.

Registering a record is separate from publishing it. The creator, owners and
maintainers can inspect drafts. See [Project records](team-records.md) for
version rules. Use the CLI for custom workflow files, membership changes,
individual grants and [large artifacts](team-objects.md).

## Build a dataset in a particular order

Choose **New dataset**. Enter a descriptive title, a stable dataset key
and a version such as `1.0`. Use the search box and the **Results** filter
to find the desired project records.

For each row, select a result, a calculation step and an observation, then
click **Add observation**. The dataset keeps the precise result revision and
observation position. The GUI numbers observations from one. The stored
ordinal starts at zero. Check units, molecular state and scientific settings
before combining results.

Use the arrow buttons to reorder rows. Optionally assign a training,
validation or test split. Repeated uses of an observation share one split.
The GUI accepts up to 1,000 rows per dataset. Review the ordered membership
and approve **Save dataset**. To change a saved dataset, create another
version.

## Inspect a version and share it

Search by title, key or version. Select a record to see its full revision
and contents. Choose **Trace provenance** to follow its dependencies. Each
arrow points from a record to an input. Click either end to inspect that
version. Repeated inputs retain their separate positions.

Owners and maintainers can choose **Review publication** on the selected
version. Check every revision in the list. **Publishing gives project readers
access to all listed dependencies**, including their retained data. Approve
only if every record belongs in this audience, then choose **Publish to
readers**.

Use **Review withdrawal** on the directly published version to remove that
publication. Other publications and individual grants can still provide
access to the same records. Previously copied data remains with its recipients.
