# © 𝟸𝟶𝟸𝟼 Rᴇxʏ (@NyxRexy)
# Modern Multi-Stage Dockerfile for High Performance Python Bot Runtime

# ==================== STAGE 1: BUILDER ====================
FROM python:3.11-slim-bookworm AS builder

# Set build environment variables
ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /install

# Install build dependencies required for compiling C/C++ extensions
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    gcc \
    git \
    libffi-dev \
    libssl-dev \
    && rm -rf /var/lib/apt/lists/*

# Install python dependencies to isolated prefix
COPY requirements.txt .
RUN pip install --prefix=/install/dist -r requirements.txt

# ==================== STAGE 2: RUNTIME ====================
FROM python:3.11-slim-bookworm AS runtime

# Set production runtime environment variables
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8080 \
    PATH="/install/dist/bin:${PATH}" \
    PYTHONPATH="/install/dist/lib/python3.11/site-packages:${PYTHONPATH}"

WORKDIR /app

# Install only minimal runtime dependencies & curl for healthcheck
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Copy compiled Python packages from builder stage
COPY --from=builder /install/dist /install/dist

# Create an unprivileged user for security compliance
RUN groupadd -r appuser && useradd -r -g appuser -d /app -s /sbin/nologin appuser

# Copy application source code and adjust ownership
COPY --chown=appuser:appuser . /app

# Switch to unprivileged user
USER appuser

# Expose web server port
EXPOSE 8080

# Container healthcheck querying the aiohttp web server
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD curl -f http://127.0.0.1:${PORT}/ || exit 1

# Launch production bot
CMD ["python3", "bot.py"]
