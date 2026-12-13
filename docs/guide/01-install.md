# 1. Install the MACON testbed

This guide is for someone who has never used Docker, Kubernetes, SPADE or
MACON. It explains what the testbed is, what your computer needs, and
how to install everything. You will not start the testbed yet: that is the next
guide.

How to read it:

- Grey blocks are commands. Copy them and paste them into a terminal.
- After each step, **What you should see** tells you what a good result looks like.
- Each section ends with an **If it fails** box.

---

## 1.1 What is this?

### The idea in three sentences

Some applications run on small devices near the user (the *edge*), some on
medium machines in between (the *fog*), and some in a data center (the
*cloud*). Together these levels are called the *continuum*. This testbed builds
a fake continuum on your own computer, runs applications on it, overloads them,
and lets software agents move parts of the applications to better machines.

### Words you will meet

| Word | Meaning |
|---|---|
| Container | A small, isolated box that runs one program with everything it needs. **Docker** is the tool that runs containers. |
| Docker Compose | A Docker tool that starts several containers together from one file (`compose.yaml`). |
| Kubernetes | A system that runs containers on a group of machines (a *cluster*) and decides where each one runs. Each machine is a *node*. A running container in Kubernetes is called a *pod*. |
| k3d | A tool that creates a small Kubernetes cluster where every node is itself a Docker container. No real extra machines are needed. |
| kubectl | The command-line tool to talk to a Kubernetes cluster. |
| Infra backend | The part of the `macon` command (Python, `macon/infra/`) that creates or connects the cluster. The `k3d` backend builds the fake continuum on your computer; the `existing` backend uses a cluster you already have (chapter 4). |
| QoS | *Quality of Service*: how well an application is doing. In this testbed every application reports a QoS number between 0 (very bad) and 1 (perfect). |
| Agent | A program that watches something and acts on its own. The MACON agents are written with **SPADE**, a Python library for multi-agent systems. |
| XMPP | A chat protocol. The agents use it to send messages to each other. **ejabberd** is the XMPP server. |
| Metrics | Numbers measured over time (CPU use, response time, QoS). |

### The two planes

The testbed has two separate parts, called *planes*.

**1. Management plane.** Tools that observe and connect everything. They run
with Docker Compose:

- **ejabberd**: the XMPP server, so the agents can talk.
- **OpenTelemetry (OTel) Collector**: receives metrics from the cluster.
- **Prometheus**: stores the metrics.
- **Grafana**: shows the metrics as dashboards in your web browser.
- **Loki** and **Alloy**: collect and store the agents' event logs, so Grafana can show them as readable sentences.

**2. Plane under test.** The fake continuum. It is a k3d cluster created by the `macon` command (Python,
`macon/infra/k3d.py`):

- Nodes in a hierarchy: **edge** nodes hang from a **fog** node, and fog nodes
  hang from the **cloud**.
- Each node has its own **CPU and memory limits**: edge 1 CPU / 1 GB, fog
  2 CPUs / 2 GB, cloud 4 CPUs / 4 GB. A small edge node gets slow quickly.
- Each pair of nodes has an **emulated network delay** (for example 10 ms
  between an edge and its fog, 50 ms between an edge and the cloud). It is made
  with a Linux tool called `tc netem`.
- Every node runs an OTel agent (sends its metrics) and a small probe that
  measures the real delay to the other nodes.

### The applications

The applications under test run as pods on the nodes. The main one is
**µBench**, a small set of services that call each other and use CPU, memory
and disk. Every application reports its QoS (0 to 1) in the same way, so the
agents can read any of them. When a node gets too much work, the application
becomes slow and its QoS drops.

### The MACON agents

MACON is the multi-agent system under study. The nodes are split into
*domains* (by default one fog node plus its edge nodes). Each domain has one
agent. Each agent repeats a loop called **MAPE-K**:

1. **Monitor**: read the metrics (QoS, CPU, delays).
2. **Analyze**: is the QoS too low, or will it be soon?
3. **Plan**: choose which part (*component*) of the application to move, and where.
4. **Execute**: move it (the component restarts on the new node).
5. **K**nowledge: what the agent knows, shared by the four steps.

