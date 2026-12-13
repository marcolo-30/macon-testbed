# 4. Run MACON on real machines: your own cluster or AWS

Until now every node was a container on your PC ([02-first-run.md](02-first-run.md)).
This page shows how to run the same experiments on **real machines**:

- **Part A. Bring your own cluster.** Any Kubernetes cluster you already have, for
  example k3s on a few Raspberry Pis, or a cluster at your university.
- **Part B. AWS.** A Terraform module in `deploy/aws/` that creates the whole
  continuum on Amazon EC2 for you.

> **Read this first.** The maintainers have **not run the AWS path** (they had no
> cloud credits). The module was checked offline only. The bring-your-own-cluster
> backend has unit tests with a fake cluster, but no maintainer has run it on real
> machines either. Expect to debug the first run, and please tell us what you find
> (see "Where to get help" in the [guide README](README.md)).

Contents:

1. [What changes on real machines](#1-what-changes-on-real-machines)
2. [Part A. Bring your own cluster](#part-a-bring-your-own-cluster)
3. [Part B. A continuum on AWS](#part-b-a-continuum-on-aws)
4. [Differences to keep in mind](#4-differences-to-keep-in-mind)

---

## 1. What changes on real machines

The idea stays the same: nodes called `edge-1`, `fog-1`, `cloud-1`, ..., an
application with a QoS, and MACON agents that move its parts. What changes:

| | Emulator (your PC) | Real machines |
|---|---|---|
| Nodes | k3d containers, created by `make cluster-up` | machines you already have (or AWS instances) |
| CPU and memory per node | limits set by the testbed (1 / 2 / 4 CPUs) | the real hardware, no limits |
| Network latency | `tc netem` with the design values | the real network; netem only if you ask for it |
| Node names and tiers | set by the testbed | **labels** you put on the nodes |
| Management plane (Grafana, Prometheus, ejabberd) | Docker Compose on your PC | Docker Compose on a machine the nodes can reach |

The connection between MACON and your cluster is one block in the scenario file,
`infra:`. The backend that reads it is called **existing** (the cluster already
exists, MACON does not create it and never deletes it).

---

## Part A. Bring your own cluster

### A.1 What you need

- A Kubernetes cluster with **2 to 16 worker nodes**. The worker nodes become the
  continuum nodes. A control-plane node is extra.
- A **kubeconfig** file that lets you run `kubectl get nodes` against it. You can
  change node labels with it.
- A **management machine**: any Linux machine with Docker that the worker nodes
  can reach over the network (a laptop on the same network, a small server, a
  VM). It runs Grafana, Prometheus, ejabberd and the OTel Collector, exactly as on
  your PC. Run the `macon` commands on this machine too: it creates the agents'
  XMPP accounts with `docker exec` on its ejabberd container.

Check the cluster from the management machine:

```bash
kubectl --kubeconfig ~/.kube/my-cluster.yaml get nodes -o wide
```

**What you should see:** one line per node, all `Ready`, with an `INTERNAL-IP`.
Write down those IPs.

> **If it fails**
> - `connection refused` or a timeout: the kubeconfig points to an address the
>   management machine cannot reach. Open the file and check the `server:` line.
> - `Unauthorized`: the credentials in the file are wrong or expired. Get a new
>   kubeconfig from whoever runs the cluster.

### A.2 (Optional) Build a small cluster with k3s on Raspberry Pis

Skip this if you already have a cluster. **k3s** is a small Kubernetes that runs
well on a Raspberry Pi. Use one machine as the control plane and the others as
nodes. This example has 4 Pis as edges, 2 small PCs as fogs and 1 bigger PC as
the cloud.

On every Raspberry Pi first enable the memory cgroup (k3s needs it). Add this text
to the end of the single line in `/boot/firmware/cmdline.txt`, then reboot:

```
cgroup_memory=1 cgroup_enable=memory
```

On the **control plane** machine:

```bash
curl -sfL https://get.k3s.io | INSTALL_K3S_VERSION=v1.35.5+k3s1 sh -s - server \
  --disable traefik \
  --write-kubeconfig-mode 600 \
  --node-taint node-role.kubernetes.io/control-plane=true:NoSchedule
sudo cat /var/lib/rancher/k3s/server/node-token     # the join token: keep it secret
```

The taint keeps experiment pods off the control plane, like in the emulator.

On **each node**, with its own name and labels (here `edge-1`, an edge under
`fog-1`). Replace `<server-ip>` and `<token>`:

```bash
curl -sfL https://get.k3s.io | INSTALL_K3S_VERSION=v1.35.5+k3s1 \
  K3S_URL=https://<server-ip>:6443 K3S_TOKEN=<token> sh -s - agent \
  --node-name edge-1 \
  --node-label continuum/name=edge-1 \
  --node-label continuum/tier=edge \
  --node-label continuum/profile=rpi4 \
  --node-label continuum/parent=fog-1 \
  --node-label continuum/type=real
```

Fogs and clouds get no `continuum/parent` label. Then copy the kubeconfig to the
management machine:

```bash
# on the control plane
sudo cat /etc/rancher/k3s/k3s.yaml
```

Save it as `~/.kube/my-cluster.yaml` on the management machine, change
`https://127.0.0.1:6443` to `https://<server-ip>:6443`, and run `chmod 600
~/.kube/my-cluster.yaml`. This file is a password: never share or commit it.

### A.3 Label the nodes

MACON finds its nodes by **labels**, never by machine names. Every worker that is
part of the continuum needs these labels:

| Label | Example | Meaning |
|---|---|---|
| `continuum/name` | `edge-1` | The logical name, as in the scenario. |
| `continuum/tier` | `edge` | `edge`, `fog` or `cloud`. |
| `continuum/parent` | `fog-1` | Only on edges: the fog it hangs from. |
| `continuum/profile` | `rpi4` | The hardware profile. One profile = one CPU count. |
| `continuum/type` | `real` | Free text; the emulator uses `sim`. |

The names follow the same rule as the emulator: edges are numbered across fogs in
order, so with `fog-1: {edges: 2}` and `fog-2: {edges: 2}`, `edge-1` and `edge-2`
hang from `fog-1`, `edge-3` and `edge-4` from `fog-2`. Run `python3 -m macon
topology <scenario>` to see the list.

You have two ways to set them.

**Way 1: label them yourself** (you keep full control). For example:

```bash
export KUBECONFIG=~/.kube/my-cluster.yaml
kubectl label node pi-kitchen continuum/name=edge-1 continuum/tier=edge continuum/profile=rpi4 continuum/parent=fog-1 continuum/type=real
kubectl label node nuc-1      continuum/name=fog-1  continuum/tier=fog  continuum/profile=nuc  continuum/type=real
kubectl get nodes -L continuum/name,continuum/tier,continuum/parent,continuum/profile
```

**Way 2: let MACON label them.** Set `label_nodes: true` in the `infra` block and
list which real node is which logical node (A.4). MACON then labels exactly those
nodes, and nothing else. It taints nothing. It remembers which labels it added
(in a node annotation), and `macon down` removes only those.

### A.4 Start the management plane

On the management machine, in the repository folder:

```bash
cp .env.example .env        # then change every "change-me" password
make up
```

The nodes must reach three ports on this machine: **4317** (metrics, OTLP),
**5222** (XMPP, the agents talk here) and **9090** (Prometheus, the agents read
metrics here). You need **3000** (Grafana) from your own browser. If the machine
has a firewall, open those ports **only to your cluster's network**: ejabberd has
no TLS and Prometheus has no password.

Find the address of the management machine **as the nodes see it** (an address on
the same network as the nodes' `INTERNAL-IP`):

```bash
hostname -I
```

### A.5 The `infra` block

Add this block to your scenario file (for example a copy of
`scenarios/byoa-hello.yaml`). Replace the addresses:

```yaml
infra:
  backend: existing
  kubeconfig: ~/.kube/my-cluster.yaml   # ~ is your home folder
  collector: 192.168.1.50:4317          # management machine, as seen from the nodes
  prometheus_url: http://192.168.1.50:9090
  label_nodes: false                    # Way 1 (you labelled the nodes)
```

For Way 2, use this instead (left: logical name, right: the name in `kubectl get
nodes`). Every node of the scenario must be listed:

```yaml
infra:
  backend: existing
  kubeconfig: ~/.kube/my-cluster.yaml
  collector: 192.168.1.50:4317
  prometheus_url: http://192.168.1.50:9090
  label_nodes: true
  nodes:
    edge-1: pi-kitchen
    edge-2: pi-office
    fog-1: nuc-1
    cloud-1: big-server
```

Make the `topology:` of the scenario match the real machines: the number of fogs,
edges and clouds, and their **real CPU counts and memory**. On real machines
MACON applies no CPU limits, and the agents size a node by its profile. For
example, Raspberry Pi 4 edges with 4 cores:

```yaml
topology:
  fogs:
    fog-1: {edges: 2}
  clouds: 1
  tier_profiles:
    edge:  {profile: rpi4, cpus: 4, memory_mb: 4096}
    fog:   {profile: nuc,  cpus: 8, memory_mb: 16384}
    cloud: {profile: big,  cpus: 16, memory_mb: 65536}
  ram_budget_mb: 200000
```

`ram_budget_mb` is only the emulator's safety limit; make it large enough.

### A.5b Where the images come from

On your PC the images are built and copied into the emulator. A real cluster
**pulls** them from a registry instead; with `backend: existing` this is the
default (`images: {source: registry}`), you do not need to write it:

- **MACON's own images** (agent, network probe, `qos-app`, `ubench`) are published
  by the maintainers to `ghcr.io/marcolo-30/macon-<name>`, for both `amd64` and
  `arm64` (Raspberry Pis and AWS Graviton are `arm64`), except the **agent image:
  amd64 only** (its XMPP library, `slixmpp_multiplatform`, publishes no Linux arm64
  package), so on an all-arm64 cluster the agents cannot run yet; give them at least
  one amd64 fog or cloud node. `macon/images.lock.yaml`
  pins each one by digest. Check what your scenario will use:

  ```bash
  python3 -m macon images list scenarios/my-cluster.yaml
  ```

  **What you should see:** lines like `agent  ghcr.io/marcolo-30/macon-agent@sha256:...`.
  A `[warn] ... no digest` line means that image is not pinned yet (it uses a
  tag): fine for a try, not for results you publish.

- **Your app's images.** A component with `image:` is pulled as written (pin it
  by digest). A component with `build:` (like `apps/examples/hello`) must be
  pushed to a registry you can write to. Log in once, then push:

  ```bash
  docker login ghcr.io -u <your-github-user>     # a token with write:packages
  python3 -m macon images push scenarios/my-cluster.yaml --registry ghcr.io/<your-github-user>
  ```

  It builds for `linux/amd64,linux/arm64` (change it with `--platform`), pushes,
  and writes the digests to a `.lock.yaml` file next to the app spec (for the
  hello example, `apps/examples/hello.lock.yaml`). `macon up` uses that file. Make
  the new package public on GitHub (Packages, Package settings, Change
  visibility), or the nodes cannot pull it.

### A.6 Deploy and run

```bash
python3 -m macon validate scenarios/my-cluster.yaml
python3 -m macon plan     scenarios/my-cluster.yaml   # what up would do; changes nothing
python3 -m macon up       scenarios/my-cluster.yaml --yes
```

`--yes` is needed when MACON changes something on the nodes (labels with
`label_nodes: true`, or latency emulation). Without it, `up` stops and says what it
would change.

**What you should see** at the start of `up`:

```
--- cluster (existing)
    edge-1    -> pi-kitchen
    edge-2    -> pi-office
    fog-1     -> nuc-1
    cloud-1   -> big-server
```

then the OTel agents (one per node) and the network probe being applied, then
the apps and the agents, as on your PC. Possible `warning:` lines tell you about
values that do not match, for example `edge-1 (pi-kitchen): node has 4 CPUs,
scenario says 1`. Fix the scenario's `tier_profiles` so the agents size the nodes
right.

Then, as in [02-first-run.md](02-first-run.md):

```bash
python3 -m macon run    scenarios/my-cluster.yaml
python3 -m macon report scenarios/my-cluster.yaml
python3 -m macon down   scenarios/my-cluster.yaml
```

`macon down` removes the apps, the agents, the OTel agents, the network probe and
the labels MACON added. **It never deletes the cluster.**

> **If it fails**
> - `no node has the label continuum/name=edge-1`: that node is not labelled. Label
>   it (A.3, Way 1) or use `label_nodes: true` with `nodes:` (Way 2).
> - `label continuum/parent=fog-2, scenario fog-1`: the label and the scenario
>   disagree. Edges are numbered across fogs in order; check `macon topology`.
> - `several nodes carry continuum/name=edge-1`: two nodes have the same name.
>   Remove the label from one: `kubectl label node <node> continuum/name-`.
> - `the cluster does not answer`: see A.1.
> - Grafana shows no node metrics: the nodes cannot reach port 4317 of the
>   management machine. Check the firewall and the `collector:` address.
> - Pods stay in `ImagePullBackOff`: the nodes cannot pull an image. Check that
>   they reach the registry (`ghcr.io`), that the GHCR packages are public (or
>   add an image pull secret yourself), and run `python3 -m macon images list
>   <scenario>` to see which reference each image gets (A.5b).
> - `ErrImageNeverPull`: the scenario has `images: {source: local}`, which only
>   works on the emulator. Remove that line (`registry` is the default here).

### A.7 (Optional) Emulate the design latencies

Your real network has its own latency. To compare with the emulator, you can add
the design link latencies on top:

```yaml
infra:
  # ...
  emulate_latency: true
```

MACON then starts a DaemonSet in the namespace `macon-netem`. On every mapped node
it runs `tc netem` in the **host's network**, with the link profiles of the
scenario (the same values as the emulator). `macon down`, or `up` without
`emulate_latency`, removes it, and the rules go with it.

> **Risk.** This pod gets the host network and the `NET_ADMIN` capability, and it
> replaces the queueing setup of the network interface that reaches the other
> nodes. Traffic between continuum nodes gets slower and loses packets **on
> purpose**. Use it only on a cluster dedicated to experiments, never on a shared
> or production cluster. If a node disappears while the rules are on, they stay
> until that node reboots.

---

## Part B. A continuum on AWS

> **Not run by the maintainers.** Read [deploy/aws/README.md](../../deploy/aws/README.md)
> before you start: it has the cost table, the security notes and the
> limitations. With the default 7 nodes the stack costs about **0.60 USD per hour**
> (approximate, region-dependent), about 15 USD per day, **while it exists**.

The module in `deploy/aws/` creates, in one `terraform apply`:

- one EC2 instance per logical node, from the same `fog_count`, `edges_per_fog`
  and `cloud_count` as the emulator, with 1 / 2 / 4 vCPUs for edge / fog / cloud;
- a small k3s control plane; the nodes join with their `continuum/*` labels
  already set;
- a management VM that runs this repository's `compose.yaml` (Grafana,
  Prometheus, ejabberd, ...);
- the design link latencies with `tc netem` on every node (`emulate_latency`,
  on by default, so results compare with the emulator);
- firewall rules: only your own address (`admin_cidr`) reaches SSH, Grafana,
  Prometheus and the Kubernetes API.

### B.1 What you need

- An AWS account and the AWS CLI with a profile (`aws configure --profile macon`).
- Terraform 1.5+ (the local testbed does not need it; install it as in [01-install.md](01-install.md), section "Optional: Terraform").
- An SSH key (`ssh-keygen -t ed25519`), loaded in your SSH agent (`ssh-add`).

### B.2 Create it

```bash
cd deploy/aws
curl -s https://checkip.amazonaws.com        # your public IP
openssl rand -hex 16                         # run twice: two passwords
```

Create `deploy/aws/terraform.tfvars` (git ignores it; it holds secrets):

```hcl
aws_profile            = "macon"
admin_cidr             = "203.0.113.7/32"     # your public IP + /32
ssh_public_key         = "ssh-ed25519 AAAA... you@laptop"
grafana_admin_password = "<first password>"
xmpp_admin_password    = "<second password>"
git_ref                = "main"               # better: a tag
```

```bash
terraform init
terraform apply          # read the plan, then type yes
eval "$(terraform output -raw wait_ready_command)"
```

**What you should see:** `Apply complete!`, then (after a few minutes)
`macon-init: done ...` from the management VM.

> **If it fails**
> - `admin_cidr must be a CIDR block ... and not 0.0.0.0/0`: give your own IP with
>   `/32`.
> - `No valid credential sources found`: the AWS profile is wrong. Check
>   `aws sts get-caller-identity --profile macon`.
> - An `InsufficientInstanceCapacity` or `Unsupported` error for `c7g`: that
>   region or zone does not offer the type. Try another `availability_zone` or
>   `region`.

### B.3 Connect MACON

```bash
terraform output -raw kubeconfig_command_on_management   # copy this line
terraform output -raw infra_block
terraform output -raw scenario_topology
eval "$(terraform output -raw ssh_management)"           # now you are on the management VM
```

On the management VM, paste the copied line (it writes `~/.kube/macon-aws.yaml`),
then check:

```bash
kubectl --kubeconfig ~/.kube/macon-aws.yaml get nodes -L continuum/name,continuum/tier,continuum/parent
```

**What you should see:** the control plane plus `edge-1` ... `cloud-1`, all
`Ready`, with their tiers and parents.

Then make a scenario there (`/opt/macon-testbed/scenarios/my-aws.yaml`): start from
`scenarios/byoa-hello.yaml`, replace its `topology:` with the `scenario_topology`
output and add the `infra_block` output. Keep `emulate_latency: false` in the
`infra` block: the AWS nodes already apply netem at boot. Then:

```bash
cd /opt/macon-testbed && . .venv/bin/activate
python3 -m macon up     scenarios/my-aws.yaml --yes
python3 -m macon run    scenarios/my-aws.yaml
python3 -m macon report scenarios/my-aws.yaml
python3 -m macon down   scenarios/my-aws.yaml
```

Grafana is at `terraform output -raw grafana_url` (user `admin`, your
`grafana_admin_password`). Copy the results home with `scp -r
ubuntu@<management IP>:/opt/macon-testbed/results/<run> .`.

### B.4 Destroy it (do not forget)

```bash
cd deploy/aws
terraform destroy        # type yes
```

**What you should see:** `Destroy complete!`. Then look at the EC2 console of
your region: no instances, volumes or Elastic IPs with the tag `project = macon`
should be left. A forgotten stack costs about 450 USD a month.

---

## 4. Differences to keep in mind

When you compare results from real machines with results from the emulator:

- **CPU.** Real nodes have their real speed. On the emulator all nodes share one
  PC's CPU and differ only by quota. A Raspberry Pi core is much slower than a PC
  core, so "1 CPU" is not the same everywhere: describe your hardware in the paper.
- **Network.** Without `emulate_latency`, latencies are whatever your network
  gives, and they change over time. With it, the real latency is added on top of
  the design values. The network probe (`netprobe`) measures what you really get:
  check the `Continuum / Network` dashboard.
- **Images.** The emulator copies images into the cluster. Real clusters pull them
  from a registry (A.5b), as multi-arch images pinned by digest.
- **Nobody resets your cluster.** `macon down` leaves the cluster as it found it
  (minus what MACON added), but other workloads on the same nodes will disturb your
  measurements. Use dedicated nodes when you can.
