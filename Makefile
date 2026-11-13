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
