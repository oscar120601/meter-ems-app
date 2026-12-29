FROM python:3.13-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY meter_ems meter_ems
COPY sites/demo.yaml sites/demo.yaml
COPY sites/templates sites/templates
ENV METER_EMS_DATA=/data PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
EXPOSE 8600
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8600/api/health', timeout=4)"]
CMD ["python", "-m", "meter_ems", "start", "--host", "0.0.0.0", "--sites", "/config", "--data", "/data"]
