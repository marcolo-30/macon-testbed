FROM python:3.12-slim@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Code only. policy.conf, metrics.conf and policies/ are mounted from the host
# (AGENT_CONFIG_DIR) so they can be hot-reloaded without rebuilding.
COPY agent.py cnp.py narrate.py predict_features.py predict_tree.py ./

CMD ["python", "-u", "agent.py"]
