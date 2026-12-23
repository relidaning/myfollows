FROM python:3.11-slim

WORKDIR /app
ENV PYTHONPATH=/app/src/web
COPY src/web/requirements-base.txt src/web/requirements-base.txt
COPY src/web/requirements.txt src/web/requirements.txt
RUN python -m pip install --no-cache-dir -r src/web/requirements.txt
COPY config.toml ./
COPY src/web/common.py src/web/runtime.py src/web/
COPY src/web/comments.py src/web/recommendations.py src/web/server.py src/web/sync_state.py src/web/summaries.py src/web/ui.html src/web/
COPY src/web/feed.py src/web/ui.py src/web/
COPY src/web/assets src/web/assets
COPY src/web/pwa src/web/pwa
CMD ["python", "src/web/server.py"]
