from uuid import UUID

from django.core.management.base import BaseCommand, CommandError

from apps.nodes.failed_bundle import reconcile_failed_bundle
from common.errors import DomainError


class Command(BaseCommand):
    help = "核对单笔 Lightsail 套餐不可用的自动创建任务，默认仅检查，不向云端下单。"

    def add_arguments(self, parser):
        parser.add_argument("operation_id", type=UUID)
        parser.add_argument(
            "--replacement-plan-id",
            help="已切换的通用模板套餐编号。须保持账号、镜像不变，且目标地区费用不增加。",
        )
        parser.add_argument(
            "--apply", action="store_true",
            help="释放已确认无实例的本地预留。若数量对齐已启用，后续周期可能自动补机。",
        )

    def handle(self, *args, **options):
        try:
            return reconcile_failed_bundle(
                options["operation_id"], apply=options["apply"],
                replacement_plan_id=options["replacement_plan_id"],
            )
        except DomainError as exc:
            raise CommandError(exc.code) from None
