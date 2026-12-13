<script setup lang="ts">
import { computed, reactive, shallowRef } from 'vue';

import { Alert, Button, Input, Modal, Select } from 'ant-design-vue';

import { resourcesApi, type NodePoolCreationTemplate } from '@/api/resources';
import PageState from '@/components/PageState.vue';
import { useResource } from '@/composables/useResource';
import { templateAccountIssue } from '@/views/node-pools/templateAccount';

const emit = defineEmits<{ close: [] }>();
const blankTemplate = { cloud_account_id: '', plan_id: '', image_id: '' };
const draft = reactive<NodePoolCreationTemplate>({ ...blankTemplate });
const editing = shallowRef(false);
const customId = '__custom_id__';
const idFields = [{ key: 'plan_id', label: '套餐' }, { key: 'image_id', label: '镜像' }] as const;
type IdField = typeof idFields[number]['key'];
const manualId = reactive({ plan_id: false, image_id: false });
const lightsailPlans = [
  { value: 'nano_3_0', label: 'Nano' },
  { value: 'micro_3_0', label: 'Micro' },
  { value: 'small_3_0', label: 'Small' },
];
const lightsailImages = [
  { value: 'ubuntu_24_04', label: 'Ubuntu 24.04 LTS' },
  { value: 'amazon_linux_2023', label: 'Amazon Linux 2023' },
];
const { data, loading, error, reload } = useResource(resourcesApi.system);
const { data: accounts, loading: accountsLoading, error: accountsError, reload: reloadAccounts } = useResource(resourcesApi.cloudAccounts);
const savedTemplate = computed(() => data.value?.node_pool_sync.creation_templates[0]);
const legacyTemplates = computed(() => data.value?.node_pool_sync.legacy_creation_templates ?? []);
const templates = computed(() => savedTemplate.value ? [savedTemplate.value] : legacyTemplates.value);
const showForm = computed(() => !savedTemplate.value || editing.value);
const knownAccounts = computed(() => new Map(accounts.value?.items.map((account) => [account.id, account])));
const templateRows = computed(() => templates.value.map((template) => {
  const account = knownAccounts.value.get(template.cloud_account_id);
  return {
    template,
    key: JSON.stringify([template.cloud_account_id, template.plan_id, template.image_id]),
    accountName: account?.name ?? template.cloud_account_id,
    issue: accountsLoading.value || accountsError.value ? '' : templateAccountIssue(account),
  };
}));
const eligibleAccounts = computed(() => (accounts.value?.items ?? []).filter((account) => !templateAccountIssue(account)));
const accountOptions = computed(() => eligibleAccounts.value.map((account) => ({
  value: account.id,
  label: `${account.name}（${account.provider === 'aws_lightsail' ? 'AWS Lightsail' : '阿里云轻量'}）`,
})));
const selectedAccount = computed(() => eligibleAccounts.value.find(({ id }) => id === draft.cloud_account_id));
const templateAccount = computed(() => showForm.value
  ? selectedAccount.value
  : knownAccounts.value.get(savedTemplate.value?.cloud_account_id ?? ''));
const compatibleTemplates = computed(() => {
  const provider = selectedAccount.value?.provider;
  return provider
    ? templates.value.filter((template) => knownAccounts.value.get(template.cloud_account_id)?.provider === provider)
    : [];
});
const presets = computed(() => selectedAccount.value?.provider === 'aws_lightsail'
  ? lightsailPlans.map(({ label, value }) => ({
    value: `lightsail-${label.toLowerCase()}`,
    label: `${label} / Ubuntu 24.04 LTS`,
    plan_id: value,
    image_id: 'ubuntu_24_04',
  })) : []);
const selectedPreset = computed(() => presets.value.find(
  (preset) => preset.plan_id === draft.plan_id && preset.image_id === draft.image_id,
)?.value);
const saving = shallowRef(false);
const saveError = shallowRef('');
const editable = computed(() => !loading.value && !saving.value && Boolean(data.value));

function idOptions(field: IdField) {
  const builtIn = selectedAccount.value?.provider === 'aws_lightsail'
    ? (field === 'plan_id' ? lightsailPlans : lightsailImages) : [];
  const options = new Map(builtIn.map(({ value, label }) => [value, label]));
  for (const template of compatibleTemplates.value) {
    if (!options.has(template[field])) options.set(template[field], template[field]);
  }
  return [...Array.from(options, ([value, label]) => ({ value, label })), { value: customId, label: '手动输入 ID' }];
}

function chooseAccount(value: string) {
  const previousProvider = knownAccounts.value.get(draft.cloud_account_id)?.provider;
  draft.cloud_account_id = value;
  if (previousProvider !== selectedAccount.value?.provider) {
    chooseId('plan_id', undefined);
    chooseId('image_id', undefined);
  }
}

function chooseId(field: IdField, value: unknown) {
  manualId[field] = value === customId;
  draft[field] = typeof value === 'string' && value !== customId ? value : '';
}

function applyPreset(value: string) {
  const preset = presets.value.find((item) => item.value === value);
  if (!preset) return;
  chooseId('plan_id', preset.plan_id);
  chooseId('image_id', preset.image_id);
}

async function saveTemplate(next: NodePoolCreationTemplate | null) {
  if (!editable.value) return;
  saving.value = true;
  saveError.value = '';
  try {
    data.value = await resourcesApi.updateSystem({ node_pool_sync_creation_templates: next ? [next] : [] });
    resetDraft();
  } catch (caught) {
    saveError.value = caught instanceof Error ? caught.message : '无法保存创建模板，请重试。';
  } finally {
    saving.value = false;
  }
}

