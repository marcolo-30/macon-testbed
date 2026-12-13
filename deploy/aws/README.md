# MACON continuum on AWS (Terraform)

> **Not run by the maintainers.** This module was written to be correct by
> construction and checked offline only (`terraform fmt -check`, `terraform init
> -backend=false && terraform validate`, the rendered boot scripts with `bash -n`).
> Nobody has run `terraform plan` or `apply` with it. Expect to debug the first
> run, and please report what you find in the repo's issues.

This module builds the same edge / fog / cloud continuum as the emulator, but on
real EC2 instances:

- a VPC with one public subnet in one availability zone;
- one EC2 instance per logical node (`edge-1` ... `fog-1` ... `cloud-1`), generated
  from the same hierarchy variables as `infra/` (`fog_count`, `edges_per_fog`,
  `cloud_count`), with an instance type per tier;
- a small k3s control plane, tainted `NoSchedule` like the emulator's server-0;
  the nodes join it with a random token and get their `continuum/*` labels at join
  (`--node-label`); the Kubernetes node name is the logical name;
- a management VM that clones this repository at `git_ref`, writes `.env` from your
  variables and runs `compose.yaml` (ejabberd, OTel Collector, Prometheus, Grafana,
  Loki, Alloy), plus an image registry for the cluster, `kubectl` and the `macon`
  CLI;
- per-link `tc netem` on every node with the design link profiles
  (`emulate_latency`, default `true`, so results are comparable with the emulator).

Then MACON uses the cluster through the `existing` backend (bring your own
cluster): see [docs/guide/04-cloud.md](../../docs/guide/04-cloud.md).

## Prerequisites

- An AWS account where you may create VPCs, EC2 instances, Elastic IPs and security
  groups.
- The AWS CLI with a profile (`aws configure --profile macon`, or SSO). Check it
  with `aws sts get-caller-identity --profile macon`.
- Terraform >= 1.5 (tested offline with v1.17.2). Provider versions are fixed in
  `.terraform.lock.hcl` (hashicorp/aws v6.75.0, hashicorp/random v3.9.1).
- An SSH key pair (`ssh-keygen -t ed25519`) and an SSH agent (`ssh-add`).
- Your public IP (`curl -s https://checkip.amazonaws.com`).

## Cost (read this first)

Everything is billed **per hour while it exists**, used or not. Approximate
on-demand prices in `us-east-1` (they vary by region and change over time; check the
AWS pricing pages for yours):

| Item (default topology: 2 fogs x 2 edges + 1 cloud) | Count | USD / hour (approx.) |
|---|---|---|
| edge `c7g.medium` (1 vCPU, 2 GiB) | 4 | 4 x 0.036 = 0.145 |
| fog `c7g.large` (2 vCPU, 4 GiB) | 2 | 2 x 0.073 = 0.145 |
| cloud `c7g.xlarge` (4 vCPU, 8 GiB) | 1 | 0.145 |
| control plane `t4g.small` | 1 | 0.017 |
| management `t3.large` | 1 | 0.083 |
| public IPv4 addresses | 9 | 9 x 0.005 = 0.045 |
| gp3 disks (8 x 20 GB + 50 GB) | 210 GB | about 0.023 |
| **Total** | | **about 0.60 USD / hour, about 15 USD / day** |

Not included: data transfer to the internet (small: Grafana, image pulls) and
burstable CPU credits if the `t3` / `t4g` VMs run hot for long. A full 40-run
comparison (about 9 hours) costs about 6 USD with the defaults. **Run `terraform
destroy` when you are done**: a forgotten stack costs about 450 USD a month.

## Why these instance types

| Tier | Default | Why |
|---|---|---|
| edge | `c7g.medium` | 1 vCPU, like the emulator's `rpi` profile (1 CPU). |
| fog | `c7g.large` | 2 vCPU, like `gateway` (2 CPUs). |
| cloud | `c7g.xlarge` | 4 vCPU, like `vm` (4 CPUs). |
| control plane | `t4g.small` | Only system pods; not measured, so burstable is fine. |
| management | `t3.large` | x86_64 because the pinned `ejabberd/ecs` digest is amd64 only; 8 GiB for Prometheus, Grafana, Loki and image builds. |

