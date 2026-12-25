# Provision SSH workers with OpenTofu

Use `chemrefine tofu` to manage an operator-owned set of machines that can serve
multiple workflows. The CLI creates an SSH inventory. Import it into Compute
separately to run work. For temporary workers with automatic cleanup, see
[Cloud workers](cloud.md).

!!! warning "Trust the module and review the bill"
    Planning can download provider binaries, execute code and query cloud accounts.
    Only use a root module and providers you trust. Never run a module from a
    downloaded workflow or an agent-generated path without reviewing it first.
    Applying a plan can create, replace or delete machines. **No idle teardown or
    spending cap applies.** Billing can continue until you destroy the deployment
    and verify cleanup with your provider.

## Try the lifecycle offline

Install [OpenTofu 1.13.x](https://opentofu.org/docs/intro/install/) on the launch
host and ensure `tofu` is on `PATH`. The example uses only the built-in
`terraform_data` resource. It creates no VM. The aliases are placeholders.

Run these commands from a ChemRefine source checkout, using a new site directory.

```bash
install -d -m 700 "$HOME/chemrefine-demo"
install -m 600 examples/opentofu/local/main.tf "$HOME/chemrefine-demo/"
chemrefine tofu plan demo "$HOME/chemrefine-demo" --workers 2
```

Review the returned resource addresses, actions and SSH aliases. For the full
[OpenTofu plan](https://opentofu.org/docs/cli/commands/show/), run
`tofu -chdir="/directory/containing/the/plan" show reviewed.tfplan` in a private
terminal. Use the directory from `plan_file`. Keep plans and state private because
they can contain sensitive values.

Replace `APPROVAL` with the exact `approval` from the plan. The adapter refreshes
the proposed changes, checks for drift, then passes the original
[saved plan](https://opentofu.org/docs/cli/commands/apply/) to OpenTofu. A new
plan supersedes the previous approval.

```bash
chemrefine tofu apply demo --approve APPROVAL
chemrefine tofu status demo
chemrefine tofu outputs demo
chemrefine tofu destroy demo
```

The last command **only plans** teardown. Review the deletions and supply the
new approval to finish the exercise.

```bash
chemrefine tofu destroy demo --approve DESTROY_APPROVAL
```

## Prepare a cloud deployment

The example modules under `examples/opentofu/` use existing private networks.
They need a prepared image with the correct engine software, licenses, SSH and
ChemRefine available to `python3 -I -m chemrefine.remote_worker`. Verify access
from the launch host through the private network or a trusted bastion.

| Module | Site prerequisites |
| --- | --- |
| `aws` | An [EC2 instance configuration](https://registry.terraform.io/providers/hashicorp/aws/5.100.0/docs/resources/instance), the intended AWS account ID, a trusted AMI, an existing key pair, a private subnet and a restricted security group. The example disables public IPv4 assignment and requires IMDSv2. |
| `gcp` | A [Compute Engine instance configuration](https://registry.terraform.io/providers/hashicorp/google/6.50.0/docs/resources/compute_instance), project, zone, private subnetwork, OS Login access and a restricted firewall target tag. The example requests only internal addresses. |

Check effective firewall rules, including IPv6 and inherited rules. Restrict TCP 22
to the launch host or bastion. Limit outbound access and use a provider identity
scoped to the intended project, network and VM lifecycle. Configure file-based
credentials outside the module and the project. The adapter passes selectors
such as `AWS_PROFILE`, `AWS_CONFIG_FILE`, `AWS_SHARED_CREDENTIALS_FILE` and
`GOOGLE_APPLICATION_CREDENTIALS`. It discards ambient OpenTofu arguments,
workspace settings, raw API key variables and debug flags.

For AWS, copy the example into a new private directory. Substitute `gcp` for
`aws` to use Google Cloud. Edit `site.auto.tfvars.json` with the site's
**non-secret** values, including an available private IP for each worker in
index order. Check the [provider lock file](https://opentofu.org/docs/language/files/dependency-lock/)
and replace all example values before planning.

```bash
site="$HOME/chemrefine-site"
install -d -m 700 "$site"
install -m 600 examples/opentofu/aws/main.tf examples/opentofu/aws/.terraform.lock.hcl "$site/"
install -m 600 examples/opentofu/aws/site.auto.tfvars.json.example "$site/site.auto.tfvars.json"
```

The next example uses deployment `campus` and alias prefix `lab`. Review the plan
before running the second command, which can incur charges.

```bash
chemrefine tofu plan campus "$site" --workers 2
chemrefine tofu apply campus --approve APPROVAL
chemrefine tofu outputs campus
```

For the example IPs, configure these aliases in your own `~/.ssh/config`.
Replace `researcher` with the account on your image. Configure an appropriate
identity or bastion separately. Verify host keys independently and enroll them in
`known_hosts` before using unattended SSH.

```sshconfig
Host lab-000
    HostName 10.24.8.41
Host lab-001
    HostName 10.24.8.42
Host lab-000 lab-001
    User researcher
    BatchMode yes
    StrictHostKeyChecking yes
```

The import below registers `fleet-000` and `fleet-001` with two CPU slots each.
Choose limits that match the provisioned hosts. Importing does not change SSH
settings, submit calculations or verify machine availability.

```bash
chemrefine pool import-tofu campus --prefix fleet --cpus 2
chemrefine compute list
```

## Scale, recover and clean up

To resize, use the original directory and deployment name with a new
`--workers` value. A smaller value can delete workers. Finish jobs and retrieve
results before downsizing. Choose 1–256 workers for a normal apply.
`--workers 0` produces a destruction plan requiring `tofu destroy` approval.

```bash
chemrefine tofu destroy campus
chemrefine tofu destroy campus --approve DESTROY_APPROVAL
```

Destroy uses the pinned private module copy even if the original source was
removed. Verify deletion at the provider. Update stale SSH profiles and pool
membership separately, and recheck host keys after replacements.

State lives in `$XDG_STATE_HOME/chemrefine/opentofu/NAME/` when the state root
is absolute, otherwise under `~/.local/state/chemrefine/opentofu/NAME/`. Keep
this private directory intact on one host. A deployment pins its module inputs,
provider plugins, CLI executable and environment selectors. Restore changed
inputs or tools to their original versions before proceeding.

If apply fails or loses its response, **do not launch a replacement**. Use
`chemrefine tofu status campus` and check the original provider account. Compare
actual resources with the private state, recover any missing state and resolve
untracked resources before proceeding. Once verified, use the `confirm_state`
value from status with `chemrefine tofu reconcile campus --confirm-state CODE`.
This acknowledges that exact local state. It performs no provisioning or automatic
repair. Review a fresh plan before applying or destroying anything.

## Site module contract

Use a trusted flat root module with `.tf` or `.tf.json` files, optional
`.terraform.lock.hcl`, and optional `*.auto.tfvars.json` or `terraform.tfvars.json`.
The adapter copies at most 64 files totaling 4 MiB. The source must be
user-owned, free of links and protected against other writers. Do not supply a
backend, workspace, override files, child modules, provisioners or dependencies
on local paths. The adapter configures the [local backend](https://opentofu.org/docs/language/settings/backends/local/)
itself. Other project files are left alone.

Declare numeric `worker_count`, one managed resource using `count`, and exactly
one non-sensitive output `ssh_aliases`. Its ordered values must be known during
planning and distinct ignoring case. Use 1–128 characters, starting with a
letter and continuing with letters, digits, dots, underscores or hyphens. Keep
each alias tied to its worker index. Review replacements and their data-loss
risk. Create-before-destroy replacements are refused.
