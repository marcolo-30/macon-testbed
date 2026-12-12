-include .env

# Node counts (override on the command line: make stack-up FOG=2 EDGE_PER_FOG=2 CLOUD=1)
# or persist them in local.mk (git-ignored), e.g.:  EDGE_PER_FOG := 2
-include local.mk
EDGE_PER_FOG ?= 1
FOG ?= 1
CLOUD ?= 1
RAM_BUDGET_MB ?= 9000
export TF_VAR_edges_per_fog := $(EDGE_PER_FOG)
export TF_VAR_fog_count := $(FOG)
export TF_VAR_cloud_count := $(CLOUD)
export TF_VAR_ram_budget_mb := $(RAM_BUDGET_MB)
export

.DEFAULT_GOAL := help

.PHONY: help

help:          ## List the commands (default when running plain `make`)
	@awk 'BEGIN {FS = ":.*## "} /^##@/ {printf "\n\033[1m%s\033[0m\n", substr($$0, 5); next} /^[a-zA-Z0-9_-]+:.*## / {printf "  \033[36m%-20s\033[0m %s\n", $$1, $$2}' Makefile
	@echo
	@echo "Topology: FOG=$(FOG) EDGE_PER_FOG=$(EDGE_PER_FOG) CLOUD=$(CLOUD) (override on the command line or in local.mk)"

.PHONY: preflight up down nuke cluster-up cluster-down bootstrap agent agent-up agent-logs agent-stop backup snapshot
.PHONY: mas-prepare mas-up mas-logs mas-stop mas-clean

##@ Layers: management plane, cluster
preflight:     ## Verify prerequisites
	./scripts/preflight.sh

up: preflight  ## Management plane
	docker compose up -d
	$(MAKE) bootstrap

down:          ## Stop containers, KEEP volumes
	docker compose --profile agent --profile mas down

nuke:          ## Delete EVERYTHING including volumes (asks for confirmation)
	@read -p "This deletes volumes (metrics, XMPP users). Type 'yes': " a; [ "$$a" = "yes" ] && docker compose --profile agent --profile mas down -v

cluster-up: preflight  ## Plane under test (Terraform + k3d)
	terraform -chdir=infra init -input=false
	terraform -chdir=infra apply -auto-approve -input=false
	@echo "Kubeconfig: infra/.generated/kubeconfig-continuum.yaml"

cluster-down:  ## Destroy the plane under test
	terraform -chdir=infra destroy -auto-approve -input=false

bootstrap:     ## Create XMPP accounts (idempotent)
	./scripts/bootstrap.sh

##@ MACON agent in docker compose (v0.4 setup; scenarios run agents as pods: see Scenarios)
agent: agent-up

agent-up:      ## Build and start the MACON agent (needs make apps-up: it writes the agent kubeconfig)
	@[ -f workloads/.generated/kubeconfig-macon-agent.yaml ] || { echo "No agent kubeconfig: run 'make apps-up'"; exit 1; }
	docker compose --profile agent up -d --build agent

agent-logs:    ## Follow the agent log (Ctrl+C stops the log, not the agent)
	docker compose logs -f --tail=50 agent

agent-stop:    ## Stop the agent (the rest of the stack keeps running)
	docker compose --profile agent stop agent

##@ MAS in docker compose (v0.6 setup: sites hosp-a, hosp-b; needs both sites deployed)
mas-prepare:   ## RBAC, kubeconfigs, XMPP accounts and policy-a/b.conf: make mas-prepare [POLICY=legacy/qos_threshold] [PARAMS='{...}']
	./scripts/mas-agents.sh

mas-up: mas-prepare  ## Start agent-a and agent-b: make mas-up [RUN=mas001] (events in results/<RUN>-a, -b)
	@RUN_ID=$${RUN:-mas-$$(date -u +%Y%m%d-%H%M%S)}; echo "RUN_ID=$$RUN_ID"; \
	RUN_ID=$$RUN_ID docker compose --profile mas up -d --build --force-recreate agent-a agent-b agent-cloud

mas-logs:      ## Follow both MAS agent logs (Ctrl+C stops the log, not the agents)
	docker compose --profile mas logs -f --tail=50 agent-a agent-b agent-cloud

mas-stop:      ## Stop agent-a and agent-b
	docker compose --profile mas stop agent-a agent-b agent-cloud

mas-clean: mas-stop  ## Stop the MAS agents and remove their RBAC, kubeconfigs and policy-a/b.conf
	./scripts/mas-agents.sh delete

##@ Data
backup:        ## Back up the management volumes
	./scripts/backup.sh

snapshot:      ## Prometheus snapshot for an experiment: make snapshot RUN=exp001
	./scripts/snapshot.sh $(RUN)

.PHONY: apps-up apps-down load-run load-stop load-profiles

