FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8787 \
    APS_DATA_DIR=/data

WORKDIR /app

RUN pip install --no-cache-dir openpyxl==3.1.5 xlrd==2.0.1 ortools==9.15.6755

COPY . /app

RUN useradd -m -u 10001 aps && mkdir -p /data && chown -R aps:aps /app /data
USER aps

VOLUME ["/data"]
EXPOSE 8787

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8787/api/health', timeout=3)" || exit 1

CMD ["python3", "-m", "server", "--port", "8787"]
