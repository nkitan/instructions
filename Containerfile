FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

WORKDIR /app

# Install system deps needed by some Python packages
RUN apt-get update \
    && apt-get install -y --no-install-recommends build-essential git curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Copy project files
COPY . /app

# Use pip and install server requirements
RUN pip install --upgrade pip setuptools wheel
RUN pip install -r /app/mcp_server/requirements.txt

# Make entrypoint executable
RUN chmod +x /app/mcp_server/entrypoint.sh

# Expose port
EXPOSE 8000

# Use a non-root user for safety
RUN useradd --create-home --shell /bin/bash appuser \
    && chown -R appuser:appuser /app
USER appuser

ENTRYPOINT ["/bin/sh", "/app/mcp_server/entrypoint.sh"]
