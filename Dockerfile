FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 APP_ENV=production DBPILOT_BACKEND=offline
WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY app ./app
COPY corpus/dbpilot ./corpus/dbpilot
COPY datasets/dbpilot/scenarios ./datasets/dbpilot/scenarios
RUN pip install --no-cache-dir . && useradd --create-home --uid 1000 dbpilot \
    && mkdir -p data/local && chown -R dbpilot:dbpilot data
USER dbpilot
EXPOSE 8000
CMD ["uvicorn", "app.asgi:app", "--host", "0.0.0.0", "--port", "8000"]