##@ Applications and load
apps-up:       ## Deploy the QoS app (needs the cluster)
	@k3d cluster list continuum >/dev/null 2>&1 || { echo "Cluster 'continuum' not found: run 'make cluster-up' first"; exit 1; }
	@KUBECONFIG=infra/.generated/kubeconfig-continuum.yaml kubectl wait --for=condition=Ready nodes --all --timeout=120s
	terraform -chdir=workloads init -input=false
	terraform -chdir=workloads apply -auto-approve -input=false

apps-down:     ## Remove the applications (the cluster stays)
	terraform -chdir=workloads destroy -auto-approve -input=false

load-run:      ## k6 load from a profile: make load-run PROFILE=mixed SEED=3 [RUN=exp001] (default: ramp, seed 1)
	@./scripts/load-run.sh

load-stop:     ## Stop a running load
	@KUBECONFIG=infra/.generated/kubeconfig-continuum.yaml kubectl -n apps delete job k6-load --ignore-not-found

load-profiles: ## List load profiles
	@for f in loadgen/profiles/*.json; do printf '%-8s %s\n' "$$(basename $$f .json)" "$$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["description"])' $$f)"; done

.PHONY: stack-up stack-down stack-nuke status

##@ Whole stack
stack-up:      ## Create everything from scratch: management -> cluster -> apps
	$(MAKE) up
	$(MAKE) cluster-up
	$(MAKE) apps-up
	@$(MAKE) status

stack-down:    ## Stop everything in reverse order, KEEP the management data (volumes)
	-$(MAKE) load-stop
	$(MAKE) cluster-down
	$(MAKE) down

stack-nuke:    ## Delete EVERYTHING, volumes included (asks for confirmation)
	@read -p "This deletes the cluster AND the volumes (metrics, XMPP users). Type 'yes': " a; [ "$$a" = "yes" ]
	-$(MAKE) load-stop
	$(MAKE) cluster-down
	docker compose --profile agent --profile mas down -v

status:        ## State of the three layers
	@echo "--- management plane"
	@docker compose ps --format 'table {{.Name}}\t{{.Status}}'
	@printf 'prometheus: '; curl -s localhost:9090/-/ready || echo 'not reachable'
	@echo "--- plane under test"
	@KUBECONFIG=infra/.generated/kubeconfig-continuum.yaml kubectl get nodes -L continuum/name 2>/dev/null || echo 'no cluster'
	@KUBECONFIG=infra/.generated/kubeconfig-continuum.yaml kubectl -n observability get pods 2>/dev/null || true
	@echo "--- applications"
	@KUBECONFIG=infra/.generated/kubeconfig-continuum.yaml kubectl -n apps get pods 2>/dev/null || echo 'no applications'

.PHONY: show-config cluster-plan

##@ Inspect (apply nothing)
show-config:   ## Effective node configuration
	@echo "EDGE_PER_FOG=$(EDGE_PER_FOG) FOG=$(FOG) CLOUD=$(CLOUD) RAM_BUDGET_MB=$(RAM_BUDGET_MB)"
	@echo "workers: $$(( $(FOG) * $(EDGE_PER_FOG) + $(FOG) + $(CLOUD) ))"

cluster-plan:  ## Preview what cluster-up would change (applies nothing)
	@terraform -chdir=infra init -input=false >/dev/null
	@terraform -chdir=infra plan -no-color 2>&1 | grep -E "must be replaced|will be created|will be destroyed|Plan:|No changes|Error|ceilings" || true

.PHONY: topology

topology:      ## Preview the nodes and links that cluster-up would create (applies nothing)
	@terraform -chdir=infra init -input=false >/dev/null
	@terraform -chdir=infra plan -no-color 2>&1 | grep -E '<->|\((edge|fog|cloud)|Error|ceilings' || true

.PHONY: scenario-check scenario-topology scenario-up scenario-run scenario-down

##@ Scenarios (one YAML file: topology, domains, apps, agents, arms; docs/scenario.md)
scenario-check:
	@[ -n "$(SCENARIO)" ] || { echo "Set SCENARIO=scenarios/<name>.yaml"; exit 2; }

scenario-topology: scenario-check  ## Preview nodes, domains, links, RAM: make scenario-topology SCENARIO=scenarios/example.yaml
	@python3 -m macon topology $(SCENARIO)

scenario-up: scenario-check  ## Cluster (only if it differs; ARGS=--yes to change it) + apps + agents
	python3 -m macon up $(SCENARIO) $(ARGS)

scenario-run: scenario-check  ## Every arm x seed -> results/<scenario>-<arm>-s<seed>/ [ARGS=--allow-dirty]
	python3 -m macon run $(SCENARIO) $(ARGS)

scenario-down: scenario-check  ## Remove the scenario's agents and apps (ARGS='--cluster --yes' also destroys the cluster)
	python3 -m macon down $(SCENARIO) $(ARGS)

.PHONY: verify

verify:        ## Check the three layers (pass the same EDGE/FOG/CLOUD used to create them)
	@FOG=$(FOG) EDGE_PER_FOG=$(EDGE_PER_FOG) CLOUD=$(CLOUD) ./scripts/verify.sh

.PHONY: netem-reapply
netem-reapply: ## Re-apply the per-link latency (lost when Docker or the host restarts); applies only if the plan touches netem alone
	@./scripts/netem-reapply.sh

.PHONY: experiment experiments-table experiment-prepare experiment-collect experiment-summary plot compare

##@ Experiments with make (v0.4-v0.5 setups; scenarios use macon run / macon report)
experiment:    ## Full runs: make experiment RUN=cmp POLICY=legacy/threshold PARAMS='{...}' PROFILE=onoff SEEDS="1 2 3" [REPEAT=2]
	@./scripts/experiment-run.sh

experiments-table:  ## All runs -> results/summary.csv, mean +- sd per policy and profile
	@./scripts/experiments-table.py

experiment-prepare:  ## Stage 1: known state + agent with POLICY: make experiment-prepare RUN=exp001 POLICY=legacy/threshold PARAMS='{...}'
	@./scripts/experiment-prepare.sh

experiment-collect:  ## Stage 3: manifest + Prometheus series of the run window: make experiment-collect RUN=exp001 [POST_S=60]
	@./scripts/experiment-collect.py

experiment-summary:  ## Stage 4: derived metrics and cost J -> summary.json: make experiment-summary RUN=exp001
	@./scripts/experiment-summary.py

plot:          ## QoS-over-time figure of a run -> results/<RUN>/qos.png + qos.pdf: make plot RUN=exp001
	@docker build -q -t macon-plot tools/plot >/dev/null
	@docker run --rm --user $$(id -u):$$(id -g) -e RUN=$(RUN) -v $(CURDIR):/work macon-plot python scripts/plot-run.py

compare:       ## Paired comparison of two experiments (same seeds) -> results/compare-<A>-vs-<B>/: make compare A=c2-passive B=c2-thr-parent
	@docker build -q -t macon-plot tools/plot >/dev/null
	@docker run --rm --user $$(id -u):$$(id -g) -e A=$(A) -e B=$(B) -e SEED=$(SEED) -v $(CURDIR):/work macon-plot python scripts/compare-runs.py

.PHONY: ml-dataset ml-train ml-test ml-simulate ml-placement

##@ Proactive policy (v0.7): breach predictor (per application: name the runs, metrics and component)
ML_H ?= 30
ml-dataset:    ## Dataset from saved runs -> results/ml/<ML_NAME>.csv: make ml-dataset ML_NAME=ub1-h30 ML_RUNS='e2e-ubench-none-s*' ML_METRICS=<metrics conf> ML_COMPONENT=logic [ML_H=30]
	@[ -n "$(ML_NAME)" ] && [ -n "$(ML_RUNS)" ] && [ -n "$(ML_METRICS)" ] && [ -n "$(ML_COMPONENT)" ] || { echo "set ML_NAME, ML_RUNS, ML_METRICS and ML_COMPONENT"; exit 1; }
	@python3 ml/build_dataset.py --results results --runs '$(ML_RUNS)' --metrics $(ML_METRICS) --component $(ML_COMPONENT) --horizon $(ML_H) --name $(ML_NAME)

ml-train:      ## Tree + baselines, leave-one-run-out -> ml/models/tree-<ML_NAME>.pkl/.json (pinned image): make ml-train ML_NAME=...
	@[ -n "$(ML_NAME)" ] || { echo "set ML_NAME"; exit 1; }
	@./ml/train.sh results/ml/$(ML_NAME).csv

ml-simulate:   ## Replay the policies' decisions on saved runs: make ml-simulate ML_NAME=... [ML_MODEL=ml/models/tree-<ML_NAME>.pkl] [ML_POLICIES=all]
	@[ -n "$(ML_NAME)" ] || { echo "set ML_NAME"; exit 1; }
	@./ml/train.sh --simulate results/ml/$(ML_NAME).csv --model $(or $(ML_MODEL),ml/models/tree-$(ML_NAME).pkl) --policies $(or $(ML_POLICIES),passive)

ml-placement:  ## Calibrate the cost-based return home (placement replay, w_res x horizon grid): make ml-placement ML_NAME=... [ML_MODEL=...]
	@[ -n "$(ML_NAME)" ] || { echo "set ML_NAME"; exit 1; }
	@./ml/train.sh --placement results/ml/$(ML_NAME).csv --model $(or $(ML_MODEL),ml/models/tree-$(ML_NAME).pkl)

ml-test:       ## Unit tests: features, tree evaluator, proactive policies (in the agent image)
	@docker run --rm --network none --user $$(id -u):$$(id -g) -v $(CURDIR):/repo:ro -w /repo/agent --entrypoint python macon-agent:latest -m unittest tests.test_predict
