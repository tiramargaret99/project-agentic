SHELL := /bin/bash
API_REPLICAS ?= 3
WORKER_REPLICAS ?= 1

.PHONY: up down test lint e1 clean logs

up:
	docker compose build
	docker compose up -d --scale api=$(API_REPLICAS) --scale worker=$(WORKER_REPLICAS)
	# nginx resolves upstream 'api' at startup; restart so it sees all replicas
	docker compose restart nginx
	@echo "Waiting for services to be healthy..."
	@for i in $$(seq 1 30); do \
		if curl -sf http://localhost/healthz >/dev/null 2>&1; then echo "stack ready"; exit 0; fi; \
		sleep 2; \
	done; \
	echo "stack did not become healthy in time"; docker compose ps; exit 1

down:
	docker compose down -v --remove-orphans

test:
	python -m pytest -q

lint:
	python -m ruff check .

e1:
	python experiments/e1.py

clean:
	docker compose down -v --remove-orphans || true
	rm -rf .pytest_cache .ruff_cache __pycache__ app/__pycache__ worker/__pycache__ tests/__pycache__

logs:
	docker compose logs --tail=100
