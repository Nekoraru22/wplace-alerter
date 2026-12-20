FROM python:3.12-slim

# Runtime libraries needed by opencv-python
RUN apt-get update \
    && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:0.13.10 /uv /bin/uv

ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH=/opt/venv/bin:$PATH

WORKDIR /app

# Dependencies first so code changes do not reinstall them
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --frozen --no-dev --no-install-project

COPY main.py ./
COPY controllers ./controllers

# Bind on every interface inside the container. Where it is reachable from is decided
# by the published port (HOST in .env, see docker-compose.yml).
ENV LISTEN_HOST=0.0.0.0 \
    PORT=5000
EXPOSE 5000

# data/ (arts, images, color config and the built frontend) is mounted from the host
CMD ["python", "main.py"]
