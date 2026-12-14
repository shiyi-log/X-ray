<script setup lang="ts">
import { computed, ref, watch } from 'vue';

import { Page } from '@vben/common-ui';

import { Alert, Button, Card, Descriptions, DescriptionsItem, Input, InputNumber, Space, Switch, Tag } from 'ant-design-vue';

import { resourcesApi } from '@/api/resources';
import PageState from '@/components/PageState.vue';
import StatusBadge from '@/components/StatusBadge.vue';
import { googleCheckPolicy } from '@/views/nodes/googlePolicy';
import SecuritySettings from './SecuritySettings.vue';
import OnlineUpgrade from './OnlineUpgrade.vue';
import { useResource } from '@/composables/useResource';

const { data, loading, error, reload } = useResource(resourcesApi.system);
const savingNetworkSetting = ref(false);
const savingStatusSync = ref(false);
const savingPoolSync = ref(false);
const savingDailyRestart = ref(false);
const savingUsageSync = ref(false);
const statusSyncInterval = ref(60);
const poolSyncInterval = ref(15);
const dailyRestartTime = ref('04:00');
const dailyRestartTimezone = ref('Asia/Shanghai');
const usageSyncInterval = ref(1);
const updateError = ref('');
watch(
  () => data.value?.node_status_sync?.interval_minutes,
  (value) => {
    if (typeof value === 'number') statusSyncInterval.value = value;
  },
  { immediate: true },
);
watch(
  () => data.value?.node_pool_sync?.interval_minutes,
  (value) => {
    if (typeof value === 'number') poolSyncInterval.value = value;
  },
  { immediate: true },
);
watch(
  () => data.value?.node_daily_restart,
  (value) => {
    if (!value) return;
    dailyRestartTime.value = value.time;
    dailyRestartTimezone.value = value.timezone;
  },
  { immediate: true },
);
watch(
  () => data.value?.usage_sync?.interval_minutes,
  (value) => {
    if (typeof value === 'number') usageSyncInterval.value = value;
  },
  { immediate: true },
);
const networkSettingSource = computed(() => {
  switch (data.value?.provider_identity_network?.source) {
    case 'DATABASE': return '数据库设置';
    case 'ENVIRONMENT': return '环境变量默认值';
    default: return '未知';
  }
});

async function updateNetworkSetting(enabled: boolean) {
  if (savingNetworkSetting.value || !data.value) return;
  savingNetworkSetting.value = true;
  updateError.value = '';
  try {
    data.value = await resourcesApi.updateSystem({
      provider_identity_network_enabled: enabled,
    });
  } catch (caught) {
    updateError.value = caught instanceof Error ? caught.message : '设置保存失败';
  } finally {
    savingNetworkSetting.value = false;
  }
}

function handleNetworkSettingChange(checked: unknown) {
  if (typeof checked === 'boolean') void updateNetworkSetting(checked);
}

async function updateStatusSync(patch: { node_status_sync_enabled?: boolean; node_status_sync_interval_minutes?: number }) {
  if (savingStatusSync.value || !data.value) return;
  savingStatusSync.value = true;
  updateError.value = '';
  try {
    data.value = await resourcesApi.updateSystem(patch);
    statusSyncInterval.value = data.value.node_status_sync.interval_minutes;
  } catch (caught) {
    updateError.value = caught instanceof Error ? caught.message : '状态同步设置保存失败';
  } finally {
    savingStatusSync.value = false;
  }
}

async function updateAutomation(
  patch: Parameters<typeof resourcesApi.updateSystem>[0],
  saving: typeof savingPoolSync,
  errorMessage: string,
) {
  if (saving.value || !data.value) return;
  saving.value = true;
  updateError.value = '';
  try {
    data.value = await resourcesApi.updateSystem(patch);
  } catch (caught) {
    updateError.value = caught instanceof Error ? caught.message : errorMessage;
  } finally {
    saving.value = false;
  }
}

function handlePoolSyncChange(checked: unknown) {
  if (typeof checked === 'boolean') void updateAutomation(
    { node_pool_sync_enabled: checked },
    savingPoolSync,
    '服务器数量对齐设置保存失败',
  );
}

function savePoolSyncInterval() {
  const value = Number(poolSyncInterval.value);
  if (!Number.isInteger(value) || value < 5 || value > 1440) {
    updateError.value = '服务器同步间隔必须为 5 到 1440 分钟';
    return;
  }
  void updateAutomation(
    { node_pool_sync_interval_minutes: value },
    savingPoolSync,
    '服务器数量对齐设置保存失败',
  );
}

