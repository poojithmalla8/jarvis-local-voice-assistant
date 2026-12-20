FROM python:3.12-slim
RUN pip install --no-cache-dir "fastapi==0.115.6" "uvicorn==0.34.0" "httpx==0.28.1"
WORKDIR /app
COPY app.py /app/app.py
ENV PYTHONUNBUFFERED=1 ROUTER_PORT=8892
USER 1000:1000
CMD ["sh", "-c", "exec uvicorn app:app --host 127.0.0.1 --port ${ROUTER_PORT} --no-access-log"]
