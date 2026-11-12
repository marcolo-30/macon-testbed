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

cluster-up: preflight  ## Plane under test
	k3d cluster create --config k8s/k3d-config.yaml
	kubectl apply -f k8s/base/otel-agent.yaml

cluster-down:
	k3d cluster delete macon

bootstrap:     ## Create XMPP accounts (idempotent)
	./scripts/bootstrap.sh

agent:
	docker compose --profile agent up -d --build agent

backup:
	./scripts/backup.sh

snapshot:      ## Prometheus snapshot for an experiment: make snapshot RUN=exp001
	./scripts/snapshot.sh $(RUN)
