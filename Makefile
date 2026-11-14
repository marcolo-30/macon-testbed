-include .env
export

.PHONY: preflight up down nuke cluster-up cluster-down bootstrap agent backup snapshot

preflight:     ## Verify prerequisites
	./scripts/preflight.sh

up: preflight  ## Management plane
	docker compose up -d
	$(MAKE) bootstrap

down:          ## Stop containers, KEEP volumes
	docker compose down

nuke:          ## Delete EVERYTHING including volumes (asks for confirmation)
	@read -p "This deletes volumes (metrics, XMPP users). Type 'yes': " a; [ "$$a" = "yes" ] && docker compose down -v

cluster-up: preflight  ## Plane under test (Terraform + k3d)
	terraform -chdir=infra init -input=false
	terraform -chdir=infra apply -auto-approve -input=false
	@echo "Kubeconfig: infra/.generated/kubeconfig-continuum.yaml"

cluster-down:  ## Destroy the plane under test
	terraform -chdir=infra destroy -auto-approve -input=false

bootstrap:     ## Create XMPP accounts (idempotent)
	./scripts/bootstrap.sh

agent:
	docker compose --profile agent up -d --build agent

backup:
	./scripts/backup.sh

snapshot:      ## Prometheus snapshot for an experiment: make snapshot RUN=exp001
	./scripts/snapshot.sh $(RUN)

.PHONY: apps-up apps-down load-run load-stop

apps-up:       ## Deploy the QoS app and the load-generator script (needs the cluster)
	@k3d cluster list continuum >/dev/null 2>&1 || { echo "Cluster 'continuum' not found: run 'make cluster-up' first"; exit 1; }
	terraform -chdir=workloads init -input=false
	terraform -chdir=workloads apply -auto-approve -input=false

apps-down:     ## Remove the applications (the cluster stays)
	terraform -chdir=workloads destroy -auto-approve -input=false

load-run:      ## Run the k6 ramp against the QoS app (~2.5 min)
	@KUBECONFIG=infra/.generated/kubeconfig-continuum.yaml kubectl -n apps delete job k6-ramp --ignore-not-found
	@KUBECONFIG=infra/.generated/kubeconfig-continuum.yaml kubectl apply -f k8s/apps/k6-job.yaml
	@until [ -n "$$(KUBECONFIG=infra/.generated/kubeconfig-continuum.yaml kubectl -n apps get pods -l job-name=k6-ramp -o name)" ]; do sleep 1; done
	@KUBECONFIG=infra/.generated/kubeconfig-continuum.yaml kubectl -n apps wait --for=condition=Ready pod -l job-name=k6-ramp --timeout=90s
	@KUBECONFIG=infra/.generated/kubeconfig-continuum.yaml kubectl -n apps logs -f job/k6-ramp

load-stop:     ## Stop a running load ramp
	@KUBECONFIG=infra/.generated/kubeconfig-continuum.yaml kubectl -n apps delete job k6-ramp --ignore-not-found
