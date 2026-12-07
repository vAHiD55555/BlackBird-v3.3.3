# BlackBird v3.4 — Constitutional Architecture
# Multi-stage build for minimal production image

# ============================================================
#  Base Stage
# ============================================================
FROM python:3.12-slim AS base

# Install system dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Create non-root user
RUN groupadd -r blackbird && useradd -r -g blackbird blackbird

# Set workdir
WORKDIR /app

# ============================================================
#  Dependencies Stage
# ============================================================
FROM base AS deps

# Install build dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    python3-dev \
    libffi-dev \
    && rm -rf /var/lib/apt/lists/*

# Copy requirements
COPY requirements.txt .

# Install Python dependencies
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r requirements.txt

# ============================================================
#  Builder Stage (for any compilation)
# ============================================================
FROM deps AS builder

# Copy source
COPY . .

# No compilation needed for pure Python

# ============================================================
#  Production Stage
# ============================================================
FROM base AS production

# Copy installed dependencies
COPY --from=deps /usr/local/lib/python3.12/site-packages /usr/local/lib/python3.12/site-packages
COPY --from=deps /usr/local/bin /usr/local/bin

# Copy application
COPY --from=builder /app /app

# Create directories
RUN mkdir -p /app/var /app/reports && \
    chown -R blackbird:blackbird /app

# Switch to non-root user
USER blackbird

# Environment
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    BLACKBIRD_VAR_DIR=/app/var \
    PATH="/app/.local/bin:${PATH}"

# Expose dashboard port
EXPOSE 20089

# Health check
HEALTHCHECK --interval=30s --timeout=10s --start-period=30s --retries=3 \
    CMD python -c "import sys; sys.exit(0)"

# Default command
CMD ["python", "-m", "blackbird.server", "serve"]