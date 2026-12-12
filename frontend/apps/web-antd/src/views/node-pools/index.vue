<script setup lang="ts">
import { computed, shallowRef } from 'vue';
import { RefreshCw } from 'lucide-vue-next';

import { Page } from '@vben/common-ui';

import { Alert, Button, Card, Switch, Table } from 'ant-design-vue';

import {
  regionLabel,
  resourcesApi,
  type ManagedNode,
  type NodePool,
  type NodePoolAllocation,
  type NodePoolCreationTemplate,
  type SystemInfo,
} from '@/api/resources';
import PageState from '@/components/PageState.vue';
import { useResource } from '@/composables/useResource';
import { useRefreshOnReturn } from '@/composables/useRefreshOnReturn';

import NodePoolAllocationEditor from './NodePoolAllocationEditor.vue';
import NodePoolAutomation from './NodePoolAutomation.vue';
import NodePoolInstances from './NodePoolInstances.vue';
import { templateAccountIssue } from './templateAccount';

const columns = [
  { title: '地区', key: 'region' },
  { title: '云账号', key: 'account' },
  { title: '目标台数', dataIndex: 'quota', key: 'quota', align: 'right' as const },
  { title: '创建套餐', key: 'plan' },
  { title: '单台月费上限（美元）', key: 'price' },
];

const poolResource = useResource(resourcesApi.nodePools);
const systemResource = useResource(resourcesApi.system);
const accountsResource = useResource(resourcesApi.cloudAccounts);
const instancesResource = useResource(loadInstances);
const { data, loading, error, reload } = poolResource;
const { data: settings, loading: loadingSettings, error: settingsError } = systemResource;
const { data: instances, loading: loadingInstances, error: instancesError } = instancesResource;
const pool = computed(() => data.value?.items[0] ?? null);
const templates = computed(() => new Map<string, NodePoolCreationTemplate>(
  settings.value?.node_pool_sync?.creation_templates?.map((item) => [item.region, item]),
));
const accounts = computed(() => new Map(
  accountsResource.data.value?.items.map((item) => [item.id, item]),
));
const allocations = computed(() => poolAllocations(pool.value));
const missingTemplateRegions = computed(() => allocations.value
  .filter(({ quota, region }) => quota > 0 && !templates.value.has(region))
  .map(({ region }) => region));
const invalidTemplateRegions = computed(() => {
  if (!accountsResource.data.value || accountsResource.error.value) return [];
  return allocations.value.filter(({ quota, region }) => {
    const template = templates.value.get(region);
    return quota > 0 && template && templateAccountIssue(accounts.value.get(template.cloud_account_id));
  }).map(({ region }) => region);
});
const rows = computed(() => allocations.value.filter(
  (item) => allocations.value.length <= 1
    || item.quota > 0 || (item.used ?? 0) > 0 || templates.value.has(item.region),
));
const quantityOpen = shallowRef(false);
const saving = shallowRef(false);
const permissionError = shallowRef('');

function poolAllocations(current: NodePool | null): readonly NodePoolAllocation[] {
  if (!current) return [];
  if (current.allocations?.length) return current.allocations;
  return [{ region: current.region, quota: current.quota, used: current.used }];
}

async function loadInstances(): Promise<ManagedNode[]> {
  const first = await resourcesApi.nodes(1, 100);
  const items = [...first.items];
  const pageCount = Math.ceil(first.total / Math.max(first.page_size, 1));
  for (let page = 2; page <= pageCount; page += 1) {
    items.push(...(await resourcesApi.nodes(page, 100)).items);
  }
  return items;
}

async function refreshPage() {
  await Promise.all([
    reload(),
    systemResource.reload(),
    accountsResource.reload(),
    instancesResource.reload(),
  ]);
}

const refreshing = computed(() => loading.value || loadingSettings.value
  || accountsResource.loading.value || loadingInstances.value);
useRefreshOnReturn(refreshing, refreshPage);

function updateSettings(saved: SystemInfo) {
  settings.value = saved;
}

