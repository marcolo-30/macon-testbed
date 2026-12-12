# What Persists and What Doesn't

| Data | Where | Persist | How |
|---|---|---|---|
| Configs (compose, ejabberd, otel, prometheus, k8s) | git | Yes | repo |
| Grafana dashboards | `management/grafana/dashboards/*.json` | Yes | repo (export from the UI) |
| Experiment results (agent decisions, CSV/JSONL, final metrics) | `./results/<run-id>/` | Yes, critical | bind mount + `make snapshot` |
| Published results (report, per-run data, figures) | `docs/results/<scenario>/` | Yes | repo |
| Raw metrics (TSDB) | `prometheus-data` volume | Yes | volume + snapshot per run |
| XMPP accounts | `ejabberd-db` volume | Optional | can be recreated with `make bootstrap` |
| Agent internal state | `agent-data` volume | Depends on your code | volume |
| Grafana state (users, annotations) | `grafana-data` volume | Optional | volume |
| OTel Collector | — | No (stateless) | — |
| k3d cluster / pods | — | No (ephemeral) | `make cluster-up` recreates it |

Each run must store: run-id, Git SHA, configuration used, random seed, start/end timestamps.
