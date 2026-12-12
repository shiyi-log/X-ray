<script setup lang="ts">
import { computed, reactive, ref, shallowRef } from 'vue';

import { Alert, Button, Input, Modal, Select } from 'ant-design-vue';

import { regionLabel, resourcesApi, SUPPORTED_REGIONS, type NodePoolCreationTemplate } from '@/api/resources';
import PageState from '@/components/PageState.vue';
import { useResource } from '@/composables/useResource';
import { templateAccountIssue } from '@/views/node-pools/templateAccount';

const emit = defineEmits<{ close: [] }>();
const blankTemplate = { region: '', cloud_account_id: '', plan_id: '', image_id: '' };
const draft = reactive<NodePoolCreationTemplate>({ ...blankTemplate });
const editingRegion = shallowRef('');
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
const { data: serverPools } = useResource(resourcesApi.nodePools);
const templates = computed(() => data.value?.node_pool_sync?.creation_templates ?? []);
const regionOptions = computed(() => {
  const configured = new Set<string>(templates.value.map((template) => template.region));
  const poolRegions = serverPools.value?.items.flatMap((pool) => [
    pool.region, ...(pool.allocations?.map(({ region }) => region) ?? []),
  ]) ?? [];
  return [...new Set([...poolRegions, ...SUPPORTED_REGIONS, ...configured])].map((value) => ({
    value, label: regionLabel(value), disabled: configured.has(value),
  }));
});
const knownAccounts = computed(() => new Map(accounts.value?.items.map((account) => [account.id, account])));
const templateRows = computed(() => templates.value.map((template) => {
  const account = knownAccounts.value.get(template.cloud_account_id);
  return {
    template,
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
const compatibleTemplates = computed(() => {
  const provider = selectedAccount.value?.provider;
  return provider
    ? templates.value.filter((template) => knownAccounts.value.get(template.cloud_account_id)?.provider === provider)
    : [];
});
const presets = computed(() => [
  ...(selectedAccount.value?.provider === 'aws_lightsail' ? lightsailPlans.map(({ label, value }) => ({
    value: `lightsail-${label.toLowerCase()}`,
    label: `${label} / Ubuntu 24.04 LTS`,
    plan_id: value,
    image_id: 'ubuntu_24_04',
  })) : []),
  ...compatibleTemplates.value.map((template) => ({
    value: `template-${template.region}`,
    label: `复用${regionLabel(template.region)}模板`,
    plan_id: template.plan_id,
    image_id: template.image_id,
  })),
]);
const selectedPreset = computed(() => presets.value.find(
  (preset) => preset.plan_id === draft.plan_id && preset.image_id === draft.image_id,
)?.value);
const saving = ref(false);
const saveError = ref('');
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

async function saveTemplates(next: NodePoolCreationTemplate[]) {
  if (!editable.value) return false;
  saving.value = true;
  saveError.value = '';
  try {
    data.value = await resourcesApi.updateSystem({ node_pool_sync_creation_templates: next });
    return true;
  } catch (caught) {
    saveError.value = caught instanceof Error ? caught.message : '无法保存创建模板，请重试。';
    return false;
  } finally {
    saving.value = false;
  }
}

function resetDraft() {
  editingRegion.value = '';
  Object.assign(draft, blankTemplate);
  manualId.plan_id = false;
  manualId.image_id = false;
  saveError.value = '';
}

function editTemplate(template: NodePoolCreationTemplate) {
  resetDraft();
  editingRegion.value = template.region;
  Object.assign(draft, template);
}

async function submitTemplate() {
  if (!editable.value) return;
  const template = {
    region: draft.region.trim(),
    cloud_account_id: draft.cloud_account_id.trim(),
    plan_id: draft.plan_id.trim(),
    image_id: draft.image_id.trim(),
  };
  if (!selectedAccount.value || Object.values(template).some((value) => !value)) {
    saveError.value = '请选择地区、云账号、套餐和镜像。';
    return;
  }
  const next = editingRegion.value
    ? templates.value.map((item) => item.region === editingRegion.value ? template : item)
    : [...templates.value, template];
  if (await saveTemplates(next)) resetDraft();
}

function removeTemplate(region: string) {
  void saveTemplates(templates.value.filter((template) => template.region !== region));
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
          <h2 class="text-base font-semibold">模板池</h2>
          <p class="mt-1 text-sm text-muted-foreground">服务器数量对齐时，按各地区的模板创建服务器。</p>
        </div>

        <ul v-if="templates.length" class="divide-y divide-border rounded-md border border-border">
          <li v-for="{ template, accountName, issue } in templateRows" :key="template.region" class="flex flex-wrap items-center justify-between gap-2 p-3">
            <div>
              <p class="font-medium">{{ regionLabel(template.region) }}</p>
              <p class="mt-1 flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground">
                <span>账号 {{ accountName }}</span>
                <span>套餐 {{ template.plan_id }}</span>
                <span>镜像 {{ template.image_id }}</span>
              </p>
              <p v-if="issue" class="mt-1 text-sm text-destructive">{{ issue }}，请编辑模板并更换账号。</p>
            </div>
            <div class="flex">
              <Button type="link" :disabled="!editable || !!editingRegion" :aria-label="`编辑 ${template.region} 创建模板`" @click="editTemplate(template)">
                编辑
              </Button>
              <Button type="link" danger :disabled="!editable || !!editingRegion" :aria-label="`删除 ${template.region} 创建模板`" @click="removeTemplate(template.region)">
                删除
              </Button>
            </div>
          </li>
        </ul>
        <p v-else class="rounded-md border border-border px-3 py-4 text-sm text-muted-foreground">暂无创建模板</p>

        <Alert v-if="accountsError" type="error" show-icon message="云账号加载失败。" role="alert">
          <template #action><Button size="small" @click="reloadAccounts">重试</Button></template>
        </Alert>
        <div class="grid gap-3 sm:grid-cols-2">
          <label class="grid gap-1 text-sm">
            地区
            <Select
              :value="draft.region || undefined"
              :options="regionOptions"
              aria-label="创建模板地区"
              placeholder="选择地区"
              :disabled="!editable || !!editingRegion"
              show-search
              option-filter-prop="label"
              @change="(value) => { if (typeof value === 'string') draft.region = value; }"
            />
          </label>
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
          <label class="grid gap-1 text-sm sm:col-span-2">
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
        <div class="flex gap-2">
          <Button type="primary" :aria-label="editingRegion ? '保存模板修改' : '添加创建模板'" :loading="saving" :disabled="!editable" @click="submitTemplate">
            {{ editingRegion ? '保存模板修改' : '添加创建模板' }}
          </Button>
          <Button v-if="editingRegion" aria-label="取消编辑" :disabled="!editable" @click="resetDraft">取消编辑</Button>
        </div>
      </section>
    </PageState>
  </Modal>
</template>
