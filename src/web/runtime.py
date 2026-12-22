"""Portable runtime settings and daily UTC operation logs. No account data."""
import datetime as dt
import json
import logging
import os
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10 in the Playwright image
    import tomli as tomllib

APP_ROOT = Path(__file__).resolve().parents[2]
with (APP_ROOT / "config.toml").open("rb") as config:
    _config = tomllib.load(config)


def setting(name, default, minimum, maximum):
    raw = os.environ.get(name.upper(), _config.get(name, default))
    try:
        if type(raw) not in (int, str):
            raise ValueError()
        value = int(raw)
        if not minimum <= value <= maximum:
            raise ValueError()
    except ValueError:
        raise ValueError(f'{name.upper()} must be an integer between {minimum} and {maximum}') from None
    return value


def text_setting(name, default):
    value = os.environ.get(name.upper(), _config.get(name, default))
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f'{name.upper()} must be a non-empty string')
    return value


def configured_db_path():
    """Resolve the configured filename inside the host directory or Compose mount."""
    directory = os.environ.get("MYFOLLOWS_DB_MOUNT", _config.get("db_dir"))
    filename = _config.get("db_filename", "videos.db")
    if not isinstance(directory, str) or not directory.strip():
        raise ValueError("config.toml db_dir must be a directory path")
    if (not isinstance(filename, str) or not filename.strip()
            or filename in {".", ".."} or Path(filename).name != filename):
        raise ValueError("config.toml db_filename must be a filename without directories")
    path = (APP_ROOT / directory / filename).resolve()
    if path.is_dir():
        raise ValueError("The configured database path points to a directory")
    return path


SYNC_INTERVAL = setting('sync_interval_minutes', 60, 5, 1440) * 60
SYNC_HOUR = setting('sync_hour', 6, 0, 23)
SYNC_LIMIT = setting('sync_limit', 100, 1, 500)
PORT = setting('port', 8082, 1, 65535)
MCP_PORT = setting('mcp_port', 8085, 1, 65535)
MCP_TIMEOUT = setting('mcp_timeout_seconds', 290, 1, 3600)
MCP_HOST = text_setting('mcp_host', '127.0.0.1')
MCP_URL = os.environ.get('MCP_URL', f'http://127.0.0.1:{MCP_PORT}/mcp')
SUMMARY_ENABLED = setting('summary_enabled', 1, 0, 1)
SUMMARY_IDLE_SECONDS = setting('summary_idle_seconds', 30, 0, 3600)
SUMMARY_TIMEOUT = setting('summary_timeout_seconds', 120, 5, 900)
SUMMARY_MODEL = text_setting('summary_model', 'qwen3.5:4b')
OLLAMA_URL = text_setting('ollama_url', 'http://127.0.0.1:11434').rstrip('/')
RETENTION = setting('log_retention_days', 14, 1, 365)
LOG_DIR = APP_ROOT / text_setting('log_dir', 'logs')


class DailyHandler(logging.Handler):
    def emit(self, record):
        if not record.getMessage().startswith(('sync_operation ', 'sync_job_error ', 'summary_operation ', 'summary_worker_error ', 'Application started')):
            return
        try:
            now = dt.datetime.now(dt.timezone.utc)
            LOG_DIR.mkdir(parents=True, exist_ok=True)
            path = LOG_DIR / f'{now:%Y-%m-%d}.log'
            with path.open('a', encoding='utf-8') as output:
                output.write(json.dumps({'timestamp': now.isoformat(), 'level': record.levelname,
                                         'event': record.getMessage()}, ensure_ascii=False) + '\n')
            if getattr(self, '_date', None) != now.date():
                self._date = now.date()
                for old in LOG_DIR.glob('????-??-??.log'):
                    try:
                        date = dt.date.fromisoformat(old.stem)
                    except ValueError:
                        continue
                    if (now.date() - date).days >= RETENTION:
                        old.unlink(missing_ok=True)
        except Exception:
            self.handleError(record)


def configure_logging():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S",
    )
    logging.getLogger().addHandler(DailyHandler())

