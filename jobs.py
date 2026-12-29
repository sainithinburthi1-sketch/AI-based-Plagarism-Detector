"""Optional Celery worker. Return only a scan ID through Redis."""
import os
from celery import Celery

url = os.environ["REDIS_URL"]
queue = Celery("veritext", broker=url, backend=url)
queue.conf.update(result_expires=1800, task_time_limit=600, worker_prefetch_multiplier=1,
                  task_serializer="json", accept_content=["json"], task_publish_retry=False)


@queue.task
def run_scan(uid, filename, query, options, generation):
    from app import app
    from accounts import profile
    with app.app_context():
        state = profile(uid)
        if state.get("disabled") or state.get("generation") != generation:
            return {"error": "Account access changed."}
        try:
            result = app.extensions["scan"](uid, filename, query, options)
            return {"scan_id": result["scan_id"]}
        except ValueError as exc:
            return {"error": str(exc)}
