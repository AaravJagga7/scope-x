SHELL := /bin/bash
VENV ?= .venv
PYTHON := $(shell if [ -f $(VENV)/bin/python ]; then echo $(VENV)/bin/python; else echo python3; fi)
RUFF := $(shell if [ -f $(VENV)/bin/ruff ]; then echo $(VENV)/bin/ruff; else echo ruff; fi)
PYTEST := $(shell if [ -f $(VENV)/bin/pytest ]; then echo $(VENV)/bin/pytest; else echo pytest; fi)

.PHONY: all up down test lint e2e setup clean store reset-data scale status livelab-control livelab-load livelab-load-cleanup livelab-prometheus livelab-monitor grafana livelab-up livelab-down livelab-restart livelab-status shoppers shoppers-stop myntra-up myntra-down alerts

all: lint test

setup:
	@if [ ! -d "$(VENV)" ]; then \
		echo "Creating virtual environment..."; \
		python3.11 -m venv $(VENV) || python3 -m venv $(VENV); \
	fi
	@$(PYTHON) -m pip install --upgrade pip
	@$(PYTHON) -m pip install -e ".[dev]" || $(PYTHON) -m pip install ruff pytest httpx

up:
	@$(PYTHON) scripts/flutterzon_runner.py up --replicas $${REPLICAS:-1}

down:
	@$(PYTHON) scripts/flutterzon_runner.py down

reset-data:
	@$(PYTHON) scripts/flutterzon_runner.py reset-data

scale:
	@$(PYTHON) scripts/flutterzon_runner.py scale --replicas $${REPLICAS:-3}

status:
	@$(PYTHON) scripts/flutterzon_runner.py status

# Whole Live Lab stack in one command (control, Flutterzon, load, Prometheus, monitor, Lab, website).
livelab-up:
	@$(PYTHON) scripts/livelab_stack.py up --replicas $${REPLICAS:-3} --open
livelab-down:
	@$(PYTHON) scripts/livelab_stack.py down
livelab-restart:
	@$(PYTHON) scripts/livelab_stack.py restart --replicas $${REPLICAS:-3} --open
livelab-status:
	@$(PYTHON) scripts/livelab_stack.py status

# Live Lab control API (Task F4) on :8090. Creates .livelab/admin_token on first run.
livelab-control:
	@$(PYTHON) -m livelab.control --port $${CONTROL_PORT:-8090}

# Flutterzon load generator (Task F5) on :8092. Ceiling: LIVELAB_LOAD_MAX_RPS (default 300).
livelab-load:
	@$(PYTHON) -m livelab.load --port $${LOAD_PORT:-8092}

# Local Prometheus (Task F6, no Docker; `brew install prometheus`) on :9091, scraping every 5 s.
livelab-prometheus:
	@$(PYTHON) -m livelab.monitor.targets >/dev/null
	@prometheus --config.file=livelab/monitor/prometheus.local.yml --web.listen-address=127.0.0.1:9091 \
		--storage.tsdb.path=data/livelab/prometheus --storage.tsdb.retention.time=2d --web.enable-lifecycle

# Live Lab monitor (Task F6) on :8093: /api/snapshot, /api/history, /stream (SSE).
livelab-monitor:
	@$(PYTHON) -m livelab.monitor --port $${MONITOR_PORT:-8093}

# Grafana (brew install grafana) on :3001, pre-provisioned with the SCOPE-X Prometheus
# datasource and the two-site dashboard. Login admin / admin, then pick the service.
grafana:
	@mkdir -p .livelab/grafana
	@GF_PATHS_PROVISIONING=$(PWD)/infra/grafana/local/provisioning GF_PATHS_DATA=$(PWD)/.livelab/grafana \
	 GF_SERVER_HTTP_PORT=$${GRAFANA_PORT:-3001} GF_LOG_LEVEL=error \
	 grafana server --homepath "$$(brew --prefix grafana)/share/grafana"

# Myntra clone — second monitored website (scripts/myntra_runner.py).
myntra-up:
	@$(PYTHON) scripts/myntra_runner.py up --replicas $${REPLICAS:-2}
myntra-down:
	@$(PYTHON) scripts/myntra_runner.py down

# Email alerts when the live logs show a problem (settings: .livelab/mail.json).
alerts:
	@$(PYTHON) -m scopex.logintel.alerter

# Visible automated-shopper windows for the flash-sale demo (opens Chrome windows).
shoppers:
	@$(PYTHON) scripts/visible_shoppers.py up --count $${COUNT:-6} $${API_LOAD:+--api-load}
shoppers-stop:
	@$(PYTHON) scripts/visible_shoppers.py down

# Remove every load-test user, product and order from the Flutterzon database.
livelab-load-cleanup:
	@node livelab/load/testdata.js cleanup

lint:
	@echo "Running linting checks..."
	@if command -v $(RUFF) >/dev/null 2>&1 || [ -x "$(RUFF)" ]; then \
		$(RUFF) check . && $(RUFF) format --check .; \
	else \
		echo "ruff not found, running basic syntax validation..."; \
		$(PYTHON) -m compileall scopex tests services; \
	fi

test:
	@echo "Running test suite..."
	@if command -v $(PYTEST) >/dev/null 2>&1 || [ -x "$(PYTEST)" ]; then \
		$(PYTEST); \
	else \
		$(PYTHON) -m unittest discover -s tests; \
	fi

e2e:
	@echo "Running end-to-end checkout test..."
	@./scripts/e2e_checkout.sh

store:
	@echo "Starting Bazaaro storefront + Constraint Lab on http://127.0.0.1:8010 ..."
	@$(PYTHON) -m storefront --port 8010

clean:
	@rm -rf .pytest_cache .ruff_cache build dist *.egg-info scopex_dev.db .services.pid .storefront
	@find . -type d -name __pycache__ -exec rm -rf {} + 2>/dev/null || true
