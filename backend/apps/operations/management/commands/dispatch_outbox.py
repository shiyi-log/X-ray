from apps.operations.outbox import dispatch_pending
from apps.operations.tasks import execute_operation
from common.dispatch_loop import DispatchCommand
from config.celery import app as celery_app


class Command(DispatchCommand):
    help = "Dispatch durable Operation outbox entries to Celery."

    def dispatch_batch(self, **options) -> int:
        return dispatch_pending(
            lambda operation_id, schema_version: celery_app.send_task(
                execute_operation.name,
                args=(operation_id, schema_version),
            )
        )