function handleDailyRestartChange(checked: unknown) {
  if (typeof checked === 'boolean') void updateAutomation(
    { node_daily_restart_enabled: checked },
    savingDailyRestart,
    '每日重启设置保存失败',
  );
}

function saveDailyRestart() {
  if (!/^\d{2}:\d{2}$/.test(dailyRestartTime.value)) {
    updateError.value = '每日重启时间必须使用 HH:MM 格式';
    return;
  }
  void updateAutomation(
    {
      node_daily_restart_time: dailyRestartTime.value,
      node_daily_restart_timezone: dailyRestartTimezone.value.trim(),
    },
    savingDailyRestart,
    '每日重启设置保存失败',
  );
}

function handleUsageSyncChange(checked: unknown) {
  if (typeof checked === 'boolean') void updateAutomation(
    { usage_sync_enabled: checked },
    savingUsageSync,
    '流量同步设置保存失败',
  );
}

function saveUsageSyncInterval() {
  const value = Number(usageSyncInterval.value);
  if (!Number.isInteger(value) || value < 1 || value > 1440) {
    updateError.value = '流量同步间隔必须为 1 到 1440 分钟';
    return;
  }
  void updateAutomation(
    { usage_sync_interval_minutes: value },
    savingUsageSync,
    '流量同步设置保存失败',
  );
}

function handleStatusSyncChange(checked: unknown) {
  if (typeof checked === 'boolean') void updateStatusSync({ node_status_sync_enabled: checked });
}

function saveStatusSyncInterval() {
  const value = Number(statusSyncInterval.value);
  if (!Number.isInteger(value) || value < 5 || value > 1440) {
    updateError.value = '同步间隔必须为 5 到 1440 分钟';
    return;
  }
  void updateStatusSync({ node_status_sync_interval_minutes: value });
}
</script>

