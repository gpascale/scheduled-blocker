PYTHON := .venv/bin/python
PIP := .venv/bin/pip
SUDO ?= sudo

.PHONY: venv install test lint clean deploy-install deploy-update deploy-verify deploy-logs

venv:
	python3 -m venv .venv

install: venv
	$(PIP) install --upgrade pip && \
	$(PIP) install -r requirements.txt

test:
	$(PYTHON) -m pytest tests

lint:
	$(PIP) install ruff
	$(PYTHON) -m ruff check ml

clean:
	find . -type d -name '__pycache__' -exec rm -r {} +
	rm -rf .venv *.egg-info dist

deploy-install:
	$(SUDO) bash scripts/install.sh

deploy-update:
	$(SUDO) bash scripts/update.sh

deploy-verify:
	$(SUDO) bash scripts/verify.sh

deploy-logs:
	$(SUDO) docker compose -f /opt/dns-block-scheduler/deploy/docker-compose.yaml logs -f dns-block-scheduler
