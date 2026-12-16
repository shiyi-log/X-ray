<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue';
import { useRouter } from 'vue-router';
import { Eye, MapPin, Play, Plus, RefreshCw, RotateCw, Square, Trash2 } from 'lucide-vue-next';

import { Page } from '@vben/common-ui';

import {
  Alert, Button, Card, Descriptions, Form, Input, Modal, Select, Space, Switch, Table, Tag,
} from 'ant-design-vue';

import {
  resourcesApi,
  regionLabel,
  type ActionPreview,
  type CloudAccount,
  type ManagedNode,
  type NodePool,
} from '@/api/resources';
import { ApiError } from '@/api/request';
import DangerConfirm from '@/components/DangerConfirm.vue';
import PageState from '@/components/PageState.vue';
import StatusBadge from '@/components/StatusBadge.vue';
import { usePaginatedResource } from '@/composables/usePaginatedResource';
import { useRefreshOnReturn } from '@/composables/useRefreshOnReturn';
import { useVisibleRefresh } from '@/composables/useVisibleRefresh';
import NodePoolAllocationEditor from '@/views/node-pools/NodePoolAllocationEditor.vue';

import NodeAddresses from './NodeAddresses.vue';
import { googleCheckPolicy } from './googlePolicy';
import { useCreationRegions } from './useCreationRegions';

const FormItem = Form.Item;
const DescriptionItem = Descriptions.Item;
const columns = [
  { title: '服务器', dataIndex: 'name', key: 'name' },
  { title: 'IP 与连通性检查', key: 'ip' },
  { title: '运行状态', key: 'runtime_status' },
  { title: '流量统计', key: 'traffic' },
  { title: '操作', key: 'actions' },
];

const providerLabels: Record<string, string> = {
  aws_lightsail: 'AWS Lightsail',
  aliyun_swas: '阿里云 SWAS',
};
const knownRuntimeStates = new Set([
  'ACTIVE', 'CREATING', 'DELETED', 'DELETING', 'ERROR', 'FAILED', 'PENDING',
  'PRESENT', 'PROVISIONED', 'READY', 'REBOOTED', 'REBOOTING', 'RECONCILIATION',
  'RESERVED', 'RUNNING', 'SHUTTING_DOWN', 'STARTING', 'STOPPED', 'STOPPED_BY_USER', 'STOPPING',
  'TERMINATED', 'TERMINATING', 'UNKNOWN',
  'NOT_FOUND', 'UNVERIFIED',
]);

function providerLabel(provider: string) {
  return providerLabels[provider] ?? provider;
}

function formatBytes(value?: number) {
  if (!Number.isFinite(value) || value === undefined || value < 0) return '-';
  if (value < 1024) return `${value} B`;
  const units = ['KiB', 'MiB', 'GiB', 'TiB'];
  let amount = value / 1024;
  let unit = 0;
  while (amount >= 1024 && unit < units.length - 1) {
    amount /= 1024;
    unit += 1;
  }
  return `${amount.toFixed(2)} ${units[unit]}`;
}

function runtimeStatus(node: ManagedNode) {
  if (node.observation_error === 'RESOURCE_NOT_FOUND') return 'NOT_FOUND';
  if (node.observation_error) return 'UNVERIFIED';
  const rawState = node.raw_cloud_state?.trim();
  if (rawState) {
    const normalized = rawState.toUpperCase().replace(/[\s-]+/g, '_');
    if (normalized === 'ACTIVE') return 'RUNNING';
    return knownRuntimeStates.has(normalized) ? normalized : 'UNKNOWN';
  }
  if (node.desired_state === 'DELETED' || node.desired_state === 'STOPPED') {
    return node.desired_state;
  }
  const provisioningState = node.provisioning_state?.toUpperCase();
  return provisioningState && knownRuntimeStates.has(provisioningState) ? provisioningState : 'UNKNOWN';
}

function canManageInstance(node: ManagedNode) {
  return Boolean(node.external_id) && node.desired_state !== 'DELETED';
}

function serviceHealth(state: string) {
  if (state === 'HEALTHY') return 'NORMAL';
  if (state === 'UNHEALTHY') return 'ERROR';
  return state;
}

