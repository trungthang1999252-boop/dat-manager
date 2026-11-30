"""
job_manager.py - Hàng đợi tác vụ chạy nền (Async Background Job Manager)
Giúp các thao tác nặng (/lythuyet hàng loạt, /daykhoa nhiều xe, /capnhatkhoa, /query_batch)
trả về job_id ngay lập tức (<50ms), tránh lỗi Gunicorn timeout 120s trên Render và báo tiến độ thực.
"""

import time
import uuid
import threading


class JobManager:
    def __init__(self, max_jobs=60):
        self._lock = threading.Lock()
        self._jobs = {}
        self._max_jobs = max_jobs

    def start_job(self, job_type, target_fn, total=0, meta=None):
        job_id = f"{job_type}_{int(time.time())}_{uuid.uuid4().hex[:8]}"
        job_rec = {
            'job_id': job_id,
            'type': job_type,
            'status': 'running',  # running | completed | failed
            'total': int(total or 0),
            'done': 0,
            'current': '',
            'message': 'Đang khởi chạy...',
            'result': None,
            'error': None,
            'meta': meta or {},
            'created_at': time.time(),
            'updated_at': time.time(),
        }
        with self._lock:
            self._jobs[job_id] = job_rec
            self._prune_old_locked()

        def _update(done=None, total=None, current=None, message=None):
            with self._lock:
                j = self._jobs.get(job_id)
                if not j:
                    return
                if done is not None:
                    j['done'] = int(done)
                if total is not None:
                    j['total'] = int(total)
                if current is not None:
                    j['current'] = str(current)
                if message is not None:
                    j['message'] = str(message)
                j['updated_at'] = time.time()

        def _runner():
            try:
                res = target_fn(_update)
                with self._lock:
                    j = self._jobs.get(job_id)
                    if j:
                        j['result'] = res
                        if isinstance(res, dict) and res.get('success') is False and not res.get('partial'):
                            j['status'] = 'failed'
                            j['error'] = res.get('error') or 'Tác vụ thất bại'
                        else:
                            j['status'] = 'completed'
                            j['done'] = j['total'] or j['done']
                            if isinstance(res, dict) and res.get('message'):
                                j['message'] = res['message']
                        j['updated_at'] = time.time()
            except Exception as e:
                with self._lock:
                    j = self._jobs.get(job_id)
                    if j:
                        j['status'] = 'failed'
                        j['error'] = str(e)
                        j['updated_at'] = time.time()

        t = threading.Thread(target=_runner, daemon=True, name=f"Job-{job_id}")
        t.start()
        return job_id

    def get_job(self, job_id):
        with self._lock:
            j = self._jobs.get(job_id)
            return dict(j) if j else None

    def list_jobs(self, limit=20):
        with self._lock:
            items = sorted(self._jobs.values(), key=lambda x: x['created_at'], reverse=True)
            return [dict(x) for x in items[:limit]]

    def _prune_old_locked(self):
        if len(self._jobs) <= self._max_jobs:
            return
        completed = sorted(
            (j for j in self._jobs.values() if j['status'] != 'running'),
            key=lambda x: x['updated_at'],
        )
        excess = len(self._jobs) - self._max_jobs
        for j in completed[:excess]:
            self._jobs.pop(j['job_id'], None)


_job_manager = JobManager()


def get_job_manager():
    return _job_manager
