<script setup lang="ts">
import { computed, shallowRef } from 'vue';
import { Plus, RefreshCw } from 'lucide-vue-next';

import { Page } from '@vben/common-ui';

import { Alert, Button, Card, InputNumber, Modal, Select, Space, Switch, Table } from 'ant-design-vue';

import {
  SUPPORTED_REGIONS,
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

import NodePoolAllocationEditor from './NodePoolAllocationEditor.vue';
import NodePoolAutomation from './NodePoolAutomation.vue';
import NodePoolInstances from './NodePoolInstances.vue';

const columns = [
  { title: '地区', key: 'region' },
  { title: '云账号', key: 'account' },
  { title: '目标台数', dataIndex: 'quota', key: 'quota', align: 'right' as const },
  { title: '创建套餐', key: 'plan' },
  { title: '单台月费上限（美元）', key: 'price' },
  { title: '操作', key: 'actions' },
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
const accountNames = computed(() => new Map(
  accountsResource.data.value?.items.map((item) => [item.id, item.name]),
));
const allocations = computed(() => poolAllocations(pool.value));
const rows = computed(() => allocations.value.filter(
  (item) => allocations.value.length <= 1
    || item.quota > 0 || (item.used ?? 0) > 0 || templates.value.has(item.region),
));
const availableRegions = computed(() => {
  const shown = new Set(rows.value.map(({ region }) => region));
  return SUPPORTED_REGIONS
    .filter((region) => !shown.has(region))
    .map((region) => ({ label: regionLabel(region), value: region }));
});

const bulkOpen = shallowRef(false);
const editing = shallowRef<NodePoolAllocation | 'new' | null>(null);
const removing = shallowRef<NodePoolAllocation | null>(null);
const draftRegion = shallowRef<string>();
const draftQuota = shallowRef<number | undefined>(1);
const saving = shallowRef(false);
const dialogError = shallowRef('');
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

function updateSettings(saved: SystemInfo) {
  settings.value = saved;
}

function accountLabel(region: string) {
  const account = templates.value.get(region)?.cloud_account_id;
  return account ? accountNames.value.get(account) ?? '账号未读取' : '—';
}

function openRegion(allocation?: NodePoolAllocation) {
  dialogError.value = '';
  draftRegion.value = allocation?.region;
  draftQuota.value = allocation?.quota ?? 1;
  editing.value = allocation ?? 'new';
}

function openRemove(allocation: NodePoolAllocation) {
  dialogError.value = '';
  removing.value = allocation;
}

function updateDraftQuota(value: unknown) {
  draftQuota.value = typeof value === 'number' ? value : undefined;
}

function canRemove(allocation: NodePoolAllocation, count = allocations.value.length) {
  return count > 1 && (allocation.used ?? 0) === 0;
}

function showSavedPool(saved: NodePool) {
  data.value = { items: [saved], total: 1, page: 1, page_size: data.value?.page_size ?? 20 };
}

async function saveRegion() {
  const region = draftRegion.value;
  const quota = draftQuota.value;
  const minimum = editing.value === 'new' ? 1 : 0;
  if (!region || quota === undefined || !Number.isInteger(quota) || quota < minimum) {
    dialogError.value = `请选择地区，目标台数必须为大于等于 ${minimum} 的整数。`;
    return;
  }

  if (await saveRegionChange(region, quota)) editing.value = null;
}

async function removeRegion() {
  const allocation = removing.value;
  if (!allocation || !canRemove(allocation)) return;
  if (await saveRegionChange(allocation.region)) removing.value = null;
}

async function saveRegionChange(region: string, quota?: number) {
  if (saving.value) return false;
  const previousPoolId = pool.value?.id;
  const previous = allocations.value.find((item) => item.region === region);
  saving.value = true;
  dialogError.value = '';
  try {
    const latest = (await resourcesApi.nodePools()).items[0] ?? null;
    const latestAllocations = poolAllocations(latest);
    const current = latestAllocations.find((item) => item.region === region);
    if (
      latest?.id !== previousPoolId || current?.quota !== previous?.quota
      || (current?.used ?? 0) !== (previous?.used ?? 0)
    ) {
      dialogError.value = '地区配置或使用情况已变化，请关闭弹窗并刷新地址池后再试。';
      return false;
    }
    if (quota === undefined && (!current || !canRemove(current, latestAllocations.length))) {
      dialogError.value = '至少保留一个地区，且只能移除没有占用节点的地区。';
      return false;
    }

    const next = latestAllocations
      .filter((item) => quota !== undefined || item.region !== region)
      .map((item) => ({
        region: item.region,
        quota: item.region === region ? quota ?? item.quota : item.quota,
      }));
    if (quota !== undefined && !current) next.push({ region, quota });

    showSavedPool(latest
      ? await resourcesApi.updateNodePool(latest.id, { allocations: next })
      : await resourcesApi.createNodePool({ allocations: next }));
    return true;
  } catch (caught) {
    dialogError.value = caught instanceof Error ? caught.message : '地区配置保存失败';
    return false;
  } finally {
    saving.value = false;
  }
}

async function updatePermission(checked: unknown) {
  const id = pool.value?.id;
  if (typeof checked !== 'boolean' || saving.value || !id) return;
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
  <Page title="地址池">
    <template #title><h1 class="mb-2 text-lg font-semibold">地址池</h1></template>
    <template #extra>
      <Button
        title="刷新地址池"
        aria-label="刷新地址池"
        :disabled="saving || bulkOpen || editing !== null || removing !== null"
        @click="refreshPage"
      >
        <template #icon><RefreshCw :size="16" /></template>
      </Button>
    </template>

    <div class="space-y-4">
      <Card>
        <template #title><h2 class="font-semibold">地区配置</h2></template>
        <template #extra>
          <Space wrap>
            <Button aria-label="批量地区分配" :disabled="loading || !!error || saving" @click="bulkOpen = true">
              地区分配
            </Button>
            <Button
              type="primary"
              :disabled="loading || !!error || saving || !availableRegions.length"
              @click="openRegion()"
            >
              <template #icon><Plus :size="16" /></template>
              添加地区
            </Button>
          </Space>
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
              <Space v-else-if="column.key === 'actions'" size="small" wrap>
                <Button
                  size="small"
                  :disabled="saving"
                  :aria-label="`编辑地区 ${regionLabel(record.region)}`"
                  @click="openRegion(record as NodePoolAllocation)"
                >
                  编辑地区
                </Button>
                <Button
                  size="small"
                  :disabled="saving || !canRemove(record as NodePoolAllocation)"
                  :aria-label="`移除地区 ${regionLabel(record.region)}`"
                  :title="!canRemove(record as NodePoolAllocation) ? '已有节点或仅剩一个地区时无法移除' : undefined"
                  @click="openRemove(record as NodePoolAllocation)"
                >
                  移除地区
                </Button>
              </Space>
            </template>
          </Table>
        </PageState>
      </Card>

      <NodePoolAutomation
        :settings="settings"
        :loading="loadingSettings"
        :error="settingsError"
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
              :disabled="loading || saving || !!error || !pool"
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

    <NodePoolAllocationEditor v-model:open="bulkOpen" :pool="pool" @saved="reload" />
    <Modal
      :open="editing !== null"
      :title="editing === 'new' ? '添加地区' : '编辑地区'"
      :confirm-loading="saving"
      :closable="!saving"
      :mask-closable="!saving"
      :keyboard="!saving"
      :cancel-button-props="{ disabled: saving }"
      cancel-text="取消"
      ok-text="保存"
      @ok="saveRegion"
      @cancel="editing = null"
    >
      <div class="space-y-4">
        <template v-if="editing === 'new'">
          <div>地区</div>
          <Select v-model:value="draftRegion" aria-label="地区" class="w-full" placeholder="选择地区" :options="availableRegions" show-search option-filter-prop="label" />
        </template>
        <div v-else-if="editing">{{ regionLabel(editing.region) }}</div>
        <div>
          <div class="mb-2">目标台数</div>
          <InputNumber :value="draftQuota" aria-label="地区目标台数" :min="editing === 'new' ? 1 : 0" :precision="0" class="w-full" @update:value="updateDraftQuota" />
        </div>
        <Alert
          v-if="editing && editing !== 'new' && draftQuota !== undefined && draftQuota < (editing.used ?? 0)"
          type="warning"
          message="目标低于当前占用台数。启用数量对齐后，符合条件的服务器可能被缩容。"
          show-icon
        />
        <Alert v-if="dialogError" type="error" :message="dialogError" show-icon />
      </div>
    </Modal>
    <Modal
      :open="removing !== null"
      title="移除地区"
      :confirm-loading="saving"
      :closable="!saving"
      :mask-closable="!saving"
      :keyboard="!saving"
      :cancel-button-props="{ disabled: saving }"
      cancel-text="取消"
      ok-text="移除地区"
      @ok="removeRegion"
      @cancel="removing = null"
    >
      <p v-if="removing">移除 {{ regionLabel(removing.region) }} 的配置。已有占用节点的地区无法移除。</p>
      <Alert v-if="dialogError" type="error" :message="dialogError" show-icon />
    </Modal>
  </Page>
</template>