function accountLabel(region: string) {
  const id = templates.value.get(region)?.cloud_account_id;
  if (!id) return '—';
  const account = accounts.value.get(id);
  if (!account) return '账号未读取';
  return account.enabled ? account.name : `${account.name}（已停用）`;
}

function showSavedPool(saved: NodePool) {
  data.value = { items: [saved], total: 1, page: 1, page_size: data.value?.page_size ?? 20 };
}

async function updatePermission(checked: unknown) {
  const id = pool.value?.id;
  if (typeof checked !== 'boolean' || saving.value || quantityOpen.value || !id) return;
  saving.value = true;
  permissionError.value = '';
  try {
    showSavedPool(await resourcesApi.updateNodePool(id, { allow_create: checked }));
  } catch (caught) {
    permissionError.value = caught instanceof Error ? caught.message : '服务器创建权限保存失败';
  } finally {
    saving.value = false;
  }
}
</script>

<template>
  <Page title="服务器表">
    <template #title><h1 class="mb-2 text-lg font-semibold">服务器表</h1></template>
    <template #extra>
      <Button
        title="刷新服务器表"
        aria-label="刷新服务器表"
        :disabled="refreshing || saving || quantityOpen"
        @click="refreshPage"
      >
        <template #icon><RefreshCw :size="16" /></template>
      </Button>
    </template>

    <div class="space-y-4">
      <Card>
        <template #title><h2 class="font-semibold">地区配置</h2></template>
        <template #extra>
          <Button
            type="primary"
            aria-label="设置台数"
            :disabled="loading || !!error || saving"
            @click="quantityOpen = true"
          >
            设置台数
          </Button>
        </template>

        <PageState :loading="loading" :error="error" @retry="reload">
          <Alert class="mb-4" type="info" show-icon message="套餐来自创建模板。当前版本未提供单台月费上限设置。" />
          <Table
            :columns="columns"
            :data-source="rows"
            :pagination="false"
            :locale="{ emptyText: '暂无地区配置' }"
            :scroll="{ x: 'max-content' }"
            row-key="region"
          >
            <template #bodyCell="{ column, record }">
              <strong v-if="column.key === 'region'">{{ regionLabel(record.region) }}</strong>
              <span v-else-if="column.key === 'account'">{{ accountLabel(record.region) }}</span>
              <span v-else-if="column.key === 'plan'">{{ templates.get(record.region)?.plan_id || '—' }}</span>
              <span v-else-if="column.key === 'price'" class="text-muted-foreground">—</span>
            </template>
          </Table>
        </PageState>
      </Card>

      <NodePoolAutomation
        :settings="settings"
        :loading="loadingSettings"
        :error="settingsError"
        :missing-template-regions="missingTemplateRegions"
        :invalid-template-regions="invalidTemplateRegions"
        @retry="systemResource.reload"
        @saved="updateSettings"
      >
        <template #permission>
          <div class="grid items-center justify-items-start gap-x-4 gap-y-2 sm:grid-cols-[16rem_minmax(0,1fr)]">
            <div>
              <p class="font-medium">允许创建服务器</p>
              <p class="text-xs text-muted-foreground">同时适用于手动创建和调度创建。</p>
            </div>
            <Switch
              aria-label="允许创建服务器"
              :checked="pool?.allow_create ?? Boolean(pool)"
              :disabled="loading || saving || quantityOpen || !!error || !pool"
              :loading="saving"
              @change="updatePermission"
            />
          </div>
          <Alert v-if="permissionError" class="mb-3" type="error" :message="permissionError" show-icon />
        </template>
      </NodePoolAutomation>

      <NodePoolInstances
        :nodes="instances"
        :loading="loadingInstances"
        :error="instancesError"
        @retry="instancesResource.reload"
      />
    </div>

    <NodePoolAllocationEditor
      v-model:open="quantityOpen"
      :pool="pool"
      :template-regions="[...templates.keys()]"
      @saved="showSavedPool"
    />
  </Page>
</template>
