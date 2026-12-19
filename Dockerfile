# Santa Photos — tiny self-hosted photo gallery (Python + Pillow, no database)
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    PORT=8080 DATA_DIR=/data
RUN pip install --no-cache-dir "pillow>=10,<12"

WORKDIR /app
COPY app ./app

# 568 = the TrueNAS "apps" user
RUN mkdir -p /data/photos /data/cache && chown -R 568:568 /data
VOLUME ["/data"]
EXPOSE 8080
USER 568:568

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import urllib.request,os;urllib.request.urlopen('http://127.0.0.1:'+os.environ.get('PORT','8080')+'/healthz',timeout=4)"

CMD ["python", "app/server.py"]