If no node in its own domain is good enough, an agent asks the other agents for
a node using **Contract Net**: it sends a request, the others answer with an
offer or a refusal, and it accepts the best offer. These messages go over XMPP.

A *scenario* file (`scenarios/*.yaml`) describes a whole experiment: the
nodes, the domains, the applications, the load and the agents' policy. The
`macon` command reads it and builds and runs everything.

### Diagram

```
+-- MANAGEMENT PLANE (Docker Compose) --+        +-- PLANE UNDER TEST (k3d, macon infra) --+
|                                       |  XMPP  |                                        |
| ejabberd (XMPP) <------------------------------+ MACON agents (one per domain)          |
|                                       |        |                                        |
| OTel Collector -> Prometheus -> Grafana <------+ edge-1 edge-2      edge-3 edge-4       |
| Alloy -> Loki (agent events)          | metrics|     \   /              \   /            |
|                                       |        |     fog-1              fog-2            |
| ./results (experiment output)         |        |          \            /                |
|                                       |        |             cloud-1                    |
+---------------------------------------+        | apps run on the nodes; every node has  |
                                                 | CPU/memory limits and link delays      |
                                                 +----------------------------------------+
```

---

## 1.2 Requirements

### Computer

| Resource | What you need |
|---|---|
| CPU | About 4 cores recommended. |
| Memory (RAM) | About 6 GB **free** recommended. The 7-worker topology (4 edge, 2 fog, 1 cloud) uses about 3.5 GiB when idle. |
| Disk | Several GB for Docker images, the cluster and the metrics. Plan for at least 20 GB free (this is an estimate, not a measured value). |
| Operating system | Windows 10/11 with WSL 2, Linux, or macOS. |

About memory: the node limits (1 GB per edge, 2 GB per fog, 4 GB per cloud) are
**ceilings**, not reservations. A node only uses what it needs. The setting
`RAM_BUDGET_MB` (section 1.4) is a safety check: `macon` refuses to create a
cluster whose ceilings add up to more than this number. The 7-worker topology
has ceilings of 4x1 + 2x2 + 1x4 = 12 GB, so it needs `RAM_BUDGET_MB=13000`
(the default is 9000).

### Free network ports

A *port* is a number that a program listens on. These ports on your computer
must be free:

| Port | Used by |
|---|---|
| 3000 | Grafana (web page) |
| 3100 | Loki |
| 4317, 4318 | OTel Collector (metrics in) |
| 5222 | ejabberd (XMPP, agents) |
| 5280 | ejabberd (web admin) |
| 9090 | Prometheus (web page) |
| one more | the Kubernetes API of the k3d cluster (k3d picks it when it creates the cluster) |

Check that nothing is listening on them (Linux and WSL):

```bash
ss -ltn | grep -E ':(3000|3100|4317|4318|5222|5280|9090) ' || echo "all free"
```

**What you should see:** `all free`.

> **If it fails**
>
> - A line is printed: a program already uses that port. Stop that program, or
>   change the port on the left side of the `ports:` mapping in `compose.yaml`.
> - `ss: command not found`: on macOS use `lsof -nP -iTCP -sTCP:LISTEN` and look for the same numbers.

---

## 1.3 Install the tools

You need these tools. The versions the testbed was tested with are in the last column.

| Tool | Why | Check command | Tested with |
|---|---|---|---|
| Docker Engine 24+ (or Docker Desktop) | runs every container, including the k3d nodes | `docker version` | |
| Docker Compose v2 | `docker compose ...` (not the old `docker-compose`) | `docker compose version` | |
| k3d 5.x | the local Kubernetes cluster | `k3d version` | v5.9.0 (k3s v1.35.5) |
| kubectl | talk to the cluster | `kubectl version --client` | v1.36.1 |
| make, git, curl | automation and scripts | `make --version` | |
| Python 3.10+ with PyYAML | the `macon` command; it also creates the cluster | `python3 -c 'import yaml'` | |
| GitHub CLI (optional) | only to publish the repo | `gh --version` | |
| Terraform 1.5+ (optional) | only for the AWS path of [04-cloud.md](04-cloud.md) (`deploy/aws/`); the local testbed does not use it | `terraform version` | |

