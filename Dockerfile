FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 AGENTKERNEL_DB=/app/data/agentkernel.db
WORKDIR /app
RUN useradd --system --uid 10001 kernel && mkdir -p /app/data && chown -R kernel /app
COPY requirements.txt requirements-cloud.txt .
RUN pip install --no-cache-dir -r requirements-cloud.txt
COPY agentkernel ./agentkernel
USER kernel
EXPOSE 8000
CMD ["python","-m","agentkernel","--host","0.0.0.0","--container-local"]
