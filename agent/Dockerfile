FROM python:3.12-slim@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app
COPY requirements.txt requirements-ml.txt ./
RUN pip install --no-cache-dir -r requirements.txt -r requirements-ml.txt

# Code and the bundled policies. policy.conf, metrics.conf and app.conf are mounted
# (AGENT_CONFIG_DIR: the host's agent/ dir in compose, a ConfigMap in a pod) so
# they can be hot-reloaded without rebuilding. A policies/ dir inside
# AGENT_CONFIG_DIR (compose) takes precedence over the bundled one.
COPY agent.py agentconf.py backends.py cnp.py narrate.py placement_cost.py policy_lib.py predict_features.py predict_tree.py ./
COPY policies/ ./policies/

# Unprivileged by default (a pod can also run it with readOnlyRootFilesystem).
USER 1000:1000

CMD ["python", "-u", "agent.py"]