You do not need to install k6 or SPADE yourself: they run inside containers.

Pick your operating system below, then go to "Install Python packages" and
"Check everything".

### Windows (WSL 2 + Docker Desktop)

*WSL 2* (Windows Subsystem for Linux) runs a real Linux (for example Ubuntu)
inside Windows. You will type every command of this guide in the Linux
terminal, not in PowerShell, except where it says PowerShell.

1. Install WSL 2 with Ubuntu. In PowerShell:

   ```powershell
   wsl --install -d Ubuntu
   ```

   Restart Windows if asked. Then check the version, also in PowerShell:

   ```powershell
   wsl -l -v
   ```

   **What you should see:** your distro (for example `Ubuntu`) with `VERSION` `2`.
   If it says `1`, run `wsl --set-version Ubuntu 2`.

2. Install **Docker Desktop** for Windows and start it. It must be **running**
   whenever you use the testbed.

3. In Docker Desktop open *Settings -> Resources -> WSL Integration*. Enable
   your default distro **and** your specific distro (for example Ubuntu). Click
   *Apply & Restart*.

4. Open a **new** Ubuntu terminal and check Docker:

   ```bash
   docker version
   docker compose version
   ```

   **What you should see:** both commands print version information, with a
   `Server:` part in the first one.

5. Install the other tools inside Ubuntu: follow the **Linux** steps below,
   but skip the Docker step (Docker Desktop provides it).

6. **Keep the repository inside the Linux filesystem**, for example
   `~/macon-testbed`. Do not put it under `/mnt/c/...` (your Windows drive):
   there, files are much slower and you may get permission errors.

### Linux (Ubuntu / Debian)

1. Basic tools:

   ```bash
   sudo apt update
   sudo apt install -y make git curl python3 python3-pip python3-venv
   ```

   **What you should see:** the install ends without `E:` error lines.

