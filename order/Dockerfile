FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1
WORKDIR /app

COPY order/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY order/app.py .
COPY order/rest_replication.py order/rest_replication.py

EXPOSE 5002
CMD ["gunicorn", "--bind", "0.0.0.0:5002", "--workers", "1", "--worker-class", "gthread", "--threads", "4", "--access-logfile", "-", "--error-logfile", "-", "--capture-output", "app:app"]
