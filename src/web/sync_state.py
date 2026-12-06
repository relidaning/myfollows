"""Web scheduler and process-local sync job status."""
import datetime as dt
import logging
import threading

import runtime

state_lock = threading.Lock()
sync_state = {'douyin': {}, 'youtube': {}}


def sync_snapshot():
    with state_lock:
        return {name: dict(value) for name, value in sync_state.items()}


def sync_update(platform, **values):
    with state_lock:
        sync_state[platform].update(values)


def next_sync_time(now):
    """Keep the daily slot while bounding the wait after failed/finished runs."""
    daily = now.replace(hour=runtime.SYNC_HOUR, minute=0, second=0, microsecond=0)
    if daily <= now:
        daily += dt.timedelta(days=1)
    return min(daily, now + dt.timedelta(seconds=runtime.SYNC_INTERVAL))


class SyncCoordinator:
    """One bounded, process-local background job shared by manual/scheduled sync."""
    def __init__(self):
        self._lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._state = {'running': False}

    def snapshot(self):
        with self._state_lock:
            return dict(self._state)

    def _claim(self, source):
        if not self._lock.acquire(blocking=False):
            return False
        with self._state_lock:
            self._state = {'running': True, 'source': source,
                           'started_at': dt.datetime.now(dt.timezone.utc).isoformat(),
                           'completed_at': None, 'error': ''}
        for platform in ('douyin', 'youtube'):
            sync_update(platform, running=False, queued=True)
        return True

    def _execute(self, worker):
        try:
            worker()
        except Exception:
            logging.getLogger(__name__).error('sync_job_error background worker stopped unexpectedly')
            with self._state_lock:
                self._state['error'] = 'Sync stopped unexpectedly. Try again.'
        finally:
            for platform in ('douyin', 'youtube'):
                sync_update(platform, running=False, queued=False)
            with self._state_lock:
                self._state.update(running=False,
                                   completed_at=dt.datetime.now(dt.timezone.utc).isoformat())
            self._lock.release()

    def start(self, worker, source='manual'):
        if not self._claim(source):
            return False
        try:
            threading.Thread(target=self._execute, args=(worker,), daemon=True,
                             name='myfollows-sync').start()
        except Exception:
            for platform in ('douyin', 'youtube'):
                sync_update(platform, queued=False)
            with self._state_lock:
                self._state.update(running=False, error='Could not start sync. Try again.')
            self._lock.release()
            raise
        return True

    def run(self, worker, source):
        """Scheduler uses its existing thread and skips an already active job."""
        if not self._claim(source):
            return False
        self._execute(worker)
        return True


sync_jobs = SyncCoordinator()
