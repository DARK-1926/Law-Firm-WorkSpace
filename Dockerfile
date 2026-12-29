# One container: builds the web pages, then runs the FastAPI server that serves them.
# Demo hosting only. Every start loads fresh demo data, and no AI key is set.
FROM node:22-slim AS web
WORKDIR /web
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN NEXT_TELEMETRY_DISABLED=1 npm run build

FROM python:3.11-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app/backend
COPY backend/requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY backend/app ./app
COPY sample_data /app/sample_data
COPY --from=web /web/out /app/frontend/out
# one process on purpose: live editing state is held in memory
CMD ["sh", "-c", "python -X utf8 -m app.seed --reset && exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --no-access-log"]