function trafficTotal(node: ManagedNode) {
  if (node.traffic_state !== 'COLLECTED') return '尚未采集';
  return formatBytes(node.traffic_total_bytes);
}

const router = useRouter();
const includeMissingNodes = ref(false);
const { data, loading, error, reload, reset, pagination } = usePaginatedResource(
  (page, size) => resourcesApi.nodes(page, size, includeMissingNodes.value),
);
watch(includeMissingNodes, reset);
useRefreshOnReturn(loading, reload);
const open = ref(false);
const allocationOpen = ref(false);
const allocationLoading = ref(false);
const allocationPool = ref<NodePool | null>(null);
const allocationError = ref('');
const saving = ref(false);
const formError = ref('');
const actionError = ref('');
const statusRefreshNotice = ref('');
const statusRefreshError = ref('');
const statusRefreshing = ref(false);
const busyAction = ref('');
const accounts = ref<CloudAccount[]>([]);
const form = reactive({ account_id: '', region: '', plan_id: '', image_id: '' });
const missingNodeCount = computed(() => data.value?.missing_count ?? 0);
const empty = computed(() => !data.value?.items.length);
const emptyText = computed(() => missingNodeCount.value && !includeMissingNodes.value
  ? '云端已确认不存在的服务器已隐藏'
  : '暂无服务器');
const accountOptions = computed(() => accounts.value.map((item) => ({
  label: item.enabled ? item.name : `${item.name}（已停用）`,
  value: item.id,
  disabled: !item.enabled,
})));
const regionAllocations = ref<{ region: string; available: number }[]>([]);
const poolGateState = ref<'loading' | 'ready' | 'disabled' | 'unconfigured'>('loading');
const { regionOptions, loadingRegions, failedRegions, retryRegions } = useCreationRegions(
  () => open.value && poolGateState.value === 'ready'
    && accounts.value.some((item) => item.id === form.account_id && item.enabled)
    ? form.account_id : '',
  regionAllocations,
);

const detailOpen = ref(false);
const detailLoading = ref(false);
const detailError = ref('');
const selectedNode = ref<ManagedNode | null>(null);
const dangerOpen = ref(false);
const dangerBusy = ref(false);
const dangerErrorMessage = ref('');
const deletePreview = ref<ActionPreview | null>(null);

useVisibleRefresh(
  (signal) => resourcesApi.nodes(
    pagination.value.current, pagination.value.pageSize, includeMissingNodes.value, signal,
  ),
  (snapshot) => {
    if (pagination.value.current > 1 && !snapshot.items.length) {
      void reload();
      return;
    }
    data.value = snapshot;
    error.value = '';
  },
  () => Boolean(
    loading.value || detailLoading.value || statusRefreshing.value || busyAction.value ||
    open.value || allocationOpen.value || dangerOpen.value,
  ),
  // 缓存页切回由 useRefreshOnReturn 补刷，避免重复请求。
  { refreshOnActivate: false },
);

watch(data, (snapshot) => {
  if (!detailOpen.value || detailLoading.value || !selectedNode.value) return;
  const updated = snapshot?.items.find((item) => item.id === selectedNode.value?.id);
  if (updated) selectedNode.value = updated;
});

let formRequest = 0;

async function openCreate() {
  const request = ++formRequest;
  poolGateState.value = 'loading';
  open.value = true;
  formError.value = '';
  form.account_id = '';
  form.region = '';
  form.plan_id = '';
  form.image_id = '';
  accounts.value = [];
  regionAllocations.value = [];
  try {
    const [page, pools] = await Promise.all([
      resourcesApi.cloudAccounts(),
      resourcesApi.nodePools(),
    ]);
    if (request !== formRequest || !open.value) return;
    accounts.value = page.items;
    const pool = pools.items[0];
    if (!pool) {
      poolGateState.value = 'unconfigured';
      return;
    }
    regionAllocations.value = (pool.allocations?.length
      ? pool.allocations
      : [{ region: pool.region, quota: pool.quota, used: pool.used, available: pool.available }])
      .map((allocation) => ({
        region: allocation.region,
        available: allocation.available ?? Math.max(allocation.quota - (allocation.used ?? 0), 0),
      }));
    poolGateState.value = pool.allow_create === false ? 'disabled' : 'ready';
  } catch (caught) {
    if (request !== formRequest || !open.value) return;
    formError.value = caught instanceof Error ? caught.message : '云账号加载失败';
    poolGateState.value = 'unconfigured';
  }
}

