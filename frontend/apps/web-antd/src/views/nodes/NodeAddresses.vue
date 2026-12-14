<script setup lang="ts">
import { computed } from 'vue';
import { Tag } from 'ant-design-vue';

import type { ManagedNode } from '@/api/resources';
import { formatOverviewTime } from '@/views/overview/presentation';

const props = defineProps<{ node: ManagedNode }>();

function isIpv4(value: unknown): value is string {
  return typeof value === 'string'
    && /^(?:(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.){3}(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)$/.test(value);
}

function isIp(value: unknown): value is string {
  if (isIpv4(value)) return true;
  if (typeof value !== 'string' || !value.includes(':') || !/^[\da-f:.]+$/i.test(value)) return false;
  try {
    return new URL(`http://[${value}]/`).hostname.startsWith('[');
  } catch {
    return false;
  }
}

const rows = computed(() => {
  const node = props.node;
  const addresses = (node.addresses ?? []).flatMap((entry) => {
    if (typeof entry === 'string') return isIp(entry) ? [entry] : [];
    return [entry.value, entry.address, entry.ip_address, entry.ip].filter(
      (value): value is string => isIp(value)
        && (entry.family === undefined || entry.family === (isIpv4(value) ? 4 : 6)),
    );
  });
  return [...new Set(addresses)].map((address) => {
    const family = isIpv4(address) ? 4 : 6;
    const check = node.google_checks?.find(
      (item) => item.address === address && item.family === family,
    );
    return { address, family, check };
  });
});

const ipv4Withdrawn = computed(() => rows.value.some(({ family, check }) => family === 4 && check?.withdrawn));
</script>

<template>
  <div v-if="rows.length" class="flex flex-col gap-2">
    <div
      v-for="{ address, family, check } in rows"
      :key="address"
      role="group"
      :aria-label="`IPv${family} ${address}`"
    >
      <div class="break-all font-mono"><span class="mr-2 text-xs text-muted-foreground">IPv{{ family }}</span>{{ address }}</div>
      <div v-if="check" class="mt-1 flex flex-wrap items-center gap-y-1 text-xs">
        <Tag v-if="check.status === 'PASSED'" color="success">Google 通过</Tag>
        <Tag v-else-if="check.status === 'FAILED'" color="error">Google 失败</Tag>
        <Tag v-else>Google 未验证</Tag>
        <span v-if="check.latency_ms != null" class="mr-2 tabular-nums">{{ check.latency_ms }} ms</span>
        <span v-if="check.failures > 0" class="mr-2">连续失败 {{ check.failures }} 次</span>
        <Tag v-if="check.withdrawn" color="warning">
          {{ family === 6 && ipv4Withdrawn ? 'IPv4 异常，整台服务器已撤下' : '已从订阅撤下' }}
        </Tag>
        <time :datetime="check.checked_at" class="text-muted-foreground" title="最近检查时间（北京时间）">
          {{ formatOverviewTime(check.checked_at) }}
        </time>
      </div>
      <span v-else class="text-xs text-muted-foreground">Google 未检测</span>
    </div>
  </div>
  <span v-else>-</span>
</template>
