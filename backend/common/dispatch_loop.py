from __future__ import annotations

import signal
from time import sleep

from django.core.management.base import BaseCommand, CommandError
from django.db import close_old_connections


class DispatchCommand(BaseCommand):
    def add_arguments(self, parser):
        parser.add_argument(
            "--poll-interval",
            type=int,
            help="常驻轮询的基础间隔（秒），省略时只投递一轮。",
        )

    def dispatch_batch(self, **options) -> int:
        raise NotImplementedError

    def handle(self, *args, poll_interval=None, **options):
        if poll_interval is None:
            self.stdout.write(f"dispatched={self.dispatch_batch(**options)}")
            return
        if poll_interval < 1:
            raise CommandError("poll interval must be positive")

        stopping = False

        def request_stop(_signum, _frame):
            # 信号处理器只改标记，避免在事务中途抛错或重复获取等待锁。
            nonlocal stopping
            stopping = True

        previous = {}
        delay = poll_interval
        try:
            for signum in (signal.SIGTERM, signal.SIGINT):
                previous[signum] = signal.signal(signum, request_stop)
            while not stopping:
                close_old_connections()
                count = self.dispatch_batch(**options)
                if count:
                    self.stdout.write(f"dispatched={count}")
                    delay = poll_interval
                # 即使自定义间隔很长，空闲时最多一秒即可响应退出。
                for _ in range(delay):
                    if stopping:
                        break
                    sleep(1)
                # 连续空闲才退避，默认最长等待 5 秒，尊重更长的配置值。
                if not count:
                    delay = min(delay * 2, max(5, poll_interval))
        finally:
            for signum, handler in previous.items():
                signal.signal(signum, handler)
