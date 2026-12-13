#!/usr/bin/env bash
# Install the macon CLI on a fresh Linux machine (docs/paper-suite.md, section 2).
#
#   curl -fsSL https://raw.githubusercontent.com/marcolo-30/macon-testbed/main/scripts/install.sh | bash
#
# 1. Docker: if missing (Ubuntu), installs Docker Engine + compose v2 + buildx with
#    apt (fallback: Docker's get.docker.com script), starts it and adds you to the
#    docker group; if only compose v2 is missing, installs it. WSL: use Docker Desktop.
# 2. checks Python >= 3.10 and that it can create a venv; if not, installs the
#    matching python3.X-venv package with apt;
# 3. creates the venv (default ~/macon-venv) and installs macon-testbed from TestPyPI;
# 4. installs the pinned k3d, kubectl and docker buildx (`macon tools install`, no sudo).
# Steps 1-2 ask for your sudo password only when they install something.
#
# Environment: MACON_VERSION (default below), MACON_VENV (default ~/macon-venv),
# PYTHON (default python3), MACON_SKIP_DOCKER=1 (leave Docker alone).
set -euo pipefail

# Everything in main(), called on the last line: with `curl | bash`, bash only runs
# it once the whole script has been read (a command reading stdin cannot eat it).
main() {
VERSION="${MACON_VERSION:-0.10.3}"
VENV="${MACON_VENV:-$HOME/macon-venv}"
PY="${PYTHON:-python3}"

say() { printf '%s\n' "$*"; }
die() { printf 'ABORTED: %s\n' "$*" >&2; exit 1; }
SUDO=""
[ "$(id -u)" -eq 0 ] || SUDO="sudo"
apt_install() { $SUDO apt-get install -y -qq "$@" </dev/null >/dev/null; }
RELOGIN=""

# --- 1. Docker
if [ "${MACON_SKIP_DOCKER:-}" = "1" ]; then
    say "docker: skipped (MACON_SKIP_DOCKER=1)"
elif ! command -v docker >/dev/null; then
    if grep -qi microsoft /proc/version 2>/dev/null; then
        die "docker not found in WSL: install Docker Desktop and enable its WSL integration for this distro (README, Windows), then run this again"
    fi
    # apt only (Ubuntu / Debian); on Debian the distro names fail and get.docker.com is used
    command -v apt-get >/dev/null \
        || die "docker not found: install Docker Engine (https://docs.docker.com/engine/install/), then run this again"
    say "docker: missing, installing Docker Engine, compose v2 and buildx (apt) ..."
    $SUDO apt-get update -qq </dev/null
    if ! apt_install docker.io docker-compose-v2 docker-buildx; then
        say "docker: distro packages not available, using Docker's script (get.docker.com)"
        curl -fsSL https://get.docker.com -o /tmp/get-docker.sh
        $SUDO sh /tmp/get-docker.sh </dev/null >/dev/null || die "could not install Docker"
        rm -f /tmp/get-docker.sh
    fi
    $SUDO systemctl enable --now docker >/dev/null 2>&1 || $SUDO service docker start >/dev/null 2>&1 || true
    say "docker: $($SUDO docker version --format '{{.Server.Version}}' 2>/dev/null || echo installed)"
else
    say "docker: $(docker --version)"
fi
if [ "${MACON_SKIP_DOCKER:-}" != "1" ] && command -v docker >/dev/null; then
    if ! docker compose version >/dev/null 2>&1 && ! $SUDO docker compose version >/dev/null 2>&1; then
        command -v apt-get >/dev/null || die "docker compose v2 missing: install the docker-compose-plugin package"
        say "docker compose v2: missing, installing (apt)"
        $SUDO apt-get update -qq </dev/null
        apt_install docker-compose-v2 || apt_install docker-compose-plugin || die "could not install docker compose v2"
    fi
    if [ "$(id -u)" -ne 0 ] && ! id -nG | grep -qw docker; then
        $SUDO groupadd -f docker
        $SUDO usermod -aG docker "$(id -un)"
        RELOGIN=1
        say "docker: added $(id -un) to the docker group (log out and in for it to apply)"
    fi
fi

command -v "$PY" >/dev/null || die "$PY not found: sudo apt-get install -y python3"
PYV="$("$PY" -c 'import sys; print("%d.%d" % sys.version_info[:2])')"
"$PY" -c 'import sys; sys.exit(sys.version_info < (3, 10))' || die "Python $PYV is too old: macon needs 3.10 or newer"
say "python $PYV"

# venv + ensurepip work? (Debian/Ubuntu ship them in a separate python3.X-venv package)
probe="$(mktemp -d)"
if "$PY" -m venv "$probe/v" >/dev/null 2>&1; then
    say "venv: ok"
else
    command -v apt-get >/dev/null || die "Python cannot create a venv; install the venv module of Python $PYV"
    say "venv: missing, installing python$PYV-venv (apt)"
    $SUDO apt-get update -qq </dev/null
    $SUDO apt-get install -y -qq "python$PYV-venv" </dev/null >/dev/null \
        || $SUDO apt-get install -y -qq python3-venv </dev/null >/dev/null \
        || die "could not install python$PYV-venv"
    rm -rf "$probe/v"
    "$PY" -m venv "$probe/v" >/dev/null 2>&1 || die "Python still cannot create a venv after installing python$PYV-venv"
    say "venv: ok"
fi
rm -rf "$probe"

if [ -x "$VENV/bin/pip" ]; then
    say "venv $VENV: exists, reusing it"
else
    # --clear: a venv left half-made by an earlier failed attempt (no pip) is rebuilt
    "$PY" -m venv --clear "$VENV"
    say "venv $VENV: created"
fi

say "installing macon-testbed==$VERSION (TestPyPI) ..."
"$VENV/bin/pip" install -q --upgrade pip </dev/null
"$VENV/bin/pip" install -q --index-url https://test.pypi.org/simple/ --extra-index-url https://pypi.org/simple/ \
    "macon-testbed==$VERSION" </dev/null
"$VENV/bin/macon" --version

"$VENV/bin/macon" tools install </dev/null

say ""
say "done. Next, in every new terminal: source $VENV/bin/activate"
say "then: macon init ~/macon-ws && cd ~/macon-ws && macon doctor"
if [ -n "$RELOGIN" ]; then
    say ""
    say "IMPORTANT: log out and in again (or run: newgrp docker) so docker works without sudo;"
    say "until then macon doctor reports 'docker daemon not reachable'."
fi
}

main "$@"
