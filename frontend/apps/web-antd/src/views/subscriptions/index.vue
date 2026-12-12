<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue';
import { Ellipsis, KeyRound, Plus, RefreshCw, Settings2, ShieldX } from 'lucide-vue-next';
import { RouterLink, useRoute, useRouter } from 'vue-router';

import { Page } from '@vben/common-ui';
import { Alert, Button, Card, Dropdown, Input, Menu, Modal, Space, Table, Tag } from 'ant-design-vue';

import {
  resourcesApi,
  type AccessProfile,
  type ActionPreview,
  type Page as PageResult,
  type SecretDelivery as SecretDeliveryValue,
  type Subscription,
  type SubscriptionToken,
} from '@/api/resources';
import { ApiError } from '@/api/request';
import DangerConfirm from '@/components/DangerConfirm.vue';
import PageState from '@/components/PageState.vue';
import SecretDelivery from '@/components/SecretDelivery.vue';
import StatusBadge from '@/components/StatusBadge.vue';
import { useResource } from '@/composables/useResource';
import { useVisibleRefresh } from '@/composables/useVisibleRefresh';
import SubscriptionConfiguration from './SubscriptionConfiguration.vue';
import SubscriptionEditor from './SubscriptionEditor.vue';

const editorOpen = ref(false);
const editorId = ref<string>();
function openEditor(id?: string) { editorId.value = id; editorOpen.value = true; }
const router = useRouter();
const route = useRoute();
const configurationOpen = computed(() => route?.name === 'subscriptions' && route.query.config === 'templates');

function setConfiguration(open: boolean) {
  void router.replace({ name: 'subscriptions', query: { ...route.query, config: open ? 'templates' : undefined } });
}

type PoolRow = { id: string; name: string } & (
  | { subscription: Subscription; profile: null }
  | { subscription: null; profile: AccessProfile }
);

const page = ref(1);
const search = ref('');
const query = ref('');
// 待签发快照可能滞后，已在其他页确认签发的记录也应过滤。
const issuedProfileIds = reactive(new Set<string>());
const loadSubscriptions = (signal?: AbortSignal) =>
  resourcesApi.subscriptions(page.value, query.value, signal);
const { data, loading, error, reload } = useResource(loadSubscriptions);
watch(data, (result) => {
  for (const item of result?.items ?? []) issuedProfileIds.add(item.profile_id);
}, { flush: 'sync' });
const {
  data: pending,
  loading: profilesLoading,
  error: profilesError,
  reload: reloadProfiles,
} = useResource(loadPendingProfiles);
const poolLoading = computed(() => loading.value || profilesLoading.value);
const poolError = computed(() => error.value || (data.value?.total ? '' : profilesError.value));
const matchingPending = computed(() => {
  if (profilesError.value) return [];
  const normalized = query.value.toLowerCase();
  return (pending.value || []).filter((profile) =>
    !issuedProfileIds.has(profile.id) && profile.name.toLowerCase().includes(normalized));
});
const pageSize = computed(() => data.value?.page_size || 25);
const poolTotal = computed(() => (data.value?.total || 0) + matchingPending.value.length);
const rows = computed<PoolRow[]>(() => {
  if (!data.value) return [];
  const { items, total } = data.value;
  const start = Math.max(0, (data.value.page - 1) * pageSize.value - total);
  const pendingSlice = matchingPending.value.slice(start, start + pageSize.value - items.length);
  return [
    ...items.map((subscription) => ({
      id: subscription.profile_id, name: subscription.profile_name, subscription, profile: null,
    })),
    ...pendingSlice.map((profile) => ({ id: profile.id, name: profile.name, subscription: null, profile })),
  ];
});
const issuingProfileId = ref('');

async function loadPendingProfiles(signal?: AbortSignal): Promise<AccessProfile[]> {
  const first = await resourcesApi.accessProfiles(1, 100, signal);
  const profiles = new Map(first.items.map((profile) => [profile.id, profile]));
  const pageCount = Math.ceil(first.total / Math.max(1, first.page_size));
  for (let current = 2; current <= pageCount; current += 1) {
    signal?.throwIfAborted();
    const result = await resourcesApi.accessProfiles(current, first.page_size, signal);
    for (const profile of result.items) profiles.set(profile.id, profile);
  }
  return [...profiles.values()].filter((profile) => !profile.subscription_id);
}