function resetDraft() {
  editing.value = false;
  Object.assign(draft, blankTemplate);
  manualId.plan_id = false;
  manualId.image_id = false;
  saveError.value = '';
}

function editTemplate(template: NodePoolCreationTemplate) {
  resetDraft();
  editing.value = true;
  Object.assign(draft, template);
}

function submitTemplate() {
  if (!editable.value) return;
  const template = {
    cloud_account_id: draft.cloud_account_id.trim(),
    plan_id: draft.plan_id.trim(),
    image_id: draft.image_id.trim(),
  };
  if (!selectedAccount.value || Object.values(template).some((value) => !value)) {
    saveError.value = '请选择云账号、套餐和镜像。';
    return;
  }
  void saveTemplate(template);
}
</script>

<template>
  <Modal
    :open="true"
    title="订阅管理配置"
    wrap-class-name="subscription-configuration"
    :width="740"
    :footer="null"
    :closable="!saving"
    :keyboard="!saving"
    :mask-closable="false"
    @cancel="!saving && emit('close')"
  >
    <PageState :loading="loading" :error="error" @retry="reload">
      <section class="space-y-4">
        <div>
          <h2 class="text-base font-semibold">通用模板</h2>
          <p class="mt-1 text-sm text-muted-foreground">所有地区共用同一云账号、套餐和镜像，按各地区的目标台数补机。启用数量对齐后，自动补机可能产生费用。</p>
          <p v-if="templateAccount?.provider === 'aws_lightsail'" class="mt-1 text-sm text-muted-foreground">
            Lightsail 的套餐编号和所含流量因地区而异。系统只会选择规格和公网 IP 类型与模板一致、价格不高于模板的当地套餐。无法核实或匹配结果不唯一时，不会自动下单。
          </p>
        </div>
        <Alert
          v-if="legacyTemplates.length"
          type="warning"
          show-icon
          message="旧模板的配置不一致，自动补机已暂停。请选择一套或填写新配置，保存为通用模板。"
        />
        <ul v-if="templateRows.length" class="divide-y divide-border rounded-md border border-border">
          <li v-for="({ template, accountName, issue, key }, index) in templateRows" :key="key" class="flex flex-wrap items-center justify-between gap-2 p-3">
            <div>
              <p class="font-medium">{{ accountName }}</p>
              <p class="mt-1 flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground">
                <span>套餐 {{ template.plan_id }}</span>
                <span>镜像 {{ template.image_id }}</span>
              </p>
              <p v-if="issue" class="mt-1 text-sm text-destructive">{{ issue }}，请更换云账号。</p>
            </div>
            <div v-if="savedTemplate" class="flex">
              <Button type="link" :disabled="!editable || editing" aria-label="编辑通用模板" @click="editTemplate(template)">
                编辑
              </Button>
              <Button type="link" danger :disabled="!editable || editing" aria-label="删除通用模板" @click="saveTemplate(null)">
                删除
              </Button>
            </div>
            <Button v-else type="link" :disabled="!editable" :aria-label="`使用旧模板 ${index + 1}`" @click="editTemplate(template)">
              使用此配置
            </Button>
          </li>
        </ul>
        <p v-else class="rounded-md border border-border px-3 py-4 text-sm text-muted-foreground">暂无通用模板</p>

        <Alert v-if="accountsError" type="error" show-icon message="云账号加载失败。" role="alert">
          <template #action><Button size="small" @click="reloadAccounts">重试</Button></template>
        </Alert>
        <div v-if="showForm" class="grid gap-3 sm:grid-cols-2">
          <label class="grid gap-1 text-sm">
            云账号
            <Select
              :value="selectedAccount?.id"
              :options="accountOptions"
              :loading="accountsLoading"
              aria-label="创建模板云账号"
              placeholder="选择已启用的云账号"
              not-found-content="暂无已启用且已验证的云账号"
              :disabled="!editable || accountsLoading || !!accountsError"
              show-search
              option-filter-prop="label"
              @change="(value) => { if (typeof value === 'string') chooseAccount(value); }"
            />
          </label>
          <label class="grid gap-1 text-sm">
            预设
            <Select
              :value="selectedPreset"
              :options="presets"
              aria-label="创建模板预设"
              :placeholder="selectedAccount ? (presets.length ? '选择组合预设' : '暂无可用预设') : '先选择云账号'"
              :disabled="!editable || !presets.length"
              @change="(value) => { if (typeof value === 'string') applyPreset(value); }"
            />
          </label>
          <div v-for="field in idFields" :key="field.key" class="grid content-start gap-2">
            <label class="grid gap-1 text-sm">
              {{ field.label }}
              <Select
                :value="manualId[field.key] ? customId : draft[field.key] || undefined"
                :options="idOptions(field.key)"
                :aria-label="`创建模板${field.label}`"
                :placeholder="selectedAccount ? `选择${field.label}` : '先选择云账号'"
                :disabled="!editable || !selectedAccount"
                show-search
                option-filter-prop="label"
                @change="(value) => chooseId(field.key, value)"
              />
            </label>
            <Input
              v-if="manualId[field.key]"
              v-model:value="draft[field.key]"
              :aria-label="`自定义${field.label} ID`"
              :placeholder="`输入${field.label} ID`"
              :disabled="!editable"
            />
          </div>
        </div>
        <Alert v-if="saveError" type="error" show-icon :message="saveError" role="alert" />
        <div v-if="showForm" class="flex gap-2">
          <Button type="primary" aria-label="保存通用模板" :loading="saving" :disabled="!editable" @click="submitTemplate">
            保存通用模板
          </Button>
          <Button v-if="editing" aria-label="取消编辑" :disabled="!editable" @click="resetDraft">取消编辑</Button>
        </div>
      </section>
    </PageState>
  </Modal>
</template>
