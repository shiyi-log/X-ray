<script setup lang="ts">
import { computed, shallowRef, watch } from 'vue';

import { Alert, Button, Card, Input, Switch } from 'ant-design-vue';

import { ApiError } from '@/api/request';
import { regionLabel, resourcesApi, type SystemInfo } from '@/api/resources';
import PageState from '@/components/PageState.vue';

const props = defineProps<{
  settings: SystemInfo | null;
  loading: boolean;
  error?: string;
  missingTemplateRegions: readonly string[];
  invalidTemplateRegions?: readonly string[];
}>();
const emit = defineEmits<{ retry: []; saved: [settings: SystemInfo] }>();

const poolSync = computed(() => props.settings?.node_pool_sync);
const restart = computed(() => props.settings?.node_daily_restart);
const poolEnabled = shallowRef(false);
const restartEnabled = shallowRef(false);
const restartTime = shallowRef('');
const restartTimezone = shallowRef('');
const saving = shallowRef(false);
const saveError = shallowRef('');
const serverMissingTemplates = shallowRef(false);

watch(() => poolSync.value?.enabled, (value) => { poolEnabled.value = value ?? false; }, { immediate: true });
watch(() => restart.value?.enabled, (value) => { restartEnabled.value = value ?? false; }, { immediate: true });
watch(() => restart.value?.time, (value) => { restartTime.value = value ?? ''; }, { immediate: true });
watch(() => restart.value?.timezone, (value) => { restartTimezone.value = value ?? ''; }, { immediate: true });
watch(() => props.missingTemplateRegions, () => { serverMissingTemplates.value = false; });

const patch = computed(() => {
  const changes: Parameters<typeof resourcesApi.updateSystem>[0] = {};
  if (!poolSync.value || !restart.value) return changes;

  if (poolEnabled.value !== poolSync.value.enabled) changes.node_pool_sync_enabled = poolEnabled.value;
  if (restartEnabled.value !== restart.value.enabled) changes.node_daily_restart_enabled = restartEnabled.value;
  if (restartTime.value !== restart.value.time) changes.node_daily_restart_time = restartTime.value;

  const timezone = restartTimezone.value.trim();
  if (timezone !== restart.value.timezone) changes.node_daily_restart_timezone = timezone;
  return changes;
});

const editable = computed(() => !props.loading && !saving.value);
const hasChanges = computed(() => Object.keys(patch.value).length > 0);
const blockEnabling = computed(() => patch.value.node_pool_sync_enabled === true
  && Boolean(props.missingTemplateRegions.length || props.invalidTemplateRegions?.length));
const templateMessage = computed(() => {
  if (!poolEnabled.value) return '';
  if (props.missingTemplateRegions.length) return `缺少创建模板的地区：${props.missingTemplateRegions.map(regionLabel).join('、')}`;
  if (props.invalidTemplateRegions?.length) return `创建模板的云账号不可用：${props.invalidTemplateRegions.map(regionLabel).join('、')}`;
  if (serverMissingTemplates.value) return '请为有目标台数的地区添加创建模板';
  return '';
});

function validTimezone(value: string) {
  if (!value) return false;
  try {
    new Intl.DateTimeFormat('zh-CN', { timeZone: value });
    return true;
  } catch {
    return false;
  }
}

async function save() {
  if (!editable.value || !hasChanges.value || blockEnabling.value) return;
  saveError.value = '';
  serverMissingTemplates.value = false;
  const changes = patch.value;

  if (changes.node_daily_restart_time !== undefined && !/^([01]\d|2[0-3]):[0-5]\d$/.test(restartTime.value)) {
    saveError.value = '请输入有效的每日重启时间。';
    return;
  }
  if (changes.node_daily_restart_timezone !== undefined && !validTimezone(changes.node_daily_restart_timezone)) {
    saveError.value = '请输入有效的时区，例如 Asia/Shanghai。';
    return;
  }

  saving.value = true;
  try {
    emit('saved', await resourcesApi.updateSystem(changes));
  } catch (caught) {
    if (caught instanceof ApiError && caught.code === 'INVALID_REQUEST'
      && caught.message === 'a creation template is required for each allocated region') {
      serverMissingTemplates.value = true;
    } else if (caught instanceof ApiError && caught.code === 'INVALID_REQUEST'
      && caught.message === 'pool synchronization requires an existing pool with creation enabled') {
      saveError.value = '请先配置服务器地区并开启「允许创建服务器」。';
    } else {
      saveError.value = '调度设置保存失败，请重试。';
    }
  } finally {
    saving.value = false;
  }
}
</script>

<template>
  <Card>
    <template #title><h2 class="font-semibold">自动调度</h2></template>
    <div v-if="$slots.permission" class="mb-3 border-b border-border pb-3">
      <slot name="permission" />
    </div>

    <PageState
      :loading="props.loading"
      :error="props.error"
      :empty="!poolSync || !restart"
      empty-text="暂无调度配置"
      @retry="emit('retry')"
    >
      <form class="space-y-3" @submit.prevent="save">
        <div class="schedule-row">
          <div>
            <p class="font-medium">服务器数量对齐</p>
            <p class="text-xs text-muted-foreground">
              每 {{ poolSync?.interval_minutes }} 分钟按各地区目标台数补齐或缩容。
            </p>
          </div>
          <Switch
            v-model:checked="poolEnabled"
            :disabled="!editable"
            aria-label="服务器数量对齐"
          />
        </div>

        <Alert v-if="templateMessage" :message="templateMessage" type="warning" show-icon>
          <template #description>
            <RouterLink :to="{ name: 'subscriptions', query: { config: 'templates' } }">前往订阅管理配置模板</RouterLink>
          </template>
        </Alert>

        <Alert
          v-if="poolEnabled && !poolSync?.enabled"
          type="warning"
          show-icon
          message="启用数量对齐后，符合缩容条件的超额服务器可能被自动删除。"
        />

        <div class="schedule-row border-t border-border pt-3">
          <div>
            <p class="font-medium">每日重启节点</p>
            <p class="text-xs text-muted-foreground">每天最多提交一台符合条件的服务器重启。</p>
          </div>
          <div class="flex flex-wrap items-center gap-2">
            <Switch
              v-model:checked="restartEnabled"
              :disabled="!editable"
              aria-label="每日重启节点"
            />
            <Input
              v-model:value="restartTime"
              :disabled="!editable"
              class="restart-time"
              type="time"
              aria-label="每日重启时间"
            />
            <Input
              v-model:value="restartTimezone"
              :disabled="!editable"
              class="restart-timezone"
              aria-label="每日重启时区"
            />
          </div>
        </div>

        <Alert v-if="saveError" :message="saveError" type="error" show-icon />
        <Button
          :disabled="!editable || !hasChanges || blockEnabling"
          :loading="saving"
          html-type="submit"
          type="primary"
        >
          保存调度设置
        </Button>
      </form>
    </PageState>
  </Card>
</template>

<style scoped>
.schedule-row {
  display: grid;
  grid-template-columns: minmax(9rem, 16rem) minmax(0, 1fr);
  align-items: center;
  justify-items: start;
  gap: 0.5rem 1rem;
}

.restart-time {
  width: 8.5rem;
}

.restart-timezone {
  width: min(11rem, 100%);
}

@media (max-width: 640px) {
  .schedule-row {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
