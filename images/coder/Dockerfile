FROM ai-agent-base:latest

# Development tools for code execution and testing
RUN apt-get update && apt-get install -y \
    build-essential \
    && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir \
    pytest \
    flake8 \
    mypy \
    black

COPY src/ /app/src/

ENV PYTHONPATH="/app:${PYTHONPATH}"

CMD ["python", "-m", "src.main"]