async function openAllocationEditor() {
  open.value = false;
  allocationLoading.value = true;
  allocationError.value = '';
  try {
    const page = await resourcesApi.nodePools();
    allocationPool.value = page.items[0] ?? null;
    allocationOpen.value = true;
  } catch (caught) {
    allocationError.value = caught instanceof Error ? caught.message : '目标台数加载失败';
  } finally {
    allocationLoading.value = false;
  }
}

async function allocationSaved() {
  try {
    const page = await resourcesApi.nodePools();
    allocationPool.value = page.items[0] ?? null;
  } catch {
    allocationError.value = '目标台数已保存，重新读取配置失败';
  }
}

async function refreshCloudStatuses() {
  if (statusRefreshing.value) return;
  statusRefreshNotice.value = '';
  statusRefreshError.value = '';
  statusRefreshing.value = true;
  try {
    const firstPage = await resourcesApi.nodes(1, 100);
    const allNodes = [...firstPage.items];
    const pageCount = Math.ceil(firstPage.total / firstPage.page_size);
    for (let page = 2; page <= pageCount; page += 1) {
      const nextPage = await resourcesApi.nodes(page, 100);
      allNodes.push(...nextPage.items);
    }
    const targets = allNodes.filter(
      (node) => Boolean(node.external_id) && node.desired_state !== 'DELETED',
    );
    if (!targets.length) {
      statusRefreshNotice.value = '没有可检查的云端服务器';
      return;
    }
    const results = await Promise.allSettled(
      targets.map((node) => resourcesApi.refreshNodeStatus(node.id)),
    );
    const accepted = results.filter((result) => result.status === 'fulfilled').length;
    const failed = results.length - accepted;
    if (failed) {
      statusRefreshError.value = `${accepted} 台已提交，${failed} 台提交失败`;
    } else {
      statusRefreshNotice.value = `已提交 ${accepted} 台服务器的云端状态更新。列表每 30 秒自动刷新，进度可在操作中心查看。`;
    }
  } catch (caught) {
    statusRefreshError.value = caught instanceof Error ? caught.message : '读取服务器列表失败';
  } finally {
    statusRefreshing.value = false;
  }
}

function accountChanged() {
  form.region = '';
  formError.value = '';
}

async function createNode() {
  if (saving.value) return;
  if (poolGateState.value === 'disabled') {
    formError.value = '请在服务器表的自动调度中开启「允许创建服务器」。';
    return;
  }
  if (poolGateState.value !== 'ready') {
    formError.value = '请先设置地区和目标台数。';
    return;
  }
  const selectedRegion = regionOptions.value.find((option) => option.value === form.region);
  if (!selectedRegion || selectedRegion.disabled) {
    formError.value = selectedRegion?.reason
      ? `${form.region} 暂不可创建：${selectedRegion.reason}`
      : '所选地区未分配或已无可用额度';
    return;
  }
  saving.value = true;
  formError.value = '';
  try {
    const result = await resourcesApi.createNode({ ...form }, crypto.randomUUID());
    open.value = false;
    await router.push(`/operations/${result.operation_id}`);
  } catch (caught) {
    formError.value = caught instanceof Error ? caught.message : '提交失败';
  } finally {
    saving.value = false;
  }
}

async function submitNodeAction(node: ManagedNode, action: 'start' | 'stop' | 'reboot') {
  if (busyAction.value) return;
  actionError.value = '';
  busyAction.value = `${action}:${node.id}`;
  try {
    const accepted = await resourcesApi.nodeAction(node.id, action);
    await router.push(`/operations/${accepted.operation_id}`);
  } catch (caught) {
    actionError.value = caught instanceof Error ? caught.message : '操作提交失败';
  } finally {
    busyAction.value = '';
  }
}

async function openDetails(node: ManagedNode) {
  selectedNode.value = node;
  detailOpen.value = true;
  detailLoading.value = true;
  detailError.value = '';
  try {
    selectedNode.value = await resourcesApi.nodeDetail(node.id);
  } catch (caught) {
    detailError.value = caught instanceof Error ? caught.message : '服务器详情加载失败';
  } finally {
    detailLoading.value = false;
  }
}

