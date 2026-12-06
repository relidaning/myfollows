FROM python:3.11-slim

WORKDIR /app
COPY shared/requirements.txt shared/requirements.txt
COPY web/requirements.txt web/requirements.txt
RUN python -m pip install --no-cache-dir -r web/requirements.txt
COPY shared/common.py shared/runtime.py shared/settings.ini ./
COPY web/server.py web/summaries.py web/ui.html ./
COPY web/pwa ./pwa
CMD ["python", "server.py"]
