PYTHON ?= 3.12
CHECK_ENV ?= .checks
BIN := $(CHECK_ENV)/bin

.PHONY: check setup lint typecheck test build

check: lint typecheck test build

setup:
	test -x "$(BIN)/python" || uv venv --python $(PYTHON) "$(CHECK_ENV)"
	uv pip install --python "$(BIN)/python" --require-hashes --only-binary :all: -r requirements-dev.txt

lint: setup
	"$(BIN)/ruff" check src tests tools
	"$(BIN)/ruff" format --check src tests tools

typecheck: setup
	"$(BIN)/mypy" src/roplu

test: setup
	PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 PYTHONPATH=src:. "$(BIN)/python" -m pytest -q -rs tests

build:
	uv build --offline --python $(PYTHON)
