# Two commands to see everything: `make test` and `make demo`.
#
# PYTHON points at the interpreter that has the deps installed. The default
# assumes the shared venv one level up (../projects/.venv); override it if your
# environment differs, e.g.  make test PYTHON=python3
PYTHON ?= ../projects/.venv/bin/python
ARBITER ?= ../projects/.venv/bin/arbiter

.PHONY: install test demo compile clean

install:
	$(PYTHON) -m pip install .

test:
	$(PYTHON) -m pytest -q

demo:
	ARBITER="$(ARBITER)" ./scripts/demo.sh

compile:
	$(ARBITER) --kb src/arbiter/data/knowledge.arb compile

clean:
	find . -type d -name __pycache__ -prune -exec rm -rf {} +
	rm -rf .pytest_cache build *.egg-info src/*.egg-info