async function clampPoolPage() {
  if (poolError.value) return;
  const lastPage = Math.max(1, Math.ceil(poolTotal.value / pageSize.value));
  if (page.value > lastPage) {
    page.value = lastPage;
    await reload();
  }
}

async function refreshPool() {
  await Promise.all([reload(), reloadProfiles()]);
  await clampPoolPage();
}

function closeEditor() {
  editorOpen.value = false;
  void refreshPool();
}

async function pageChanged(value: {current?: number}) {
  const previousIssuedTotal = data.value?.total;
  page.value = value.current || 1;
  await reload();
  if (!error.value && data.value?.total !== previousIssuedTotal) {
    await reloadProfiles();
  }
  await clampPoolPage();
}

function searchSubscriptions(value: string) {
  page.value = 1;
  query.value = value.trim();
  void reload();
}

function usage(row: PoolRow) {
  const policy = row.subscription?.policy ?? row.profile;
  if (!policy?.usage_updated_at) return '尚未采集';
  const bytes = (policy.upload_bytes ?? 0) + (policy.download_bytes ?? 0);
  return `${(bytes / 2 ** 30).toFixed(3)} GiB`;
}

function rowStatus(row: PoolRow) {
  const { subscription, profile } = row;
  if (!subscription) return profile.status === 'ACTIVE' ? 'NOT_ISSUED' : profile.status;
  if (subscription.profile_status && subscription.profile_status !== 'ACTIVE') {
    return subscription.profile_status;
  }
  return subscription.status === 'ACTIVE'
    ? subscription.current_token_status || subscription.status
    : subscription.status;
}
const delivery = ref<SecretDeliveryValue | null>(null);
const selectedRevoke = ref<{ subscription: Subscription; token: SubscriptionToken } | null>(null);
const preview = ref<ActionPreview | null>(null);
const dangerOpen = ref(false);
const dangerBusy = ref(false);
const dangerErrorMessage = ref('');
const actionError = ref('');
const deleted = ref<{
  name: string;
  operationId: string;
  issued: boolean;
  unconfirmedNodes: number;
} | null>(null);
const hasUnconfirmedNodes = computed(() => (deleted.value?.unconfirmedNodes ?? 0) > 0);
const linkTarget = ref<Subscription | null>(null);

function openLinks(item: Subscription) {
  deleted.value = null;
  linkTarget.value = item;
}
const busyAction = ref('');
const expandedRows = ref<string[]>([]);
const tokenResults = ref<Record<string, PageResult<SubscriptionToken>>>({});
const tokenPages = ref<Record<string, number>>({});
const tokenLoading = ref<Record<string, boolean>>({});

useVisibleRefresh(
  (signal) => Promise.all([loadSubscriptions(signal), loadPendingProfiles(signal)]),
  ([issued, profiles]) => {
    data.value = issued;
    pending.value = profiles;
    error.value = '';
    profilesError.value = '';
    void clampPoolPage();
  },
  () => Boolean(
    poolLoading.value || busyAction.value || issuingProfileId.value ||
    editorOpen.value || configurationOpen.value || linkTarget.value || delivery.value ||
    dangerOpen.value || dangerBusy.value || Object.values(tokenLoading.value).some(Boolean),
  ),
);
const tokenColumns = [
  { title: 'Token', key: 'token_epoch', dataIndex: 'token_epoch' },
  { title: '状态', key: 'status', dataIndex: 'status' },
  { title: '创建时间', key: 'created_at', dataIndex: 'created_at' },
  { title: '失效时间', key: 'revoked_at', dataIndex: 'revoked_at' },
  { title: '操作', key: 'actions' },
];
const columns = [
  { title: '订阅名称', key: 'name', dataIndex: 'name', width: 220 },
  { title: '状态', key: 'status', width: 110 },
  { title: '流量用量', key: 'usage', width: 115 },
  { title: '节点核对', key: 'node_counts' },
  { title: '发布版本', key: 'revision', width: 140 },
  { title: '操作', key: 'actions', width: 250 },
];

