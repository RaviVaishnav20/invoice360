.DEFAULT_GOAL := help
COMPOSE := docker compose

.PHONY: help up down reset logs shell-api shell-db test-api

help: ## List commands
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  %-12s %s\n", $$1, $$2}'

.env:
	@echo "Missing .env. Run: cp .env.example .env" && exit 1

up: .env ## Build and start every service in the background
	$(COMPOSE) up -d --build --renew-anon-volumes
	@echo "Web: http://localhost:3000   API: http://localhost:8000/health"

down: ## Stop every service (keeps data)
	$(COMPOSE) down

reset: ## Stop every service and wipe all volumes (deletes the database)
	$(COMPOSE) down --volumes --remove-orphans

logs: ## Follow logs from every service
	$(COMPOSE) logs -f --tail=100

shell-api: ## Open a shell in the api container
	$(COMPOSE) exec api bash

shell-db: ## Open psql in the db container
	$(COMPOSE) exec db sh -c 'psql -U "$$POSTGRES_USER" -d "$$POSTGRES_DB"'

test-api: ## Run API tests inside the running api container (stack must be up)
	$(COMPOSE) exec api pytest
