FROM mcr.microsoft.com/playwright/python:v1.47.0-jammy

WORKDIR /app
ENV PYTHONPATH=/app/src/web
COPY src/web/requirements-base.txt src/web/requirements-base.txt
COPY src/media-mcp/requirements.txt src/media-mcp/requirements.txt
RUN python -m pip install --no-cache-dir -r src/media-mcp/requirements.txt
COPY config.toml ./
COPY src/web/common.py src/web/runtime.py src/web/
COPY src/media-mcp/discussion.py src/media-mcp/mcp_server.py src/media-mcp/douyin.py src/media-mcp/youtube.py src/media-mcp/video_frames.py src/media-mcp/
CMD ["python", "src/media-mcp/mcp_server.py"]