async function rotate(item: Subscription) {
  if (busyAction.value) return;
  actionError.value = '';
  deleted.value = null;
  busyAction.value = `rotate:${item.id}`;
  try {
    delivery.value = await resourcesApi.rotateSubscription(item.id);
    linkTarget.value = null;
    if (expandedRows.value.includes(item.profile_id)) {
      tokenPages.value = { ...tokenPages.value, [item.id]: 1 };
      await loadTokens(item.id, 1);
    }
    await reload();
  } catch (caught) {
    linkTarget.value = null;
    actionError.value = caught instanceof Error ? caught.message : '轮换失败';
  } finally {
    busyAction.value = '';
  }
}

async function publish(item: Subscription) {
  if (busyAction.value) return;
  deleted.value = null;
  actionError.value = '';
  busyAction.value = `publish:${item.id}`;
  try {
    await resourcesApi.publishSubscription(item.id);
    await reload();
  } catch (caught) {
    actionError.value = caught instanceof Error ? caught.message : '发布失败';
  } finally {
    busyAction.value = '';
  }
}

function tokensFor(subscriptionId: string) {
  return tokenResults.value[subscriptionId]?.items || [];
}

async function loadTokens(subscriptionId: string, pageNumber = tokenPages.value[subscriptionId] || 1) {
  if (tokenLoading.value[subscriptionId]) return;
  tokenLoading.value = { ...tokenLoading.value, [subscriptionId]: true };
  try {
    const response = await resourcesApi.subscriptionTokens(subscriptionId, pageNumber);
    tokenResults.value = { ...tokenResults.value, [subscriptionId]: response };
    tokenPages.value = { ...tokenPages.value, [subscriptionId]: response.page };
  } catch (caught) {
    actionError.value = caught instanceof Error ? caught.message : 'Token 历史加载失败';
  } finally {
    tokenLoading.value = { ...tokenLoading.value, [subscriptionId]: false };
  }
}

function tokenPageChanged(subscriptionId: string, pageNumber: number) {
  tokenPages.value = { ...tokenPages.value, [subscriptionId]: pageNumber };
  void loadTokens(subscriptionId, pageNumber);
}

async function issueProfile(profile: AccessProfile) {
  if (issuingProfileId.value || busyAction.value) return;
  actionError.value = '';
  deleted.value = null;
  issuingProfileId.value = profile.id;
  try {
    delivery.value = await resourcesApi.issueSubscription(profile.id);
    await refreshPool();
  } catch (caught) {
    actionError.value = caught instanceof Error ? caught.message : 'Token 签发失败';
  } finally {
    issuingProfileId.value = '';
  }
}

async function expandedChanged(expanded: boolean, row: PoolRow) {
  if (!row.subscription) return;
  expandedRows.value = expanded
    ? [...new Set([...expandedRows.value, row.id])]
    : expandedRows.value.filter((id) => id !== row.id);
  if (expanded) await loadTokens(row.subscription.id);
}

async function toggleTokens(row: PoolRow) {
  await expandedChanged(!expandedRows.value.includes(row.id), row);
}

async function deletePoolEntry(row: PoolRow) {
  if (busyAction.value || issuingProfileId.value || poolLoading.value) return;
  busyAction.value = `delete:${row.id}`;
  deleted.value = null;
  actionError.value = '';
  const target = row.subscription
    ? { subscriptionId: row.subscription.id }
    : { profileId: row.profile.id };
  try {
    const result = await resourcesApi.deletePoolEntry(target, crypto.randomUUID());
    deleted.value = {
      name: row.name,
      operationId: result.operation_id,
      issued: result.link_revoked,
      unconfirmedNodes: result.unconfirmed_nodes ?? 0,
    };
    expandedRows.value = expandedRows.value.filter((id) => id !== row.id);
    if (row.subscription) {
      delete tokenResults.value[row.subscription.id];
      delete tokenPages.value[row.subscription.id];
    }
    await refreshPool();
  } catch (caught) {
    actionError.value = caught instanceof Error ? caught.message : '删除订阅失败';
  } finally {
    busyAction.value = '';
  }
}

