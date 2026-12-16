"""宝塔 TCP 失败后只读核实 Lightsail 实例、动态地址和公网服务入口。"""

from providers.base import Address, ResourceRef

from .automation import dynamic_ipv4_addresses, has_confirmed_instance_resource
from .bootstrap import BOOTSTRAP_PROTOCOL
from .lifecycle import NodeLifecycle
from .models import ManagedNode


def bt_firewall_ready(node: ManagedNode) -> bool:
    """放行回显请求与 TCP 连通性无关，只有当前地址的服务规则可作为恢复证据。"""
    try:
        addresses = dynamic_ipv4_addresses(node)
        if (
            node.cloud_account.provider != "aws_lightsail"
            or not node.cloud_account.enabled
            or not node.external_id
            or len(addresses) != 1
            or not has_confirmed_instance_resource(node)
        ):
            return False
        reader = NodeLifecycle._build_reader(node)
        resource = ResourceRef(NodeLifecycle._account_ref(node), node.region, node.external_id)
        instance = reader.get_instance(resource)
        expected = Address(addresses[0], 4, "dynamic", node.external_id)
        if (
            instance.ref != resource or instance.state.casefold() != "running"
            or instance.tags.get("xray-manager") != "true"
            or instance.tags.get("xray-node") != str(node.pk)
            or instance.tags.get("xray-operation") != str(node.operation_key)
            or [address for address in instance.addresses if address.family == 4] != [expected]
        ):
            return False
        port = BOOTSTRAP_PROTOCOL["port"]
        return any(
            rule.protocol in {"tcp", "all"} and rule.family == 4
            and rule.source_kind == "cidr" and rule.source == "0.0.0.0/0"
            and type(rule.port_from) is int and type(rule.port_to) is int
            and 0 <= rule.port_from <= port <= rule.port_to <= 65535
            for rule in reader.get_firewall(resource).rules
        )
    except Exception:
        # 读取失败时保留当前服务，不把原始云响应或异常传给队列。
        return False
