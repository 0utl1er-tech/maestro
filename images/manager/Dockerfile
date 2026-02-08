FROM ai-agent-base:latest

COPY src/ /app/src/

ENV PYTHONPATH="/app:${PYTHONPATH}"

CMD ["python", "-m", "src.main"]
