# Playwright resmi imajı: Chromium ve sistem kütüphaneleri hazır (PDF + yedek fetch)
FROM mcr.microsoft.com/playwright/python:v1.49.1-jammy

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    KEYSTORE_PATH=/data/keys.db KITS_DB_PATH=/data/kits.db

COPY requirements.txt .
COPY packages ./packages
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

# /data: kalıcı disk bağlanırsa kit linkleri yeniden başlatmada kaybolmaz
RUN mkdir -p /data
EXPOSE 8000
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips='*'"]
