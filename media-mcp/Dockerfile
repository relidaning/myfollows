FROM mcr.microsoft.com/playwright/python:v1.47.0-jammy

WORKDIR /app
COPY shared/requirements.txt shared/requirements.txt
COPY media-mcp/requirements.txt media-mcp/requirements.txt
RUN python -m pip install --no-cache-dir -r media-mcp/requirements.txt
COPY shared/common.py shared/runtime.py shared/settings.ini ./
COPY media-mcp/mcp_server.py media-mcp/douyin.py media-mcp/youtube.py ./
CMD ["python", "mcp_server.py"]
