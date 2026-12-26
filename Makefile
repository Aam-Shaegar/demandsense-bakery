export PATH := $(CURDIR)/.venv/bin:$(PATH)

.PHONY: setup check archive web-build full train
setup:
	uv sync --locked --all-extras
	git config core.hooksPath .githooks
	npm --prefix web ci --ignore-scripts --no-fund --no-audit

train:
	LOKY_MAX_CPU_COUNT=1 python -m ds.ml.train --synthetic --out artifacts/training

web-build:
	npm --prefix web run check
	npm --prefix web run build

full: web-build
	DS_BROWSER=1 $(MAKE) check

check:
	python tools/guard.py index
	ruff format --check .
	ruff check .
	mypy ds
	python -m compileall -q ds tests tools
	python -m pytest -q

archive:
	python tools/guard.py history
	mkdir -p artifacts
	git archive --format zip HEAD -o artifacts/source.zip
	python tools/guard.py artifacts/source.zip
