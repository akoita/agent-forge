.PHONY: setup build-sandbox build-sandbox-node build-sandbox-go build-sandbox-rust build-sandbox-jvm build-sandbox-full build-sandbox-universal test test-unit test-integration test-e2e eval lint format quality docs-check check run clean update-prices

update-prices:             ## Refresh vendored model pricing from LiteLLM
	python scripts/update_prices.py

setup:                     ## Install dependencies
	pip install -e ".[dev,service,gcs,redis]" -e "packages/agent-forge-cloud[gcs,redis]"

# Label each bundled image with its Dockerfile SHA-256, so a stale image is detected (ADR-040).
dockerfile_label = --label org.agent-forge.dockerfile-sha256=$$(python3 -c "import hashlib,sys; print(hashlib.sha256(open(sys.argv[1], 'rb').read()).hexdigest())" $(1))

build-sandbox:             ## Build the sandbox Docker image
	docker build -t agent-forge-sandbox:latest $(call dockerfile_label,agent_forge/sandbox/Dockerfile) -f agent_forge/sandbox/Dockerfile agent_forge/sandbox

build-sandbox-node:        ## Build the Node-focused sandbox image
	docker build -t agent-forge-sandbox:node $(call dockerfile_label,agent_forge/sandbox/Dockerfile.node) -f agent_forge/sandbox/Dockerfile.node agent_forge/sandbox

build-sandbox-go:          ## Build the Go-focused sandbox image
	docker build -t agent-forge-sandbox:go $(call dockerfile_label,agent_forge/sandbox/Dockerfile.go) -f agent_forge/sandbox/Dockerfile.go agent_forge/sandbox

build-sandbox-rust:        ## Build the Rust-focused sandbox image
	docker build -t agent-forge-sandbox:rust $(call dockerfile_label,agent_forge/sandbox/Dockerfile.rust) -f agent_forge/sandbox/Dockerfile.rust agent_forge/sandbox

build-sandbox-jvm:         ## Build the JVM-focused sandbox image
	docker build -t agent-forge-sandbox:jvm $(call dockerfile_label,agent_forge/sandbox/Dockerfile.jvm) -f agent_forge/sandbox/Dockerfile.jvm agent_forge/sandbox

build-sandbox-full:        ## Build the full Python+Node sandbox image
	docker build -t agent-forge-sandbox:full $(call dockerfile_label,agent_forge/sandbox/Dockerfile.full) -f agent_forge/sandbox/Dockerfile.full agent_forge/sandbox

build-sandbox-universal:   ## Build the universal mise-based sandbox image
	docker build -t agent-forge-sandbox:universal $(call dockerfile_label,agent_forge/sandbox/Dockerfile.universal) -f agent_forge/sandbox/Dockerfile.universal agent_forge/sandbox

test:                      ## Run all tests (excludes integration + e2e)
	pytest --cov=agent_forge --cov-report=term-missing -m "not integration and not e2e"

COVERAGE_FLOOR ?= 86

# Seconds one unit test may run. A test that hangs then fails with its stack
# and the run goes on, so a hang cannot block CI or a release.
TEST_TIMEOUT ?= 300

test-unit:                 ## Run unit tests with the coverage floor and a time limit per test
	python -m pytest tests/unit tests/cloud $(wildcard plugins/*/tests) -v --timeout=$(TEST_TIMEOUT) --cov=agent_forge --cov=agent_forge_cloud --cov-report=term:skip-covered --cov-fail-under=$(COVERAGE_FLOOR)

test-integration:          ## Run integration tests (requires Docker)
	pytest tests/integration -v

test-e2e:                  ## Run e2e tests (requires GEMINI_API_KEY + Docker)
	pytest tests/e2e -v -m e2e

eval:                      ## Run the deterministic fix evaluation and scored smoke gate
	pytest tests/eval -v
	python -m agent_forge.eval --suite smoke --report-dir .eval-artifacts --assert-gates

lint:                      ## Run linters
	ruff check agent_forge packages tests
	mypy agent_forge packages/agent-forge-cloud/agent_forge_cloud

format:                    ## Auto-format code
	ruff format agent_forge packages tests

quality:                   ## Run code quality checks (dead code + maintainability)
	vulture agent_forge/ packages/agent-forge-cloud/agent_forge_cloud/ vulture_whitelist.py --min-confidence 80
	radon cc agent_forge/ packages/agent-forge-cloud/agent_forge_cloud/ -n C -s
	radon mi agent_forge/ packages/agent-forge-cloud/agent_forge_cloud/ -n B -s

docs-check:                ## Check documentation links, feature catalog, engineering guides, and README length
	python3 scripts/docs_check.py
	python3 scripts/check_readme.py

check:                     ## Run full local quality gate (lint, boundaries, module size, release, docs, unit tests)
	$(MAKE) lint
	python3 scripts/check_boundaries.py
	python3 scripts/check_module_size.py
	python3 scripts/check_release.py
	python3 scripts/docs_check.py
	python3 scripts/check_readme.py
	python3 scripts/check_user_guide.py
	$(MAKE) test-unit

run:                       ## Run a demo task
	python -m agent_forge.cli run --task "Add input validation" --repo ./tests/fixtures/sample_repo

clean:                     ## Clean up containers and build artifacts
	docker rm -f $$(docker ps -aq --filter "ancestor=agent-forge-sandbox") 2>/dev/null || true
	rm -rf .pytest_cache htmlcov .mypy_cache dist *.egg-info