<template>
  <Page title="系统设置" description="系统信息与运行设置">
    <template #title>
      <h1 class="mb-2 text-lg font-semibold">系统设置</h1>
    </template>
    <Card :bordered="false">
      <PageState :loading="loading" :error="error" @retry="reload">
        <Alert
          v-if="updateError"
          class="mb-4"
          type="error"
          show-icon
          role="alert"
          :message="updateError"
        />
        <Descriptions bordered :column="1">
          <DescriptionsItem label="版本">{{ data?.version }}</DescriptionsItem>
          <DescriptionsItem label="环境">{{ data?.environment }}</DescriptionsItem>
          <DescriptionsItem label="调试模式"><StatusBadge :value="data?.debug" /></DescriptionsItem>
          <DescriptionsItem label="管理 Host allowlist">
            <Space wrap>
              <Tag v-for="item in data?.allowed_hosts" :key="item">{{ item }}</Tag>
              <span v-if="!data?.allowed_hosts?.length">未配置</span>
            </Space>
          </DescriptionsItem>
          <DescriptionsItem label="CSRF 可信来源">
            <Space wrap>
              <Tag v-for="item in data?.csrf_trusted_origins" :key="item">{{ item }}</Tag>
              <span v-if="!data?.csrf_trusted_origins?.length">未配置</span>
            </Space>
          </DescriptionsItem>
          <DescriptionsItem label="凭据轮换及自定义端点联网">
            <Space wrap>
              <StatusBadge :value="data?.provider_identity_network?.enabled" />
              <span>来源：{{ networkSettingSource }}</span>
              <Switch
                :checked="data?.provider_identity_network?.enabled"
                :loading="savingNetworkSetting"
                :disabled="loading || savingNetworkSetting || !data"
                aria-label="凭据轮换及自定义端点联网"
                @change="handleNetworkSettingChange"
              />
            </Space>
          </DescriptionsItem>
          <DescriptionsItem label="服务器状态同步">
            <Space wrap>
              <StatusBadge :value="data?.node_status_sync?.enabled" />
              <Switch
                :checked="data?.node_status_sync?.enabled"
                :loading="savingStatusSync"
                :disabled="loading || savingStatusSync || !data"
                aria-label="服务器状态同步"
                aria-describedby="node-status-sync-policy"
                @change="handleStatusSyncChange"
              />
              <span>重复时间</span>
              <InputNumber
                v-model:value="statusSyncInterval"
                :min="5"
                :max="1440"
                :precision="0"
                :disabled="loading || savingStatusSync || !data"
                aria-label="同步重复时间（分钟）"
                addon-after="分钟"
              />
              <Button :loading="savingStatusSync" :disabled="loading || !data" @click="saveStatusSyncInterval">保存间隔</Button>
            </Space>
            <Alert
              id="node-status-sync-policy"
              class="mt-2"
              type="warning"
              show-icon
              role="note"
              message="开启状态同步将同时启用故障自动重启，独立于每日重启计划。"
              :description="googleCheckPolicy"
            />
            <div class="mt-2 text-xs text-muted-foreground">
              最近排程：{{ data?.node_status_sync?.last_scheduled_at ? new Date(data.node_status_sync.last_scheduled_at).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai' }) : '尚未运行' }}
            </div>
          </DescriptionsItem>
          <DescriptionsItem label="服务器数量对齐">
            <Space wrap>
              <StatusBadge :value="data?.node_pool_sync?.enabled" />
              <Switch
                :checked="data?.node_pool_sync?.enabled"
                :loading="savingPoolSync"
                :disabled="loading || savingPoolSync || !data"
                aria-label="服务器数量对齐"
                @change="handlePoolSyncChange"
              />
              <span>重复时间</span>
              <InputNumber
                v-model:value="poolSyncInterval"
                :min="5"
                :max="1440"
                :precision="0"
                :disabled="loading || savingPoolSync || !data"
                aria-label="服务器同步间隔（分钟）"
                addon-after="分钟"
              />
              <Button :loading="savingPoolSync" :disabled="loading || !data" @click="savePoolSyncInterval">保存服务器同步间隔</Button>
            </Space>
            <div class="mt-2 text-xs text-muted-foreground">
              最近排程：{{ data?.node_pool_sync?.last_scheduled_at ? new Date(data.node_pool_sync.last_scheduled_at).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai' }) : '尚未运行' }}
            </div>
          </DescriptionsItem>
          <DescriptionsItem label="每日服务器重启">
            <Space wrap>
              <StatusBadge :value="data?.node_daily_restart?.enabled" />
              <Switch
                :checked="data?.node_daily_restart?.enabled"
                :loading="savingDailyRestart"
                :disabled="loading || savingDailyRestart || !data"
                aria-label="每日服务器重启"
                @change="handleDailyRestartChange"
              />
              <Input v-model:value="dailyRestartTime" aria-label="每日重启时间" placeholder="HH:MM" />
              <Input v-model:value="dailyRestartTimezone" aria-label="每日重启时区" placeholder="Asia/Shanghai" />
              <Button :loading="savingDailyRestart" :disabled="loading || !data" @click="saveDailyRestart">保存重启计划</Button>
            </Space>
            <div class="mt-2 text-xs text-muted-foreground">每天按创建时间排序只提交一台；重启后必须重新读回 IP 和运行状态。</div>
          </DescriptionsItem>
          <DescriptionsItem label="流量与订阅用量同步">
            <Space wrap>
              <StatusBadge :value="data?.usage_sync?.enabled" />
              <Switch
                :checked="data?.usage_sync?.enabled"
                :loading="savingUsageSync"
                :disabled="loading || savingUsageSync || !data"
                aria-label="流量与订阅用量同步"
                @change="handleUsageSyncChange"
              />
              <InputNumber
                v-model:value="usageSyncInterval"
                :min="1"
                :max="1440"
                :precision="0"
                :disabled="loading || savingUsageSync || !data"
                aria-label="流量同步间隔（分钟）"
                addon-after="分钟"
              />
              <Button :loading="savingUsageSync" :disabled="loading || !data" @click="saveUsageSyncInterval">保存流量间隔</Button>
            </Space>
            <div class="mt-2 text-xs text-muted-foreground">只接受新鲜、可信的节点统计；订阅节点计数会同时核对 expected、assigned、ready 和 published。</div>
          </DescriptionsItem>
        </Descriptions>
        <Alert
          class="mt-4"
          type="warning"
          show-icon
          role="note"
          message="手动验证可直接访问云厂商官方身份服务。此开关控制凭据轮换及自定义端点联网，不授予云资源写入权限。"
          description="资源创建、启停和删除仍须通过独立的云操作授权流程。"
        />
        <Alert
          class="mt-3"
          type="warning"
          show-icon
          role="note"
          message="自动运维会提交云资源操作"
          description="启用服务器状态同步、数量对齐或每日重启前请确认配额、资源归属和订阅影响。缩容按地区删除最早创建的服务器，后台会重新验证目标并读取云端状态。"
        />
      </PageState>
    </Card>
    <OnlineUpgrade class="mt-4" :current-version="data?.version" />
    <SecuritySettings class="mt-4" />
  </Page>
</template>
