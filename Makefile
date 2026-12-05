# Same commands as .github/workflows/ci.yml.

.PHONY: install lint format format-check typecheck test check wheel

install:
	python -m pip install -e ".[dev]"

lint:
	ruff check .

format:
	ruff format .

format-check:
	ruff format --check .

typecheck:
	mypy

test:
	python -m pytest -q --cov=flaketriage --cov-report=term-missing

check: lint format-check typecheck test

wheel:
	set -eu; \
	rm -rf /tmp/dist /tmp/fresh; \
	python -m pip install -U pip; \
	python -m pip wheel . -w /tmp/dist --no-deps; \
	python -c 'import glob, sys, zipfile; whl = glob.glob("/tmp/dist/*.whl")[0]; names = zipfile.ZipFile(whl).namelist(); missing = [resource for resource in ("causes.json", "classify.txt") if not any(name.endswith("resources/" + resource) for name in names)]; sys.exit("wheel is missing " + missing[0]) if missing else print(whl)'; \
	python -m venv /tmp/fresh; \
	/tmp/fresh/bin/pip install /tmp/dist/*.whl; \
	work=$$(mktemp -d); \
	cd "$$work"; \
	/tmp/fresh/bin/flaketriage --version; \
	/tmp/fresh/bin/flaketriage --help >/dev/null; \
	/tmp/fresh/bin/flaketriage --data-dir "$$PWD" report --no-issues; \
	found=$$(find /tmp/fresh -name corpus.json -print); \
	if [ -n "$$found" ]; then \
		echo "corpus written inside the virtualenv" >&2; \
		exit 1; \
	fi