2. Docker Engine and the Compose plugin: install them from the official Docker
   documentation for your distribution (https://docs.docker.com/engine/install/).
   Then let your user run Docker without `sudo`:

   ```bash
   sudo usermod -aG docker $USER
   ```

   Log out and log back in (or restart), then check:

   ```bash
   docker version
   docker compose version
   ```

   **What you should see:** both print versions, and `docker version` has a `Server:` part.

3. k3d and kubectl. With the `macon` CLI installed (`pip install macon-testbed`),
   one command installs the tested versions (sha256 checked, no sudo), docker buildx
   (the modern image builder), and Docker itself when it is missing (with sudo):

   ```bash
   macon setup          # also installs Docker if missing (asks first)
   ```

   Or by hand:

   ```bash
   curl -s https://raw.githubusercontent.com/k3d-io/k3d/main/install.sh | bash
   sudo snap install kubectl --classic
   ```

   If you do not have `snap`, download the kubectl binary from
   https://kubernetes.io/docs/tasks/tools/ instead.

   **What you should see:** `k3d version` and `kubectl version --client` print versions.

4. Optional, only if you want to publish to GitHub: install the GitHub CLI
   (https://cli.github.com/). Check with `gh --version`.

### macOS

1. Install **Docker Desktop** for Mac and start it.
2. Install Homebrew (https://brew.sh) if you do not have it, then:

   ```bash
   brew install k3d kubectl git make python
   ```

**What you should see:** `docker version`, `docker compose version`,
`k3d version` and `kubectl version --client` all print versions.

### Optional: Terraform (only for AWS)

You do **not** need Terraform to run the testbed on your computer: the `macon`
command (Python) creates the cluster. Terraform is used only by the AWS module
in `deploy/aws/`, explained in [04-cloud.md](04-cloud.md). If you plan to use
it, install Terraform 1.5 or newer from the official HashiCorp page
(https://developer.hashicorp.com/terraform/install).

**What you should see:** `terraform version` prints `Terraform v1.5` or newer.

### Install Python packages

The `macon` command (which also creates the cluster) needs only one Python
package, **PyYAML** (exact version in
`macon/requirements.txt`: `PyYAML==6.0.4`). Do this **after** you have the code
(section 1.4), from the repository folder.

Check your Python version first:

```bash
python3 --version
```

**What you should see:** `Python 3.10` or newer.

A *virtual environment* (venv) is a private folder for Python packages, so they
do not mix with the system ones. Newer Ubuntu versions require it. Create one and
install:

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -r macon/requirements.txt
```

**What you should see:** `Successfully installed PyYAML-6.0.4` (or
`Requirement already satisfied`).

Each time you open a new terminal, activate it again with `. .venv/bin/activate`
before using `python3 -m macon`.

Check it:

```bash
python3 -c 'import yaml; print("yaml ok")'
python3 -m macon --help
```

**What you should see:** `yaml ok`, then a usage text that lists
`validate, topology, plan, verify, up, down, run, infra, report`.

### Check everything: `make preflight`

(`python3 -m macon doctor` runs a longer check: also the free ports, memory,
the Docker network and WSL hints.)

From the repository folder:

```bash
make preflight
```

It checks that `docker`, `k3d`, `kubectl`, `make`, `curl` and `python3` are
installed, that the Docker daemon (the background part of Docker) answers,
that Docker Compose v2 is present, and that Python can import PyYAML.

**What you should see:**

```
Checking prerequisites...
  [ok]      docker
  [ok]      k3d
  [ok]      kubectl
  [ok]      make
  [ok]      curl
  [ok]      python3
  [ok]      docker daemon reachable
  [ok]      docker compose v2
  [ok]      python3 PyYAML
All good.
```

Run it with the venv active (`. .venv/bin/activate`), or the PyYAML check fails.

> **If it fails**
>
> - `[missing] docker` in WSL, or `The command 'docker' could not be found in this WSL 2 distro`:
>   WSL integration is off. Do step 3 of the Windows section again.
> - `[error] docker daemon not reachable`: Docker is not running. Start Docker
>   Desktop, or on Linux run `sudo systemctl start docker`.
> - `permission denied ... docker.sock` on Linux: you are not in the `docker`
>   group yet. Run the `usermod` command above, then log out and in.
> - `[missing] docker compose v2 plugin`: install the Compose plugin. The old
>   `docker-compose` (with a dash) is not enough.
> - `[missing] k3d` or `[missing] kubectl`: do the k3d/kubectl step again and
>   open a new terminal.
> - `error: externally-managed-environment` from `pip`: you skipped the venv.
>   Run the three venv commands above.
> - `[missing] PyYAML` or `No module named yaml`: the venv is not active. Run
>   `. .venv/bin/activate` (and `pip install -r macon/requirements.txt` if you
>   never did).

---

## 1.4 Get the code and configure it

There are two ways to get the `macon` command:

| | Option A: `pip install` | Option B: `git clone` (main path) |
|---|---|---|
| For | running scenarios, trying the testbed | development, the paper's experiments, `make` targets, the ML pipeline |
| You get | the `macon` command and a *workspace* folder made by `macon init` | the whole repository; the repo folder is the workspace |
| Commands | `macon ...` (no `make`) | `make ...` and `python3 -m macon ...` |

The rest of this guide uses Option B. Option A is short:

### Option A: pip install (TestPyPI for now)

Releases are published to **TestPyPI** (the test index of PyPI) until the
package is stable; real PyPI comes later (`docs/packaging.md`). Use a venv:

```bash
python3 -m venv ~/macon-venv
. ~/macon-venv/bin/activate
pip install --index-url https://test.pypi.org/simple/ \
  --extra-index-url https://pypi.org/simple/ macon-testbed
macon --version
```

The `--extra-index-url` lets pip take PyYAML from the real PyPI.
**What you should see:** `macon-testbed 0.10.0` (or newer).

Create a workspace (a folder with `compose.yaml`, a `.env` with **generated**
passwords, `management/`, `scenarios/` and `results/`) and check the
prerequisites:

```bash
macon init ~/macon-ws
cd ~/macon-ws
macon doctor
```

**What you should see:** `workspace created in ...`, then one `PASS`, `WARN`
or `FAIL` line per check (Docker, Compose v2, k3d, kubectl, free ports 3000,
4317, 5222 and 9090, memory, the `macon_default` network, WSL hints) and
`0 FAIL`. A `WARN docker network macon_default missing` is normal before the
first start. `macon init` never overwrites: in a folder that already has
these files it writes nothing.

Then start the management plane and a cluster (1 fog, 1 edge, 1 cloud;
`macon stack up scenarios/current-7.yaml` builds that scenario's 7 workers):

```bash
macon stack up
macon topology scenarios/example.yaml
```

Always run `macon` from the workspace folder (or set `MACON_HOME=~/macon-ws`):
it reads `compose.yaml` and writes the kubeconfigs and `results/` there.
`macon stack down` removes the cluster and stops the management plane (the
volumes stay). Continue with [02-first-run.md](02-first-run.md), replacing
`make up` / `make cluster-up` by `macon stack up` and `python3 -m macon` by
`macon`.

Limits of Option A: the `make` targets (`make experiment`, `make ml-*`, the
compose agents of v0.4-v0.6) need the repository; `macon run` records the git
commit of the workspace only if the workspace is a git repository.

### Option B: clone the repository

*Cloning* downloads the code with its git history. In WSL, run this in your
Linux home folder (not under `/mnt/c`):

```bash
cd ~
git clone https://github.com/marcolo-30/macon-testbed.git
cd macon-testbed
```

**What you should see:** `Cloning into 'macon-testbed'...` and then a prompt
inside the new folder. `ls` shows `Makefile`, `README.md`, `compose.yaml`,
`deploy`, `macon`, `scenarios` and more.

Now do "Install Python packages" (section 1.3) if you have not yet, then run
`make preflight`.

### Secrets: the `.env` file

The file `.env` holds passwords for the management plane. The repository has an
example, `.env.example`. Copy it:

```bash
cp .env.example .env
```

Open `.env` in a text editor (for example `nano .env`) and replace **every**
`change-me` with a password of your own:

| Variable | What it is | Change it? |
|---|---|---|
| `XMPP_DOMAIN` | the XMPP domain, `macon.local` | **No.** It must match `management/ejabberd/ejabberd.yml`. |
| `XMPP_ADMIN_USER` | ejabberd admin user name | optional |
| `XMPP_ADMIN_PASS` | ejabberd admin password | **yes** |
| `XMPP_AGENTS` | XMPP accounts created by `make bootstrap`, as `user:password` pairs separated by spaces | **yes**, the password after `macon_agent:` |
| `AGENT_A_PASSWORD`, `AGENT_B_PASSWORD` | only for the older v0.6 setup; commented out (lines start with `#`) | only if you use that setup |
| `GRAFANA_ADMIN_USER` | Grafana login name | optional |
| `GRAFANA_ADMIN_PASSWORD` | Grafana login password | **yes** |

Some comments in `.env.example` are in Spanish; the variable names are what matter.

Check that no `change-me` is left in an active line:

```bash
grep -v '^#' .env | grep change-me || echo "no change-me left"
```

**What you should see:** `no change-me left`.

**Never commit `.env`** to git. It is already listed in `.gitignore`, so
`git status` does not show it. Keep it that way.

### Cluster size: the `local.mk` file

The size of the plane under test is set with four values:

| Value | Meaning | Default |
|---|---|---|
| `FOG` | number of fog nodes | 1 |
| `EDGE_PER_FOG` | edge nodes under each fog node (total edge nodes = `FOG` x `EDGE_PER_FOG`) | 1 |
| `CLOUD` | number of cloud nodes | 1 |
| `RAM_BUDGET_MB` | safety limit for the sum of the nodes' memory ceilings, in MB | 9000 |

The cluster needs between 2 and 16 worker nodes in total.

You can pass these values on every command (`make cluster-up FOG=2 ...`), but
it is easier to write them once in a file called `local.mk` in the repository
folder. `make` reads it automatically, and git ignores it.

The 7-worker topology used in the published experiments (edge-1 and edge-2
under fog-1, edge-3 and edge-4 under fog-2, and cloud-1):

```bash
cat > local.mk <<'EOF'
FOG := 2
EDGE_PER_FOG := 2
CLOUD := 1
RAM_BUDGET_MB := 13000
EOF
```

Check what `make` will use:

```bash
make show-config
```

**What you should see:**

```
EDGE_PER_FOG=2 FOG=2 CLOUD=1 RAM_BUDGET_MB=13000
workers: 7
```

(This only prints; it creates nothing.)

You can also preview the nodes and links of the same 7-worker topology,
described as a scenario file, without creating anything:

```bash
python3 -m macon topology scenarios/current-7.yaml
```

**What you should see:** `nodes: 7 workers`, a table with `edge-1` to
`edge-4`, `fog-1`, `fog-2`, `cloud-1`, the domains `d1` and `d2`, 21 links,
and the last two lines

```
infra: backend k3d, k3d cluster continuum (`macon infra plan` previews the changes)
make: FOG=2 EDGE_PER_FOG=2 CLOUD=1 RAM_BUDGET_MB=13000
```

The `make:` line gives the `local.mk` values that build the same cluster.

**Why `make verify` and `make cluster-up` need the same values.** `make
cluster-up` compares the values it is given with the running cluster and
changes only what differs (it also remembers what it applied last, in
`infra/.generated/state-continuum.json`). `make verify` checks the running cluster
against the values it is given. If you create the cluster with 7 workers and
run `make verify` with other values, the checks compare against the wrong
topology and fail. And if you run `make cluster-up` with a different number of
nodes, it **recreates the cluster** (the applications are deployed again).
`make cluster-plan` shows what `make cluster-up` would change, without changing
anything. Keeping the values in `local.mk` avoids both problems,
because every `make` command reads the same file.

> **If it fails**
>
> - `git: command not found`: install git (section 1.3).
> - `make show-config` still shows `FOG=1 EDGE_PER_FOG=1`: `local.mk` is not
>   in the repository folder, or a line is mistyped. Run `cat local.mk` and
>   compare with the block above.
> - Later, `make cluster-up` (or `make topology`) stops with
>   `invalid scenario: topology: worker memory ceilings add up to ... MB, above ram_budget_mb`: raise
>   `RAM_BUDGET_MB` in `local.mk`, or use fewer nodes. With little RAM, start
>   with the default (no `local.mk`: 1 edge, 1 fog, 1 cloud).
> - It says `... workers; the cluster needs between 2 and 16`: change the counts so
>   that `FOG x EDGE_PER_FOG + FOG + CLOUD` (the `workers:` line of
>   `make show-config`) is between 2 and 16.

---

## 1.5 Troubleshooting the install

| Symptom | Likely cause and fix |
|---|---|
| `docker: command not found` in WSL | WSL integration is off in Docker Desktop (section 1.3, Windows step 3). |
| `The command 'docker' could not be found in this WSL 2 distro` | Same: enable WSL integration for your distro, then *Apply & Restart*. |
| `Cannot connect to the Docker daemon` | Docker Desktop or the Docker daemon is not running. Start it. |
| `k3d: command not found` | Install k3d (section 1.3), then open a new terminal. |
| `wsl -l -v` shows `VERSION 1` | Run `wsl --set-version <distro> 2` in PowerShell. |
| Very slow commands or permission errors in WSL | The repository is under `/mnt/c/...`. Clone it again into your Linux home (`~`). |
| `port is already allocated` (later, when starting) | Another program uses that port. Stop it, or edit the port mapping in `compose.yaml` (section 1.2). |
| `error: externally-managed-environment` from `pip` | Use a virtual environment (section 1.3, "Install Python packages"). |
| `ModuleNotFoundError: No module named 'yaml'` | The venv is not active, or PyYAML is not installed: `. .venv/bin/activate` and `pip install -r macon/requirements.txt`. |
| ejabberd unhealthy (later, when starting) | The XMPP domain in `management/ejabberd/ejabberd.yml` must match `XMPP_DOMAIN` in `.env`. Leave both as `macon.local`. |
| A scenario command prints an error and stops | The scenario file is invalid (for example a typo in a key: unknown keys are errors). Read the message, fix the file, and run `python3 -m macon validate scenarios/<name>.yaml`. |

---

Next: [02-first-run.md](02-first-run.md)
