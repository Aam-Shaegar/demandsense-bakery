export PATH := $(CURDIR)/.venv/bin:$(PATH)

.PHONY: setup check archive
setup:
	uv sync --locked --all-extras
	git config core.hooksPath .githooks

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
