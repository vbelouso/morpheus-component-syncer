CONTAINER_ENGINE ?= $(shell which podman >/dev/null 2>&1 && echo podman || echo docker)

# Image settings
IMAGE_NAME ?= exploitiq-component-syncer
IMAGE_TAG ?= latest
IMAGE_REGISTRY ?= quay.io/vbelouso

# Full image reference
IMAGE := $(IMAGE_REGISTRY)/$(IMAGE_NAME):$(IMAGE_TAG)

.DEFAULT_GOAL := help

.PHONY: build push clean test help

test: ## Run the test suite
	cd src && python -m pytest tests/ -v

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
