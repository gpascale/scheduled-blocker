PYTHON := .venv/bin/python
PIP := .venv/bin/pip

.PHONY: venv install test lint clean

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