async function refreshDeletePreview() {
  if (!selectedNode.value) return;
  dangerErrorMessage.value = '';
  try {
    deletePreview.value = await resourcesApi.createPreview({
      kind: 'node.delete',
      target_id: selectedNode.value.id,
      params: {},
    });
  } catch (caught) {
    deletePreview.value = null;
    dangerErrorMessage.value = caught instanceof Error ? caught.message : '删除预览失败';
  }
}

async function openDelete(node: ManagedNode) {
  selectedNode.value = node;
  deletePreview.value = null;
  dangerOpen.value = true;
  await refreshDeletePreview();
}

async function confirmDelete(payload: {
  preview_id: string;
  confirmation: string;
  idempotency_key: string;
}) {
  if (!selectedNode.value || dangerBusy.value) return;
  dangerBusy.value = true;
  dangerErrorMessage.value = '';
  try {
    const accepted = await resourcesApi.nodeAction(
      selectedNode.value.id,
      'delete',
      { preview_id: payload.preview_id, confirmation: payload.confirmation },
      payload.idempotency_key,
    );
    dangerOpen.value = false;
    await router.push(`/operations/${accepted.operation_id}`);
  } catch (caught) {
    if (caught instanceof ApiError && caught.status === 409) {
      await refreshDeletePreview();
      if (deletePreview.value) {
        dangerErrorMessage.value = '原预览已失效，请核对新预览后再次确认。';
      }
    } else {
      dangerErrorMessage.value = caught instanceof Error ? caught.message : '删除操作提交失败';
    }
  } finally {
    dangerBusy.value = false;
  }
}

function closeDelete() {
  dangerOpen.value = false;
  deletePreview.value = null;
  selectedNode.value = null;
  dangerErrorMessage.value = '';
}
</script>

