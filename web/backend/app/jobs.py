"""Background jobs (scoring, route generation): one thread per job, progress polled by the page, Stop supported."""
from __future__ import annotations
import threading
import time
import traceback
import uuid
from typing import Callable

_lock = threading.Lock()
_jobs: dict[str, dict] = {}
TTL_S = 6 * 3600


def _purge():
    now = time.time()
    for k in [k for k, j in _jobs.items() if j["state"] in ("done", "error", "stopped") and now - j["finished"] > TTL_S]:
        _jobs.pop(k, None)


def start(kind: str, fn: Callable[..., dict]) -> str:
    """fn(progress, cancelled) -> result dict. Runs in a thread; returns the job id."""
    job_id = uuid.uuid4().hex[:12]
    cancel = threading.Event()
    job = {"id": job_id, "kind": kind, "state": "running", "fraction": 0.0, "message": "Starting", "result": None,
           "error": None, "started": time.time(), "finished": 0.0, "cancel": cancel}
    with _lock:
        _purge()
        _jobs[job_id] = job

    def progress(f: float, m: str):
        job["fraction"], job["message"] = float(f), m

    def work():
        from mca_engine.runner import Cancelled           # imported here: the engine is only needed inside the thread
        try:
            job["result"] = fn(progress, cancel.is_set)
            job["state"] = "done"
            job["fraction"], job["message"] = 1.0, "Done"
        except Cancelled:
            job["state"], job["message"] = "stopped", "Stopped"
        except Exception as e:                            # noqa: BLE001 - reported to the page, details to the log
            traceback.print_exc()
            job["state"], job["error"], job["message"] = "error", f"{type(e).__name__}: {e}", "Failed"
        finally:
            job["finished"] = time.time()

    threading.Thread(target=work, daemon=True, name=f"job-{job_id}").start()
    return job_id


def get(job_id: str) -> dict | None:
    j = _jobs.get(job_id)
    if j is None:
        return None
    return {k: v for k, v in j.items() if k != "cancel"} | {"elapsed_s": round((j["finished"] or time.time()) - j["started"], 1)}


def cancel(job_id: str) -> bool:
    j = _jobs.get(job_id)
    if j is None or j["state"] != "running":
        return False
    j["cancel"].set()
    j["message"] = "Stopping"
    return True


def counts() -> dict:
    """How many jobs are running / finished (finished ones are only kept in memory so the page can read their result)."""
    with _lock:
        running = sum(1 for j in _jobs.values() if j["state"] == "running")
        return {"running": running, "finished": len(_jobs) - running}


def purge_finished() -> int:
    """Forget finished, failed and stopped jobs (never a running one). Returns how many."""
    with _lock:
        gone = [k for k, j in _jobs.items() if j["state"] != "running"]
        for k in gone:
            _jobs.pop(k, None)
        return len(gone)
