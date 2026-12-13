FROM python:3.12-slim@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    RESULTS_DIR=/results

# Exact pins first (full freeze), then the package itself without resolving deps,
# so the image has exactly the versions of requirements*.txt.
WORKDIR /app
COPY requirements.txt requirements-ml.txt ./
RUN pip install --no-cache-dir -r requirements.txt -r requirements-ml.txt

# The macon-agent distribution (pyproject.toml): code and the bundled policies.
# policy.conf, metrics.conf and app.conf are mounted (AGENT_CONFIG_DIR: the host's
# agent/ dir in compose, a ConfigMap in a pod) so they can be hot-reloaded without
# rebuilding. A policies/ dir inside AGENT_CONFIG_DIR (compose) takes precedence
# over the bundled one. RESULTS_DIR=/results keeps the pre-package default.
COPY . /tmp/macon-agent-src
RUN pip install --no-cache-dir --no-deps /tmp/macon-agent-src && rm -rf /tmp/macon-agent-src

# Unprivileged by default (a pod can also run it with readOnlyRootFilesystem).
USER 1000:1000

ENTRYPOINT ["macon-agent"]
