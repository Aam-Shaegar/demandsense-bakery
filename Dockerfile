FROM ghcr.io/astral-sh/uv:0.14.0@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f AS uv
FROM python:3.14.6-slim@sha256:7bec7ddcddeff7975d6ba9b4be7dd6f6b2f55e7491539145e2978f7f97ce9144 AS python
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PATH=/app/.venv/bin:$PATH OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1
FROM python AS dependencies
COPY --from=uv /uv /usr/local/bin/uv
COPY pyproject.toml uv.lock ./
ENV UV_NO_DEV=1 UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy
FROM dependencies AS model-deps
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --extra model --no-install-project
FROM model-deps AS train-deps
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --extra model --extra training --no-install-project
FROM model-deps AS forecast-deps
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --extra model --extra http --no-install-project
FROM python AS training
COPY --from=train-deps /app/.venv .venv
COPY ds/domain ds/domain
COPY ds/ml ds/ml
COPY ds/repository ds/repository
COPY ds/service/ports.py ds/service/
COPY ds/adapters/objects.py ds/adapters/http.py ds/adapters/
COPY ds/resources.py ds/trainer.py ds/
USER 10001:10001
RUN --network=none python -c "import ds.ml.train, ds.trainer"
ENTRYPOINT ["python","-m","ds.ml.train"]
FROM python AS forecast
COPY --from=forecast-deps /app/.venv .venv
COPY ds/domain ds/domain
COPY ds/ml/features.py ds/ml/negative_binomial.py ds/ml/runtime.py ds/ml/
COPY ds/adapters/objects.py ds/adapters/http.py ds/adapters/
COPY ds/repository ds/repository
COPY ds/service/access.py ds/service/forecast.py ds/service/routing.py ds/service/ports.py ds/service/snapshots.py ds/service/
COPY ds/transport/common.py ds/transport/forecast.py ds/transport/
COPY ds/resources.py ds/inference.py ds/
USER 10001:10001
RUN --network=none python -c "import ds.inference"
EXPOSE 8100
CMD ["uvicorn","ds.inference:api","--factory","--host","0.0.0.0","--port","8100","--no-access-log","--no-proxy-headers"]
FROM dependencies AS app-deps
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --extra http --extra app --no-install-project
FROM python AS api
COPY --from=app-deps /app/.venv .venv
COPY ds/domain ds/domain
COPY ds/repository ds/repository
COPY ds/service ds/service
COPY ds/transport ds/transport
COPY ds/adapters ds/adapters
COPY ds/bootstrap.py ds/resources.py ds/worker.py ds/
USER 10001:10001
RUN --network=none python -c "import ds.bootstrap, ds.worker"
EXPOSE 8000
CMD ["uvicorn","ds.bootstrap:api","--factory","--host","0.0.0.0","--port","8000","--no-access-log","--no-proxy-headers"]
FROM api AS admin
COPY migrations migrations
COPY ds/admin.py ds/installation.py ds/snapshot.py ds/
RUN --network=none python -c "import ds.admin, ds.snapshot"
ENTRYPOINT ["python","-m","ds.admin"]
FROM api AS lab
COPY migrations migrations
COPY ds/demo.py ds/demo_users.py ds/lab.py ds/installation.py ds/
COPY ds/ml/synthetic.py ds/ml/
RUN --network=none python -c "import ds.lab"
ENTRYPOINT ["python","-m","ds.lab"]
FROM node:26.3.1-slim@sha256:f9b8bd6c62fcd007c08ce2bb2907485b624b968fd76094445822e0ec14002cf0 AS web-deps
WORKDIR /app/web
COPY web/package.json web/package-lock.json ./
RUN --mount=type=cache,target=/root/.npm npm ci --no-fund --no-audit --ignore-scripts
FROM web-deps AS frontend
COPY web/index.html web/tsconfig.json web/*.mjs ./
COPY web/public public
COPY web/src src
COPY web/tests tests
RUN npm run check && npm run build
FROM nginx:1.30.0-alpine@sha256:0272e4604ed93c1792f03695a033a6e8546840f86e0de20a884bb17d2c924883 AS web
COPY deploy/nginx.conf /etc/nginx/nginx.conf
COPY --from=frontend /app/web/dist /srv/desk
USER 101:101
EXPOSE 8080
ENTRYPOINT ["nginx","-g","daemon off;"]