The node types keep the emulator's 1 / 2 / 4 CPU ratio, so the profile labels
(`rpi`, `gateway`, `vm`) and the agents' capacity table mean the same thing. They
are not burstable (`t4g` would have changed speed during a run as its CPU credits
run out). Memory is twice the emulator's ceilings; `terraform output
scenario_topology` gives the matching `tier_profiles`. All node tiers must use one
CPU architecture (the module checks it): the app and agent images are built once.

## Steps

All commands run in `deploy/aws/`.

### 1. Variables

Create `terraform.tfvars` (git-ignored; it holds secrets):

```hcl
region                 = "us-east-1"
aws_profile            = "macon"
project                = "macon"
admin_cidr             = "203.0.113.7/32"            # your public IP + /32
ssh_public_key         = "ssh-ed25519 AAAA... you@laptop"
grafana_admin_password = "paste-output-of-openssl-rand-hex-16"
xmpp_admin_password    = "paste-another-openssl-rand-hex-16"
git_ref                = "main"                      # better: a tag or commit SHA
# fog_count = 2, edges_per_fog = 2, cloud_count = 1  (defaults)
# emulate_latency = true                             (default)
```

Passwords: 12-128 characters from `A-Z a-z 0-9 _ . ~ + = @ % -`
(`openssl rand -hex 16` gives a good one).

### 2. Create

```bash
terraform init
terraform apply
```

Read the plan before you type `yes`: about 36 resources, 9 instances with the
default topology. The apply takes a few minutes; the instances keep installing
software for several more.

### 3. Wait for the setup

```bash
eval "$(terraform output -raw wait_ready_command)"
```

This waits for the management VM's boot script (Docker, the repo, the compose
stack). Its last line should be `macon-init: done ...`. Grafana is then at
`terraform output -raw grafana_url` (user `admin`).

### 4. Fetch the kubeconfig and check the nodes

The recommended place to run `macon` is the management VM: the agents' XMPP
accounts are created with `docker exec` on its ejabberd container, the
addresses in the `infra` block are private ones, and its Docker builds the images
next to the registry.

```bash
terraform output -raw kubeconfig_command_on_management   # copy this line
eval "$(terraform output -raw ssh_management)"           # ssh -A ubuntu@<management IP>
# on the management VM: paste the copied line, then
kubectl --kubeconfig ~/.kube/macon-aws.yaml get nodes -L continuum/name,continuum/tier,continuum/parent
```

You should see the control plane plus one node per logical name, all `Ready`, with
their tier and parent. (`kubeconfig_command` does the same from your computer,
through the public API address that only `admin_cidr` reaches.)

### 5. Scenario

```bash
terraform output -raw infra_block
terraform output -raw scenario_topology
```

On the management VM, copy a scenario (for example `scenarios/byoa-hello.yaml`),
replace its `topology:` with the `scenario_topology` output, and add the
`infra:` block. Then:

```bash
cd /opt/macon-testbed && . .venv/bin/activate
python3 -m macon validate scenarios/my-aws.yaml
python3 -m macon up       scenarios/my-aws.yaml --yes
python3 -m macon run      scenarios/my-aws.yaml
python3 -m macon report   scenarios/my-aws.yaml
python3 -m macon down     scenarios/my-aws.yaml
```

Results land in `/opt/macon-testbed/results/` on the management VM; copy them home
with `scp -r ubuntu@<management IP>:/opt/macon-testbed/results/<run> .`.

### 6. Destroy

```bash
terraform destroy
```

Then check the EC2 console of the region: no instances, volumes or Elastic IPs
tagged `project = <your project>` should remain.

## Security notes

- **ejabberd has no TLS** and Prometheus has no authentication. Only `admin_cidr`
  reaches SSH (22), Grafana (3000), Prometheus (9090) and the Kubernetes API (6443);
  XMPP (5222), OTLP (4317) and the registry (5000) are open to the cluster's
  security group only. Keep `admin_cidr` to your own address (`/32`); the module
  refuses `0.0.0.0/0`.
- Secrets (Grafana and ejabberd passwords, the k3s join token) are in the
  Terraform state and in the EC2 user data (readable by anyone with
  `ec2:DescribeInstanceAttribute` in the account). Keep the state private, do not
  commit `terraform.tfvars`, and rotate the passwords if the state or the account
  is shared. Destroying the stack removes the user data, not the state file.
- The image registry is plain HTTP and unauthenticated, reachable only from the
  cluster.
- Every instance has a public IP for outbound traffic (no NAT gateway, to keep the
  cost down); inbound traffic is limited by the security groups above. Nodes are
  reached over SSH only through the management VM (`ssh -J`).
- The boot scripts download k3s with `get.k3s.io` (the script is not pinned; the
  k3s version is) and kubectl from `dl.k8s.io` (checked against its SHA-256).

## Limitations

- Not run by the maintainers (see the top). In particular unverified: the k3s
  install flags on Ubuntu 24.04 arm64, `sch_netem` on the Ubuntu AWS kernel (the
  boot script installs `linux-modules-extra` if needed), the interface name
  detection for netem, cross-building arm64 images on the x86_64 management VM
  (qemu), and the image registry mirror.
- Images: the emulator imports images with `k3d image import`. On AWS they must be
  built for `linux/arm64` (default node types) and pushed to `terraform output -raw
  registry`, and the manifests must use those names. This depends on the `macon`
  CLI's support for the existing backend.
- netem shapes traffic by destination node IP on the node's main interface. The
  real network adds a little (same zone: well under 1 ms). Rules come back at every
  boot (systemd unit `macon-netem`); `sudo macon-netem clear` removes them.
- One availability zone, one subnet; no high availability. The k3s system-pod
  placement patch (CoreDNS, metrics-server, local-path-provisioner on the control
  plane) is applied once at boot, like the emulator's.
- Instances get the latest Ubuntu 24.04 image at apply time: two applies months
  apart may differ. For strict reproducibility, replace `data.aws_ami.ubuntu[...].id` in
  `main.tf` with a fixed AMI id.
