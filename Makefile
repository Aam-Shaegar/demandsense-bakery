export PATH := $(CURDIR)/.venv/bin:$(PATH)

.PHONY: setup check archive web-build full train replay integration schemas
setup:
	uv sync --locked --all-extras
	git config core.hooksPath .githooks
	npm --prefix web ci --ignore-scripts --no-fund --no-audit

schemas:
	python -m tests.schemas

train:
	LOKY_MAX_CPU_COUNT=1 python -m ds.ml.train --synthetic --out artifacts/training

web-build:
	npm --prefix web run check
	npm --prefix web run build

replay: web-build
	python tools/local_test.py -s tests/test_replay.py

integration: web-build
	python tools/local_test.py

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

.PHONY: demo new-demo stop status
demo:
	python3 -m tools.demo start

new-demo:
	python3 -m tools.demo fresh

stop:
	python3 -m tools.demo stop

status:
	python3 -m tools.demo status

.PHONY: demo-check
demo-check:
	DS_STACK=1 DS_URL=http://127.0.0.1:$${DS_WEB_PORT:-18731} DS_PREVIEW="$(CURDIR)/artifacts/preview" npm --prefix web test

.PHONY: capacity
capacity:
	python tools/local_test.py -s --tb=short tests/capacity.py

.PHONY: restore-check
restore-check:
	python tools/local_test.py -s --tb=short tests/resilience.py

RELEASE ?= 1.3.0
BUILD_REF ?= HEAD
IMAGE_TREE := $(shell git rev-parse --verify "$(BUILD_REF)^{}")
build_image = git archive --format=tar "$(IMAGE_TREE)" | docker build --target $(1) --label org.opencontainers.image.revision="$(IMAGE_TREE)" -t "demandsense/$(1):$(RELEASE)" -
.PHONY: images web-image api-image forecast-image training-image
images: web-image api-image forecast-image training-image

web-image:
	$(call build_image,web)

api-image:
	$(call build_image,api)
	$(call build_image,admin)

forecast-image:
	$(call build_image,forecast)

training-image:
	$(call build_image,training)

.PHONY: hosted-check
hosted-check: images
	python -m tools.hosted_test --tag $(RELEASE)

.PHONY: inventory
inventory:
	mkdir -p artifacts/sbom
	uv export --locked --format cyclonedx1.5 --all-extras --output-file artifacts/sbom/python.cdx.json --quiet --offline > /dev/null
	npm --prefix web sbom --offline --package-lock-only --sbom-type application --sbom-format cyclonedx > artifacts/sbom/web.cdx.json

.PHONY: company company-status company-stop company-recover
company:
	python3 -m tools.company start

company-status:
	python3 -m tools.company status

company-stop:
	python3 -m tools.company stop

company-recover:
	python3 -m tools.company recover

SERVER_FILE := artifacts/server/demandsense-$(RELEASE)-linux-amd64.pyz
.PHONY: server-package server-check
server-package:
	python -m tools.pack_server --ref "$(BUILD_REF)"

server-check: server-package
	python -m tools.server_test "$(SERVER_FILE)" $(SERVER_FLAGS)
