<script setup lang="ts">
import { computed } from 'vue';
import { Tag } from 'ant-design-vue';

import type { ManagedNode } from '@/api/resources';
import { formatOverviewTime } from '@/views/overview/presentation';

const props = defineProps<{ node: ManagedNode }>();

const btStatus = {
  PENDING: { label: '拨测中', color: 'processing' },
  PASSED: { label: '可达', color: 'success' },
  PARTIAL: { label: '部分可达', color: 'warning' },
  FAILED: { label: '不可达', color: 'error' },
  UNAVAILABLE: { label: '未验证', color: 'default' },
};

function btSiteLabel(id: number) {
  if (id === 11) return '山西移动（测点 11）';
  if (id === 12) return '山西联通（测点 12）';
  return `测点 ${id}`;
}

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
    const bt = node.bt_checks?.find(
      (item) => item.address === address && item.family === family,
    );
    const passed = bt?.sites.filter((site) => site.status === 'PASSED').length;
    return { address, family, check, bt, passed };
  });
});

const ipv4Withdrawn = computed(() => rows.value.some(({ family, check }) => family === 4 && check?.withdrawn));
</script>

<template>
  <div v-if="rows.length || node.bt_republish_pending" class="flex flex-col gap-2">
    <div v-if="node.bt_republish_pending" class="flex flex-wrap items-center gap-y-1 text-xs">
      <Tag color="warning">新 IPv4 待国内复验</Tag>
      <span>整台服务器暂不发布到订阅</span>
    </div>
    <div
      v-for="{ address, family, check, bt, passed } in rows"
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
      <details v-if="bt" class="mt-1 text-xs">
        <summary class="cursor-pointer">
          <Tag :color="btStatus[bt.status].color">宝塔 {{ btStatus[bt.status].label }}</Tag>
          <span class="mr-2">TCP {{ bt.port }}</span>
          <span v-if="bt.sites.length === 1 && bt.sites[0]" class="mr-2">
            {{ btSiteLabel(bt.sites[0].node_id) }}
          </span>
          <span v-else-if="bt.sites.length && bt.status !== 'PENDING'" class="mr-2 tabular-nums">
            {{ passed }}/{{ bt.sites.length }} 个测点可达
          </span>
          <time :datetime="bt.checked_at" class="text-muted-foreground" title="宝塔拨测时间（北京时间）">
            {{ formatOverviewTime(bt.checked_at) }}
          </time>
        </summary>
        <p v-if="bt.status === 'PENDING'" class="mt-1 text-muted-foreground">等待测点返回结果</p>
        <p v-else-if="!bt.sites.length" class="mt-1 text-muted-foreground">暂无测点结果</p>
        <ul v-else class="mt-1 space-y-1 pl-4">
          <li v-for="site in bt.sites" :key="site.node_id" class="flex items-center gap-2">
            <span>{{ btSiteLabel(site.node_id) }}</span>
            <Tag :color="btStatus[site.status].color">{{ btStatus[site.status].label }}</Tag>
            <span v-if="site.latency_ms != null" class="tabular-nums">{{ site.latency_ms }} ms</span>
          </li>
        </ul>
      </details>
      <div v-else-if="family === 4 && node.bt_republish_pending" class="mt-1 text-xs text-muted-foreground">
        宝塔 未拨测
      </div>
    </div>
  </div>
  <span v-else>-</span>
</template>