async function refreshPreview() {
  const target = selectedRevoke.value;
  if (!target) return;
  preview.value = null;
  dangerErrorMessage.value = '';
  try {
    const result = await resourcesApi.createPreview({
      kind: 'subscription.token_revoke',
      target_id: target.token.id,
      params: { subscription_id: target.subscription.id, token_id: target.token.id },
    });
    if (selectedRevoke.value === target) preview.value = result;
  } catch (caught) {
    if (selectedRevoke.value === target) {
      dangerErrorMessage.value = caught instanceof Error ? caught.message : '预览失败';
    }
  }
}

function openTokenRevoke(subscription: Subscription, token: SubscriptionToken) {
  if (busyAction.value) return;
  selectedRevoke.value = { subscription, token };
  dangerOpen.value = true;
  void refreshPreview();
}

async function confirmRevoke(payload: {
  preview_id: string;
  confirmation: string;
  idempotency_key: string;
}) {
  const target = selectedRevoke.value;
  if (!target || dangerBusy.value) return;
  dangerBusy.value = true;
  dangerErrorMessage.value = '';
  try {
    await resourcesApi.revokeSubscriptionToken(
      target.subscription.id,
      target.token.id,
      { preview_id: payload.preview_id, confirmation: payload.confirmation },
      payload.idempotency_key,
    );
    closeDanger();
    await loadTokens(target.subscription.id);
    await reload();
  } catch (caught) {
    if (caught instanceof ApiError && caught.status === 409) {
      await refreshPreview();
      if (preview.value) {
        dangerErrorMessage.value = '预览已刷新，请重新核对并输入确认文本。';
      }
    } else {
      dangerErrorMessage.value = caught instanceof Error ? caught.message : '撤销请求失败';
    }
  } finally {
    dangerBusy.value = false;
  }
}

function closeDanger() {
  dangerOpen.value = false;
  preview.value = null;
  selectedRevoke.value = null;
  dangerErrorMessage.value = '';
}
</script>

