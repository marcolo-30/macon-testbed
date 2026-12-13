#!/usr/bin/env bash
# Install the macon CLI on a fresh Linux machine (docs/paper-suite.md, section 2).
#
#   curl -fsSL https://raw.githubusercontent.com/marcolo-30/macon-testbed/main/scripts/install.sh | bash
#
# 1. checks Python >= 3.10 and that it can create a venv; if not, installs the
#    matching python3.X-venv package with apt (asks for your sudo password);
# 2. creates the venv (default ~/macon-venv) and installs macon-testbed from TestPyPI;
# 3. installs the pinned k3d, kubectl and docker buildx (`macon tools install`, no sudo).
# Docker itself is not installed here (docs/paper-suite.md, section 1).
#
# Environment: MACON_VERSION (default below), MACON_VENV (default ~/macon-venv),
# PYTHON (default python3).
set -euo pipefail

# Everything in main(), called on the last line: with `curl | bash`, bash only runs
# it once the whole script has been read (a command reading stdin cannot eat it).
main() {
VERSION="${MACON_VERSION:-0.10.3}"
VENV="${MACON_VENV:-$HOME/macon-venv}"
PY="${PYTHON:-python3}"

say() { printf '%s\n' "$*"; }
die() { printf 'ABORTED: %s\n' "$*" >&2; exit 1; }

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
    SUDO=""
    [ "$(id -u)" -eq 0 ] || SUDO="sudo"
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
}

main "$@"
