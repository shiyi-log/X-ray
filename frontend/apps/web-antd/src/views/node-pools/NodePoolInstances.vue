<script setup lang="ts">
import { computed } from 'vue';

import { Card, Table, Tag } from 'ant-design-vue';

import { regionLabel, type ManagedNode } from '@/api/resources';
import PageState from '@/components/PageState.vue';
import StatusBadge from '@/components/StatusBadge.vue';

const props = withDefaults(defineProps<{
  nodes: readonly ManagedNode[] | null;
  loading?: boolean;
  error?: string;
}>(), { error: '' });
defineEmits<{ retry: [] }>();

const columns = [
  { title: '实例', key: 'name' },
  { title: '地区', key: 'region' },
  { title: '公网 IP', key: 'address' },
  { title: 'AWS 状态', key: 'cloudState' },
  { title: '节点健康', key: 'health' },
  { title: '订阅发布', key: 'publication' },
  { title: '操作', key: 'actions' },
];
const awsStates = new Set([
  'pending', 'running', 'shutting-down', 'terminated', 'stopping', 'stopped', 'rebooting',
]);
const lightsailNodes = computed(() => (props.nodes ?? []).filter((node) =>
  node.provider === 'aws_lightsail'
  && node.desired_state !== 'DELETED'
  && node.observation_error !== 'RESOURCE_NOT_FOUND',
));

function addressFamily(value: string): number | undefined {
  if (/^(?:(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.){3}(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)$/.test(value)) {
    return 4;
  }
  if (!value.includes(':') || !/^[\da-f:.]+$/i.test(value)) return;
  try {
    return new URL(`http://[${value}]/`).hostname.startsWith('[') ? 6 : undefined;
  } catch {
    return undefined;
  }
}

function publicAddresses(node: ManagedNode) {
  const addresses = new Set<string>();
  for (const entry of node.addresses ?? []) {
    if (typeof entry === 'string') {
      if (addressFamily(entry)) addresses.add(entry);
      continue;
    }
    for (const value of [entry?.value, entry?.address, entry?.ip_address, entry?.ip]) {
      if (typeof value !== 'string') continue;
      const family = addressFamily(value);
      if (family && (entry?.family === undefined || entry.family === family)) addresses.add(value);
    }
  }
  return [...addresses].join(', ') || '—';
}

function cloudState(node: ManagedNode) {
  if (node.observation_error) return '待确认';
  const state = node.raw_cloud_state?.trim().toLowerCase();
  return state && awsStates.has(state) ? state : '—';
}
</script>

<template>
  <Card>
    <template #title><h2 class="text-base font-semibold">受管 Lightsail 服务器</h2></template>
    <PageState
      :loading="props.loading && !props.nodes"
      :error="props.error"
      @retry="$emit('retry')"
    >
      <Table
        :loading="props.loading"
        :columns="columns"
        :data-source="lightsailNodes"
        :locale="{ emptyText: '暂无受管 Lightsail 服务器' }"
        :pagination="{ pageSize: 10, hideOnSinglePage: true, showSizeChanger: false }"
        :scroll="{ x: 760 }"
        row-key="id"
      >
        <template #bodyCell="{ column, record }">
          <strong v-if="column.key === 'name'" class="break-all">{{ record.name }}</strong>
          <span v-else-if="column.key === 'region'">{{ regionLabel(record.region) }}</span>
          <span v-else-if="column.key === 'address'" class="break-all">{{ publicAddresses(record as ManagedNode) }}</span>
          <span v-else-if="column.key === 'cloudState'">{{ cloudState(record as ManagedNode) }}</span>
          <template v-else-if="column.key === 'health'">
            <StatusBadge v-if="record.health_state === 'HEALTHY'" value="NORMAL" />
            <StatusBadge v-else-if="record.health_state === 'UNHEALTHY'" value="ERROR" />
            <Tag v-else class="m-0">—</Tag>
          </template>
          <span v-else-if="column.key === 'publication'" title="当前服务器列表未提供逐台订阅发布状态">未核验</span>
          <span v-else-if="column.key === 'actions'" class="text-muted-foreground">只读</span>
        </template>
      </Table>
    </PageState>
  </Card>
</template>
