# Schema Guard: a JSON Schema gate in front of Flagsmith.
FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install --no-cache-dir . && useradd -r -u 10001 guard
USER guard
ENV SCHEMA_GUARD_PORT=8080 PYTHONUNBUFFERED=1
EXPOSE 8080
HEALTHCHECK --interval=5s --timeout=3s --retries=10 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/__schema-guard/health', timeout=2)"
ENTRYPOINT ["schema-guard"]
CMD ["serve"]
