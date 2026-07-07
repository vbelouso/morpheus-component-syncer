CONTAINER_ENGINE ?= $(shell which podman >/dev/null 2>&1 && echo podman || echo docker)

# Image settings
IMAGE_NAME ?= exploitiq-component-syncer
IMAGE_TAG ?= latest
IMAGE_REGISTRY ?= quay.io/ecosystem-appeng

# Full image reference
IMAGE := $(IMAGE_REGISTRY)/$(IMAGE_NAME):$(IMAGE_TAG)

.DEFAULT_GOAL := help

.PHONY: build push clean test test-integration test-s3 lint format format-check help

lint: ## Run ruff linter
	uv run --with ruff ruff check src/ trigger.py

format: ## Run ruff formatter
	uv run --with ruff ruff format src/ trigger.py

test: ## Run unit tests
	cd src && uv run python -m pytest tests/ -m "not integration and not s3" -v

test-integration: ## Run MinIO integration tests (requires Docker)
	GIT_LFS_SKIP_SMUDGE=1 uv pip install -e ".[test]" -q
	cd src && uv run python -m pytest tests/ -m integration -v

test-s3: ## Run AWS S3 integration tests (requires S3_TEST_BUCKET env var)
	GIT_LFS_SKIP_SMUDGE=1 uv pip install -e ".[test]" -q
	cd src && uv run python -m pytest tests/ -m s3 -v

build: ## Build the container image
	$(CONTAINER_ENGINE) build -t $(IMAGE) .

push: ## Push the container image to registry
	$(CONTAINER_ENGINE) push $(IMAGE)

clean: ## Remove local container image
	$(CONTAINER_ENGINE) rmi $(IMAGE) || true

help: ## Display this help message
	@echo "Container engine: $(CONTAINER_ENGINE)"
	@echo "Image: $(IMAGE)"
	@echo ""
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | sort | awk 'BEGIN {FS = ":.*?## "}; {printf "\t\033[1;36m%-20s\033[0m %s\n", $$1, $$2}'
