FROM ai-agent-base:latest

# Static analysis tools (Claude CLI will invoke these)
RUN pip install --no-cache-dir \
    flake8 \
    mypy

COPY src/ /app/src/

ENV PYTHONPATH="/app:${PYTHONPATH}"

CMD ["python", "-m", "src.main"]
