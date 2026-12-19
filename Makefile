# Python 3.15 with requirements-dev.txt installed, for example:
#   uv venv --python 3.15 .venv && uv pip install --python .venv -r requirements-dev.txt
#   make check PYTHON=.venv/bin/python
PYTHON ?= python3

.PHONY: check lint test

check: lint test

lint:
	$(PYTHON) -m ruff check
	$(PYTHON) -m ruff format --check
	$(PYTHON) -m mypy
	shellcheck -x shell/shim/omarchy-system desktop-checks/*.sh

test:
	PYTHONPATH=src $(PYTHON) -W error -m unittest discover -s tests -t .
