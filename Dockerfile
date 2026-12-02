FROM python:3.12-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1
COPY pyproject.toml README.md ./
COPY hf_agreements/ ./hf_agreements/
RUN pip install --no-cache-dir . && install -d -m 0700 -o 10001 -g 10001 /data
USER 10001:10001
ENV HUNTFLOW_DB=/data/queue.sqlite3
EXPOSE 8080
CMD ["hf-agreements", "serve"]
