"""Run against real Starlette routes when web dependencies are installed."""
import asyncio
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src/web"))
try:
    import httpx
    import server
except ModuleNotFoundError as exc:
    if exc.name not in {"httpx", "starlette", "fastmcp", "uvicorn"}:
        raise
    raise unittest.SkipTest("Install src/web/requirements.txt for route tests") from exc


class RouteTests(unittest.IsolatedAsyncioTestCase):
    async def test_database_work_runs_off_event_loop(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(server.common, "DB_PATH", Path(directory) / "test.db"))
        self.enterContext(patch.object(server.common, "_initialized_path", None))
        main = threading.get_ident()
        calls = []

        def connect():
            calls.append(threading.get_ident())
            return server.common._db()

        transport = httpx.ASGITransport(app=server.app)
        with patch.object(server, "_db", connect):
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                responses = await asyncio.gather(client.get("/api/videos?limit=10"),
                                                 client.get("/api/creators"),
                                                 client.post("/api/videos/missing/score", json={"score": 3}))
                self.assertEqual([r.status_code for r in responses], [200, 200, 404])
        self.assertEqual(len(calls), 3)
        self.assertNotIn(main, calls)

    def test_summary_log_append_and_rotation(self):
        import json
        logs = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(server.runtime, "LOG_DIR", logs))
        path = logs / "2026-01-01.log"
        line = json.dumps(dict(timestamp="2026-01-01T23:00:00+00:00", event="summary_operation " +
                               json.dumps(dict(status="ready", duration_seconds=1)))) + "\n"
        def count():
            return server.summaries._history(1767308400)[0][-1]["ready"]
        path.write_text(line + line[:5])
        self.assertEqual(count(), 1)
        with path.open("a") as stream:
            stream.write(line[5:])
        self.assertEqual(count(), 2)
        self.assertEqual(count(), 2)
        path.write_text(line)
        self.assertEqual(count(), 1)