<template>
  <Page title="服务器管理" description="服务器状态、流量与操作">
    <template #title><h1 class="mb-2 text-lg font-semibold">服务器管理</h1></template>
    <template #extra>
      <Space>
        <Button title="刷新列表" aria-label="刷新列表" @click="reload">
          <template #icon><RefreshCw :size="16" /></template>
        </Button>
        <Button :loading="statusRefreshing" @click="refreshCloudStatuses">
          <template #icon><RotateCw :size="16" /></template>
          更新状态
        </Button>
        <Button :loading="allocationLoading" @click="openAllocationEditor">
          <template #icon><MapPin :size="16" /></template>
          设置台数
        </Button>
        <Button type="primary" @click="openCreate">
          <template #icon><Plus :size="16" /></template>
          创建服务器
        </Button>
        <Space v-if="missingNodeCount || includeMissingNodes" size="small">
          <Switch v-model:checked="includeMissingNodes" aria-label="显示已不存在服务器" />
          <span>显示已不存在（{{ missingNodeCount }}）</span>
        </Space>
      </Space>
    </template>
    <Alert v-if="actionError" class="mb-4" type="error" show-icon :message="actionError" role="alert" />
    <Alert v-if="allocationError" class="mb-4" type="error" show-icon :message="allocationError" />
    <Alert v-if="statusRefreshNotice" class="mb-4" type="info" show-icon :message="statusRefreshNotice" />
    <Alert v-if="statusRefreshError" class="mb-4" type="warning" show-icon :message="statusRefreshError" />
    <Card>
      <PageState :loading="loading" :error="error" :empty="empty" :empty-text="emptyText" @retry="reload">
        <Table :columns="columns" :data-source="data?.items ?? []" :pagination="pagination" :scroll="{ x: 'max-content' }" row-key="id">
          <template #bodyCell="{ column, record }">
            <template v-if="column.key === 'name'">
              <strong>{{ record.name }}</strong>
              <div class="text-xs text-muted-foreground">{{ providerLabel(record.provider) }} · {{ regionLabel(record.region) }}</div>
            </template>
            <NodeAddresses v-else-if="column.key === 'ip'" :node="record as ManagedNode" />
            <Space v-else-if="column.key === 'runtime_status'" direction="vertical" size="small">
              <StatusBadge :value="runtimeStatus(record as ManagedNode)" />
              <Tag v-if="record.health_state === 'UNHEALTHY'" color="error">服务异常</Tag>
            </Space>
            <div v-else-if="column.key === 'traffic'" :title="record.traffic_sampled_at || undefined">
              <strong>{{ trafficTotal(record as ManagedNode) }}</strong>
              <div v-if="record.traffic_state === 'COLLECTED'" class="text-xs text-muted-foreground">
                上行 {{ formatBytes(record.traffic_upload_bytes) }} · 下行 {{ formatBytes(record.traffic_download_bytes) }}
              </div>
            </div>
            <Space v-else-if="column.key === 'actions'" wrap size="small">
              <Button type="link" :disabled="Boolean(busyAction) || !canManageInstance(record as ManagedNode)" :title="canManageInstance(record as ManagedNode) ? '启动服务器' : '服务器尚无可操作的云实例'" :loading="busyAction === `start:${record.id}`" @click="submitNodeAction(record as ManagedNode, 'start')">
                <template #icon><Play :size="14" /></template>
                启动
              </Button>
              <Button type="link" :disabled="Boolean(busyAction) || !canManageInstance(record as ManagedNode)" :title="canManageInstance(record as ManagedNode) ? '停止服务器' : '服务器尚无可操作的云实例'" :loading="busyAction === `stop:${record.id}`" @click="submitNodeAction(record as ManagedNode, 'stop')">
                <template #icon><Square :size="14" /></template>
                停止
              </Button>
              <Button type="link" :disabled="Boolean(busyAction) || !canManageInstance(record as ManagedNode)" :title="canManageInstance(record as ManagedNode) ? '重启服务器' : '服务器尚无可操作的云实例'" :loading="busyAction === `reboot:${record.id}`" @click="submitNodeAction(record as ManagedNode, 'reboot')">
                <template #icon><RotateCw :size="14" /></template>
                重启
              </Button>
              <Button type="link" :disabled="Boolean(busyAction)" @click="openDetails(record as ManagedNode)">
                <template #icon><Eye :size="14" /></template>
                详情
              </Button>
              <Button type="link" danger :disabled="Boolean(busyAction) || dangerBusy || !canManageInstance(record as ManagedNode)" :title="canManageInstance(record as ManagedNode) ? '删除服务器' : '服务器尚无可操作的云实例'" @click="openDelete(record as ManagedNode)">
                <template #icon><Trash2 :size="14" /></template>
                删除
              </Button>
            </Space>
          </template>
        </Table>
      </PageState>
    </Card>

    <Modal v-model:open="open" title="创建服务器" :footer="null" :after-close="() => { form.region = ''; }">
      <Form :model="form" layout="vertical" @finish="createNode">
        <Alert v-if="formError" class="mb-4" :message="formError" type="error" show-icon />
        <Alert
          v-if="poolGateState === 'disabled'"
          class="mb-4"
          type="warning"
          show-icon
          message="已禁止创建新服务器"
          description="请在服务器表的自动调度中开启「允许创建服务器」。"
        />
        <Alert
          v-else-if="poolGateState === 'unconfigured'"
          class="mb-4"
          type="info"
          show-icon
          message="尚未设置目标台数"
          description="创建服务器前，请先设置地区和目标台数。"
        />
        <Button
          v-if="poolGateState === 'disabled' || poolGateState === 'unconfigured'"
          class="mb-4"
          type="link"
          @click="openAllocationEditor"
        >
          设置台数
        </Button>
        <FormItem label="云账号" name="account_id" :rules="[{ required: true, message: '请选择云账号' }]">
          <Select v-model:value="form.account_id" :options="accountOptions" aria-label="云账号" :loading="poolGateState === 'loading'" :disabled="poolGateState !== 'ready'" placeholder="请选择" @change="accountChanged" />
        </FormItem>
        <Alert
          v-if="accounts.length && !accounts.some((item) => item.enabled)"
          class="mb-4"
          type="warning"
          show-icon
          message="没有已启用的云账号"
          description="请在云账号页面启用一个账号后再创建服务器。"
        />
        <FormItem label="地区" name="region" :rules="[{ required: true, message: '请选择地区' }]">
          <Select v-model:value="form.region" :options="regionOptions" aria-label="地区" :loading="loadingRegions" :disabled="!form.account_id" placeholder="请选择" />
        </FormItem>
        <Alert
          v-if="failedRegions.length"
          class="mb-4"
          type="warning"
          show-icon
          :message="`暂时无法确认以下地区的创建能力：${failedRegions.map(regionLabel).join('、')}`"
        >
          <template #action>
            <Button size="small" aria-label="重试失败地区" :disabled="loadingRegions" @click="retryRegions">重试</Button>
          </template>
        </Alert>
        <FormItem label="套餐 ID" name="plan_id" :rules="[{ required: true, message: '请输入套餐 ID' }]">
          <Input v-model:value="form.plan_id" aria-label="套餐 ID" />
        </FormItem>
        <FormItem label="镜像 ID" name="image_id" :rules="[{ required: true, message: '请输入镜像 ID' }]">
          <Input v-model:value="form.image_id" aria-label="镜像 ID" />
        </FormItem>
        <Button type="primary" html-type="submit" :loading="saving" :disabled="poolGateState !== 'ready'" block>{{ saving ? '提交中' : '提交创建操作' }}</Button>
      </Form>
    </Modal>

    <NodePoolAllocationEditor
      v-model:open="allocationOpen"
      :pool="allocationPool"
      @saved="allocationSaved"
    />

    <Modal v-model:open="detailOpen" title="服务器详情" :footer="null">
      <PageState :loading="detailLoading" :error="detailError || undefined" @retry="selectedNode && openDetails(selectedNode)">
        <Descriptions v-if="selectedNode" bordered :column="1">
          <DescriptionItem label="服务器">{{ selectedNode.name }}</DescriptionItem>
          <DescriptionItem label="IP 与连通性检查">
            <NodeAddresses :node="selectedNode" />
            <p v-if="selectedNode.bt_republish_pending || selectedNode.bt_checks?.length" class="mt-2 text-xs text-muted-foreground">
              宝塔单点模式每 9 分钟开启一个拨测窗口，山西移动和山西联通交替，每轮使用一个测点。
              启用自动换址后，若 IPv4 明确不可达且通过地址和防火墙校验，系统会从订阅撤下该服务器，立即停机再开机以更换动态 IPv4。
              后续定时拨测确认新 IPv4 仍不可达时，系统会重新校验并再次换址。IPv6 不可达或结果未验证时，不触发换址。
              换址后，应用和 Google 检查通过且新 IPv4 通过宝塔国内复验，才会恢复发布。
            </p>
            <p class="mt-2 text-xs text-muted-foreground">
              Google 检查沿用服务器状态同步的开关和间隔，故障处理独立于每日重启。{{ googleCheckPolicy }}
            </p>
          </DescriptionItem>
          <DescriptionItem label="平台">{{ providerLabel(selectedNode.provider) }}</DescriptionItem>
          <DescriptionItem label="地区">{{ regionLabel(selectedNode.region) }}</DescriptionItem>
          <DescriptionItem label="运行状态"><StatusBadge :value="runtimeStatus(selectedNode)" /></DescriptionItem>
          <DescriptionItem label="健康状态">
            <StatusBadge :value="serviceHealth(selectedNode.health_state)" />
          </DescriptionItem>
          <DescriptionItem label="安全状态"><StatusBadge :value="selectedNode.security_state" /></DescriptionItem>
          <DescriptionItem label="流量统计">
            {{ trafficTotal(selectedNode) }}
            <span v-if="selectedNode.traffic_state === 'COLLECTED'">
              （上行 {{ formatBytes(selectedNode.traffic_upload_bytes) }}，下行 {{ formatBytes(selectedNode.traffic_download_bytes) }}）
            </span>
          </DescriptionItem>
        </Descriptions>
      </PageState>
    </Modal>

    <DangerConfirm
      :open="dangerOpen"
      :preview="deletePreview"
      :busy="dangerBusy"
      :error-message="dangerErrorMessage"
      title="确认删除服务器"
      description="删除操作会作用于当前服务器，并在操作中心显示执行结果。"
      @close="closeDelete"
      @refresh="refreshDeletePreview"
      @confirm="confirmDelete"
    />
  </Page>
</template>
