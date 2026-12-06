FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY crocuta ./crocuta
COPY task_payloads ./task_payloads
CMD ["uvicorn", "crocuta.app:app", "--host", "0.0.0.0", "--port", "8000"]
