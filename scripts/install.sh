#!/usr/bin/env bash
# Install the macon CLI on a fresh Linux machine (docs/paper-suite.md, section 2).
#
#   curl -fsSL https://raw.githubusercontent.com/marcolo-30/macon-testbed/main/scripts/install.sh | bash
#
# Only what macon cannot do before it exists:
# 1. checks Python >= 3.10 and that it can create a venv; if not, installs the
#    matching python3.X-venv package with apt (asks for your sudo password);
# 2. creates the venv (default ~/macon-venv) and installs macon-testbed from TestPyPI;
# then `macon setup --yes` checks the machine and installs what is missing
# (Docker, compose v2, k3d, kubectl, buildx: macon/hostsetup.py).
#
# Environment: MACON_VERSION (default below), MACON_VENV (default ~/macon-venv),
# PYTHON (default python3).
set -euo pipefail

# Everything in main(), called on the last line: with `curl | bash`, bash only runs
# it once the whole script has been read (a command reading stdin cannot eat it).
main() {
VERSION="${MACON_VERSION:-0.10.5}"
VENV="${MACON_VENV:-$HOME/macon-venv}"
PY="${PYTHON:-python3}"

say() { printf '%s\n' "$*"; }
die() { printf 'ABORTED: %s\n' "$*" >&2; exit 1; }
SUDO=""
[ "$(id -u)" -eq 0 ] || SUDO="sudo"

command -v "$PY" >/dev/null || die "$PY not found: sudo apt-get install -y python3"
PYV="$("$PY" -c 'import sys; print("%d.%d" % sys.version_info[:2])')"
"$PY" -c 'import sys; sys.exit(sys.version_info < (3, 10))' || die "Python $PYV is too old: macon needs 3.10 or newer"
say "[1/3] python $PYV"

# venv + ensurepip work? (Debian/Ubuntu ship them in a separate python3.X-venv package)
probe="$(mktemp -d)"
if ! "$PY" -m venv "$probe/v" >/dev/null 2>&1; then
    command -v apt-get >/dev/null || die "Python cannot create a venv; install the venv module of Python $PYV"
    say "      venv module missing: installing python$PYV-venv (apt, asks for sudo)"
    $SUDO apt-get update -qq </dev/null
    $SUDO apt-get install -y -qq "python$PYV-venv" </dev/null >/dev/null \
        || $SUDO apt-get install -y -qq python3-venv </dev/null >/dev/null \
        || die "could not install python$PYV-venv"
    rm -rf "$probe/v"
    "$PY" -m venv "$probe/v" >/dev/null 2>&1 || die "Python still cannot create a venv after installing python$PYV-venv"
fi
rm -rf "$probe"

if [ -x "$VENV/bin/pip" ]; then
    say "[2/3] venv $VENV (exists, reused)"
else
    # --clear: a venv left half-made by an earlier failed attempt (no pip) is rebuilt
    "$PY" -m venv --clear "$VENV"
    say "[2/3] venv $VENV (created)"
fi
say "      installing macon-testbed==$VERSION (TestPyPI) ..."
"$VENV/bin/pip" install -q --upgrade pip </dev/null
# --no-cache-dir: pip keeps the index page up to 10 min, so a release published after
# an earlier attempt would look missing; retries cover the CDN catching up after a release.
ok=""
for try in 1 2 3 4 5; do
    if "$VENV/bin/pip" install -q --no-cache-dir --index-url https://test.pypi.org/simple/ \
        --extra-index-url https://pypi.org/simple/ "macon-testbed==$VERSION" </dev/null; then
        ok=1
        break
    fi
    [ "$try" -lt 5 ] && say "      not found yet (TestPyPI updates its index for a few minutes after a release); retry $try/4 in 30 s"
    [ "$try" -lt 5 ] && sleep 30
done
[ -n "$ok" ] || die "macon-testbed==$VERSION not found on TestPyPI"
say "      $("$VENV/bin/macon" --version)"

say "[3/3] macon setup: Docker, compose, k3d, kubectl, buildx"
"$VENV/bin/macon" setup --yes </dev/null || die "macon setup failed (above); fix it and run: $VENV/bin/macon setup"

say ""
say "next, in every new terminal: source $VENV/bin/activate"
say "then: macon init ~/macon-ws && cd ~/macon-ws && macon doctor"
}

main "$@"
