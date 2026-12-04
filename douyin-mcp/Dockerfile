FROM mcr.microsoft.com/playwright/python:v1.47.0-jammy

WORKDIR /app
COPY shared/requirements.txt shared/requirements.txt
COPY douyin-mcp/requirements.txt douyin-mcp/requirements.txt
RUN python -m pip install --no-cache-dir -r douyin-mcp/requirements.txt
COPY shared/common.py shared/runtime.py shared/settings.ini ./
COPY douyin-mcp/mcp_server.py douyin-mcp/douyin.py douyin-mcp/youtube.py ./
CMD ["python", "mcp_server.py"]
