FROM python:3.11-slim

RUN apt-get update && apt-get install -y \
    git \
    curl \
    nodejs \
    npm \
    && rm -rf /var/lib/apt/lists/*

# Install Claude CLI
RUN npm install -g @anthropic-ai/claude-code

# Python deps (redis for messaging, discord.py for notifier)
RUN pip install --no-cache-dir \
    redis \
    discord.py

# Install shared library
COPY shared/ /usr/lib/python3.11/shared/
ENV PYTHONPATH="/usr/lib/python3.11:${PYTHONPATH}"

WORKDIR /app