<template>
  <Page title="订阅池">
    <template #title><h1 class="mb-2 text-lg font-semibold">订阅池</h1></template>
    <template #extra>
      <Space>
        <Button aria-label="订阅管理配置" @click="setConfiguration(true)">
          <template #icon><Settings2 :size="16" /></template>
          配置
        </Button>
        <Button title="刷新订阅池" aria-label="刷新订阅池" :loading="poolLoading" @click="refreshPool">
          <template #icon><RefreshCw :size="17" /></template>
        </Button>
        <Button type="primary" @click="openEditor()"><template #icon><Plus :size="16" /></template>创建订阅</Button>
      </Space>
    </template>
    <Card :bordered="false">
      <div class="mb-4 flex flex-wrap items-center justify-between gap-3">
        <Input.Search
          v-model:value="search"
          class="w-full sm:max-w-80"
          aria-label="搜索订阅名称"
          placeholder="搜索订阅名称"
          :disabled="poolLoading"
          allow-clear
          @search="searchSubscriptions"
        />
        <span v-if="!poolLoading && !poolError && !profilesError && poolTotal" class="text-sm text-muted-foreground tabular-nums" role="status">
          共 {{ poolTotal }} 条记录
        </span>
      </div>
      <Alert v-if="actionError" class="mb-4" type="error" show-icon :message="actionError" role="alert" />
      <Alert
        v-if="deleted"
        class="mb-4"
        :type="hasUnconfirmedNodes ? 'warning' : 'success'"
        show-icon
        :role="hasUnconfirmedNodes ? 'alert' : 'status'"
      >
        <template #message>
          已从订阅池删除「{{ deleted.name }}」。{{ deleted.issued ? '订阅链接已失效。' : '未签发订阅链接。' }}
          <template v-if="hasUnconfirmedNodes">
            仍有 {{ deleted.unconfirmedNodes }} 个节点未确认旧凭据失效，已导入的客户端可能仍可连接。
          </template>
          <RouterLink :to="`/operations/${deleted.operationId}`">查看清理进度</RouterLink>
        </template>
      </Alert>
      <Alert
        v-if="profilesError && !poolError"
        class="mb-4"
        type="warning"
        show-icon
        message="待签发记录加载失败，请刷新订阅池。"
        role="alert"
      />
      <PageState
        :loading="poolLoading"
        :error="poolError"
        :empty="!rows.length"
        :empty-text="query ? '未找到匹配的订阅' : '暂无订阅，可创建第一个订阅'"
        @retry="refreshPool"
      >
        <Table
          :columns="columns"
          :data-source="rows"
          row-key="id"
          :show-expand-column="false"
          :row-expandable="(record) => Boolean(record.subscription)"
          :expanded-row-keys="expandedRows"
          :pagination="{current: page, pageSize, total: poolTotal, showSizeChanger: false, hideOnSinglePage: true}"
          :scroll="{ x: 'max-content' }"
          size="middle"
          @change="pageChanged"
          @expand="expandedChanged"
        >
          <template #bodyCell="{ column, record }">
            <template v-if="column.key === 'name'">
              <strong class="block font-semibold">{{ record.name }}</strong>
              <span v-if="record.subscription" class="block text-xs text-muted-foreground">Token #{{ record.subscription.token_epoch }}</span>
              <span v-else-if="record.profile?.credential_count" class="block text-xs text-muted-foreground">活动凭据 {{ record.profile.credential_count }}</span>
            </template>
            <StatusBadge v-else-if="column.key === 'status'" :value="rowStatus(record as PoolRow)" />
            <span v-else-if="column.key === 'usage'" class="tabular-nums">{{ usage(record as PoolRow) }}</span>
            <Space v-else-if="column.key === 'node_counts' && record.subscription?.node_counts" size="small" wrap>
              <span>已分配 {{ record.subscription.node_counts.assigned }} / {{ record.subscription.node_counts.expected }}</span>
              <span>健康 {{ record.subscription.node_counts.ready }}</span>
              <span>已发布 {{ record.subscription.node_counts.published }}</span>
              <Tag :color="record.subscription.node_counts.mismatch ? 'error' : 'success'">
                {{ record.subscription.node_counts.mismatch ? '节点不匹配' : '节点一致' }}
              </Tag>
            </Space>
            <span v-else-if="column.key === 'node_counts'" class="text-muted-foreground">{{ record.subscription ? '未核对' : '—' }}</span>
            <template v-else-if="column.key === 'revision'">
              <div v-if="record.subscription?.current_revision" class="space-y-1">
                <div>版本 {{ record.subscription.current_revision }}</div>
                <Space size="small" wrap class="text-xs text-muted-foreground">
                  <span>{{ record.subscription.formats?.join(' / ') }}</span>
                  <Tag v-if="!record.subscription.revision_usable" color="warning">暂不可用</Tag>
                </Space>
              </div>
              <Tag
                v-else-if="record.subscription?.status === 'ACTIVE' && record.subscription.current_token_status === 'ACTIVE' && (!record.subscription.profile_status || record.subscription.profile_status === 'ACTIVE')"
                color="processing"
              >
                等待节点就绪
              </Tag>
              <span v-else class="text-muted-foreground">未发布</span>
            </template>
            <Space v-else-if="column.key === 'actions'" size="small" wrap>
              <template v-if="record.subscription">
                <Button
                  size="small"
                  type="link"
                  :disabled="Boolean(busyAction) || record.subscription.status !== 'ACTIVE'"
                  @click="openLinks(record.subscription)"
                >
                  订阅链接
                </Button>
                <Button size="small" type="link" :disabled="Boolean(busyAction)" @click="openEditor(record.subscription.id)">管理</Button>
                <Dropdown :trigger="['click']">
                  <Button size="small" type="text" :aria-label="`${record.name}的更多操作`" title="更多操作">
                    <template #icon><Ellipsis :size="16" /></template>
                  </Button>
                  <template #overlay>
                    <Menu>
                      <Menu.Item key="history" @click="toggleTokens(record as PoolRow)">
                        {{ expandedRows.includes(record.id) ? '收起 Token 历史' : 'Token 历史' }}
                      </Menu.Item>
                      <Menu.Item key="publish" :disabled="Boolean(busyAction) || record.subscription.status !== 'ACTIVE'" @click="publish(record.subscription)">
                        发布
                      </Menu.Item>
                    </Menu>
                  </template>
                </Dropdown>
              </template>
              <Button
                v-else
                size="small"
                type="link"
                :disabled="Boolean(issuingProfileId || busyAction) || record.profile.status !== 'ACTIVE'"
                :loading="issuingProfileId === record.id"
                @click="issueProfile(record.profile)"
              >
                <template #icon><KeyRound :size="14" /></template>
                签发 Token
              </Button>
              <Button
                type="link"
                size="small"
                danger
                :aria-label="`删除订阅${record.name}`"
                :title="record.subscription ? '立即删除订阅并使链接失效' : '立即删除待签发记录'"
                :disabled="Boolean(busyAction || issuingProfileId) || poolLoading"
                :loading="busyAction === `delete:${record.id}`"
                @click="deletePoolEntry(record as PoolRow)"
              >
                删除
              </Button>
            </Space>
          </template>
          <template #expandedRowRender="{ record }">
            <div v-if="record.subscription" class="space-y-3">
              <strong class="block">Token 历史</strong>
              <Table
                :columns="tokenColumns"
                :data-source="tokensFor(record.subscription.id)"
                :loading="tokenLoading[record.subscription.id]"
                row-key="id"
                :pagination="{current: tokenPages[record.subscription.id] || 1, pageSize: tokenResults[record.subscription.id]?.page_size || 25, total: tokenResults[record.subscription.id]?.total || 0, showSizeChanger: false, simple: true}"
                size="small"
                @change="(value) => tokenPageChanged(record.subscription.id, value.current || 1)"
              >
                <template #bodyCell="{ column, record: token }">
                  <template v-if="column.key === 'token_epoch'">
                    <span>Token #{{ token.token_epoch }}</span>
                    <StatusBadge v-if="token.is_current" class="ml-2" value="ACTIVE" />
                  </template>
                  <StatusBadge v-else-if="column.key === 'status'" :value="token.status" />
                  <template v-else-if="column.key === 'created_at'">{{ new Date(token.created_at).toLocaleString() }}</template>
                  <template v-else-if="column.key === 'revoked_at'">{{ token.revoked_at ? new Date(token.revoked_at).toLocaleString() : '-' }}</template>
                  <Button
                    v-else-if="column.key === 'actions' && token.status === 'ACTIVE'"
                    type="link"
                    danger
                    @click="openTokenRevoke(record.subscription, token as SubscriptionToken)"
                  >
                    <template #icon><ShieldX :size="14" /></template>
                    撤销此 Token
                  </Button>
                  <span v-else-if="column.key === 'actions'" class="text-muted-foreground">-</span>
                </template>
              </Table>
            </div>
          </template>
        </Table>
      </PageState>
    </Card>
    <SubscriptionConfiguration v-if="configurationOpen" @close="setConfiguration(false)" />
    <SubscriptionEditor :open="editorOpen" :subscription-id="editorId" @close="closeEditor" @delivery="delivery = $event" />
    <DangerConfirm
      v-if="dangerOpen"
      :open="true"
      title="撤销 Token"
      description="仅撤销这个 Token，其他 Token 和订阅池保持有效。"
      :preview="preview"
      :busy="dangerBusy"
      :error-message="dangerErrorMessage"
      @close="closeDanger"
      @refresh="refreshPreview"
      @confirm="confirmRevoke"
    />
    <SecretDelivery :open="Boolean(delivery)" :delivery="delivery" @close="delivery = null" />
    <Modal :open="Boolean(linkTarget)" title="订阅链接" :footer="null" :mask-closable="false" @cancel="!busyAction && (linkTarget = null)">
      <p class="mb-3">订阅链接仅在签发或轮换成功时交付，请在交付窗口复制保存。服务器无法再次读取旧链接。</p>
      <Alert class="mb-4" type="warning" show-icon message="轮换后旧链接将立即失效，已保存旧链接的客户端需要更新。" />
      <Space>
        <Button :disabled="Boolean(busyAction)" @click="linkTarget = null">取消</Button>
        <Button type="primary" :loading="Boolean(busyAction)" @click="linkTarget && rotate(linkTarget)">确认轮换并获取新链接</Button>
      </Space>
    </Modal>
  </Page>
</template>
