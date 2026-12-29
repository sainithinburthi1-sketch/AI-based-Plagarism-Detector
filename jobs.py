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


def start_worker():
    """One solo consumer in the web process shares the model on a free instance."""
    import threading
    import logging

    def consume():
        from celery.apps.worker import Worker

        class EmbeddedWorker(Worker):
            def install_platform_tweaks(self, *args, **kwargs):
                # Gunicorn, as the process owner, handles termination signals.
                pass

        try:
            worker = EmbeddedWorker(app=queue, pool="solo", concurrency=1, loglevel="WARNING",
                                    without_mingle=True, without_gossip=True, without_heartbeat=True)
            worker.start()
        except BaseException:
            logging.exception("Embedded worker stopped")
        # Restart through Gunicorn instead of silently accepting stalled jobs.
        os._exit(1)

    queue.conf.update(worker_hijack_root_logger=False, worker_redirect_stdouts=False,
                      worker_enable_remote_control=False, broker_connection_retry_on_startup=True)
    threading.Thread(target=consume, name="scan-worker", daemon=True).start()
