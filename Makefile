PYTHON ?= python3
BASE ?= HEAD~1
HEAD_REF ?= HEAD
OUTPUT ?= local-review.md

.PHONY: help setup test local-fixture local-review

help:
	@echo "make setup                         Create .venv, install dependencies, and create .env"
	@echo "make test                          Run the test suite"
	@echo "make local-fixture BASE=HEAD~1     Run locally without calling the AI endpoint"
	@echo "make local-review BASE=main        Run a real local review using .env"
	@echo "Optional: HEAD_REF=<ref> OUTPUT=<path>"

setup:
	@PYTHON="$(PYTHON)" bash scripts/setup-local.sh

test:
	@.venv/bin/python -m pytest -q

local-fixture:
	@.venv/bin/ai-reviewer-local \
		--base "$(BASE)" \
		--head "$(HEAD_REF)" \
		--response-file evaluations/local-response.example.json \
		--output "$(OUTPUT)"
	@echo "Created $(OUTPUT)"

local-review:
	@test -f .env || { echo ".env is missing; run 'make setup' first" >&2; exit 1; }
	@set -a; . ./.env; set +a; \
		.venv/bin/ai-reviewer-local \
		--base "$(BASE)" \
		--head "$(HEAD_REF)" \
		--output "$(OUTPUT)"
	@echo "Created $(OUTPUT)"
