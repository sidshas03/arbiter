VENV   := .venv
PY     := $(VENV)/bin/python
PIP    := $(VENV)/bin/pip
PYTEST := $(VENV)/bin/pytest

.PHONY: setup test lint typecheck serve clean docker-build docker-up docker-down

setup: $(VENV)/bin/activate

$(VENV)/bin/activate: pyproject.toml
	python3 -m venv $(VENV)
	$(PIP) install -e '.[dev,web]'
	@touch $@

test: setup
	$(PYTEST) -q

lint: setup
	$(PY) -m ruff check src/ tests/

typecheck: setup
	$(PY) -m mypy src/arbiter/core/

serve: setup
	$(PY) -m arbiter.core.cli serve

clean:
	find . -type d -name __pycache__ -prune -exec rm -rf {} +
	rm -rf .pytest_cache build dist *.egg-info src/*.egg-info

docker-build:
	docker build -t arbiter:latest .

docker-up:
	docker compose up -d --build

docker-down:
	docker compose down
