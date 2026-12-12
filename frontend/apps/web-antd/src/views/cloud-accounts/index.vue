<script setup lang="ts">
import { computed, onScopeDispose, reactive, ref } from 'vue';
import { Plus, RefreshCw } from 'lucide-vue-next';

import { Page } from '@vben/common-ui';

import {
  Alert, Button, Card, Form, Input, Modal, Select, Space, Switch, Table,
} from 'ant-design-vue';

import { resourcesApi, type Capability, type CloudAccount } from '@/api/resources';
import { ApiError, registerSensitiveClearer } from '@/api/request';
import PageState from '@/components/PageState.vue';
import StatusBadge from '@/components/StatusBadge.vue';
import StepUpDialog from '@/components/StepUpDialog.vue';
import { useResource } from '@/composables/useResource';

const FormItem = Form.Item;
const InputPassword = Input.Password;
const accountColumns = [
  { title: '名称', dataIndex: 'name', key: 'name' },
  { title: '平台', dataIndex: 'provider', key: 'provider' },
  { title: '外部账号', dataIndex: 'external_account_id', key: 'external_account_id' },
  { title: '凭据版本', dataIndex: 'credential_version', key: 'credential_version' },
  { title: '验证', dataIndex: 'last_validation_code', key: 'last_validation_code' },
  { title: '状态', dataIndex: 'enabled', key: 'enabled' },
  { title: '操作', key: 'actions' },
];
const capabilityColumns = [
  { title: '能力', dataIndex: 'name', key: 'name' },
  { title: '状态', dataIndex: 'status', key: 'status' },
  { title: '说明', dataIndex: 'reason', key: 'reason' },
];
const providerOptions = [
  { label: 'AWS Lightsail', value: 'aws_lightsail' },
  { label: '阿里云 SWAS', value: 'aliyun_swas' },
];

const { data, loading, error, reload } = useResource(resourcesApi.cloudAccounts);
type AccountForm = { kind: 'create' } | { kind: 'verify' | 'rotate'; account: CloudAccount };
const editing = ref<AccountForm>();
const saving = ref(false);
const formError = ref('');
const stepUpOpen = ref(false);
const formNotice = ref('');
const capabilityAccount = ref<CloudAccount | null>(null);
const capabilityRows = ref<Capability[]>([]);
const capabilityError = ref('');
const accountActionError = ref('');
const updatingAccountIds = ref(new Set<string>());
const emptyForm = {
  name: '',
  provider: 'aws_lightsail',
  region: '',
  accessKey: '',
  secretKey: '',
};
const form = reactive({ ...emptyForm });
const empty = computed(() => !data.value?.items.length);
const formTitle = computed(() => {
  const action = editing.value;
  if (!action || action.kind === 'create') return '添加云账号';
  const label = action.kind === 'verify' ? '验证凭据' : credentialAction(action.account);
  return `${label}（${action.account.name}）`;
});

function credentialAction(account: CloudAccount) {
  return account.credential_version > 0 ? '更新凭据' : '补充凭据';
}

async function updateAccountEnabled(account: CloudAccount, checked: unknown) {
  if (typeof checked !== 'boolean') return;
  const enabled = checked;
  if (updatingAccountIds.value.has(account.id)) return;
  updatingAccountIds.value.add(account.id);
  accountActionError.value = '';
  try {
    const updated = await resourcesApi.updateCloudAccount(account.id, { enabled });
    const current = data.value;
    if (current) {
      data.value = {
        ...current,
        items: current.items.map((item) => item.id === updated.id ? updated : item),
      };
    }
  } catch (caught) {
    accountActionError.value = caught instanceof Error ? caught.message : '账号状态更新失败';
  } finally {
    updatingAccountIds.value.delete(account.id);
  }
}

function openAccountForm(action: AccountForm) {
  if (saving.value) return;
  Object.assign(form, emptyForm);
  formError.value = '';
  formNotice.value = '';
  editing.value = action;
}

function clearCredentialFields() {
  form.accessKey = '';
  form.secretKey = '';
}

function closeAccountForm() {
  clearCredentialFields();
  stepUpOpen.value = false;
  editing.value = undefined;
}

const unregister = registerSensitiveClearer(closeAccountForm);
onScopeDispose(() => {
  unregister();
  closeAccountForm();
});

function identityVerified() {
  stepUpOpen.value = false;
  formError.value = '';
  formNotice.value = '身份已验证，请重新输入云凭据并提交。';
}

function credentialFields(provider: string) {
  const key = provider === 'aws_lightsail' ? 'secret_access_key' : 'access_key_secret';
  return { access_key_id: form.accessKey, [key]: form.secretKey };
}

async function submitAccountForm() {
  const action = editing.value;
  if (!action || saving.value || stepUpOpen.value) return;
  saving.value = true;
  formError.value = '';
  formNotice.value = '';
  try {
    if (action.kind === 'create') {
      await resourcesApi.createCloudAccount({
        name: form.name,
        provider: form.provider,
        credentials: credentialFields(form.provider),
      });
    } else if (action.kind === 'verify') {
      await resourcesApi.validateCloudAccount(action.account.id, { region: form.region });
    } else {
      await resourcesApi.rotateCloudAccountCredentials(action.account.id, {
        provider: action.account.provider,
        region: form.region,
        credentials: credentialFields(action.account.provider),
        expected_version: action.account.credential_version,
      });
    }
    closeAccountForm();
    await reload();
  } catch (caught) {
    if (editing.value !== action) return;
    if (action.kind === 'rotate' && caught instanceof ApiError && caught.code === 'STEP_UP_REQUIRED') {
      formError.value = '请验证当前身份，再重新输入云凭据并提交。';
      stepUpOpen.value = true;
    } else {
      formError.value = caught instanceof Error ? caught.message : '云账号操作失败';
    }
  } finally {
    clearCredentialFields();
    saving.value = false;
  }
}

async function showCapabilities(account: CloudAccount) {
  capabilityAccount.value = account;
  capabilityRows.value = [];
  capabilityError.value = '';
  try {
    capabilityRows.value = (await resourcesApi.capabilities(account.id)).items;
  } catch (caught) {
    capabilityError.value = caught instanceof Error ? caught.message : '能力加载失败';
  }
}
</script>

<template>
  <Page title="云账号" description="AWS Lightsail 与阿里云 SWAS">
    <template #title><h1 class="mb-2 text-lg font-semibold">云账号</h1></template>
    <template #extra>
      <Space>
        <Button title="刷新" aria-label="刷新" @click="reload">
          <template #icon><RefreshCw :size="16" /></template>
        </Button>
        <Button type="primary" :disabled="saving" @click="openAccountForm({ kind: 'create' })">
          <template #icon><Plus :size="16" /></template>
          添加账号
        </Button>
      </Space>
    </template>
    <Alert
      v-if="accountActionError"
      class="mb-4"
      type="error"
      show-icon
      role="alert"
      :message="accountActionError"
    />
    <Card>
      <PageState
        :loading="loading"
        :error="error"
        :empty="empty"
        empty-text="暂无云账号"
        @retry="reload"
      >
        <Table
          :columns="accountColumns"
          :data-source="data?.items || []"
          :pagination="false"
          :scroll="{ x: 'max-content' }"
          row-key="id"
        >
          <template #bodyCell="{ column, record }">
            <strong v-if="column.key === 'name'">{{ record.name }}</strong>
            <template v-else-if="column.key === 'provider'">
              {{ record.provider === 'aws_lightsail' ? 'AWS Lightsail' : '阿里云 SWAS' }}
            </template>
            <template v-else-if="column.key === 'credential_version'">v{{ record.credential_version }}</template>
            <StatusBadge v-else-if="column.key === 'last_validation_code'" :value="record.last_validation_code || 'UNVERIFIED'" />
            <Switch
              v-else-if="column.key === 'enabled'"
              :checked="record.enabled"
              :disabled="!record.external_account_id"
              :loading="updatingAccountIds.has(record.id)"
              :aria-label="`${record.enabled ? '停用' : '启用'} ${record.name}`"
              checked-children="启用"
              un-checked-children="停用"
              @change="(enabled) => updateAccountEnabled(record as CloudAccount, enabled)"
            />
            <Space v-else-if="column.key === 'actions'" wrap>
              <Button v-if="record.external_account_id" type="link" @click="showCapabilities(record as CloudAccount)">能力</Button>
              <template v-else>
                <Button
                  v-if="record.credential_version > 0"
                  type="link"
                  :aria-label="`验证凭据 ${record.name}`"
                  @click="openAccountForm({ kind: 'verify', account: record as CloudAccount })"
                >
                  验证凭据
                </Button>
                <Button
                  type="link"
                  :aria-label="`${credentialAction(record as CloudAccount)} ${record.name}`"
                  @click="openAccountForm({ kind: 'rotate', account: record as CloudAccount })"
                >
                  {{ credentialAction(record as CloudAccount) }}
                </Button>
              </template>
            </Space>
          </template>
        </Table>
      </PageState>
    </Card>
    <Modal
      :open="Boolean(editing)"
      :title="formTitle"
      :footer="null"
      :mask-closable="!saving"
      :closable="!saving"
      :keyboard="!saving"
      @cancel="closeAccountForm"
    >
      <Form v-if="editing" :model="form" layout="vertical" @finish="submitAccountForm">
        <Alert v-if="formError" class="mb-4" :message="formError" type="error" show-icon role="alert" />
        <Alert v-if="formNotice" class="mb-4" :message="formNotice" type="success" show-icon role="status" />
        <template v-if="editing.kind === 'create'">
          <FormItem label="名称" name="name">
            <Input v-model:value="form.name" placeholder="可留空，默认为未命名云账号" />
          </FormItem>
          <FormItem label="平台" name="provider">
            <Select v-model:value="form.provider" :options="providerOptions" />
          </FormItem>
        </template>
        <FormItem v-else label="区域" name="region">
          <Input v-model:value="form.region" placeholder="默认新加坡（ap-southeast-1），可留空" />
        </FormItem>
        <template v-if="editing.kind !== 'verify'">
          <FormItem label="Access Key" name="accessKey" :rules="[{ required: editing.kind === 'rotate', message: '请输入 Access Key' }]">
            <Input v-model:value="form.accessKey" autocomplete="off" :disabled="saving || stepUpOpen" />
          </FormItem>
          <FormItem label="Secret Key" name="secretKey" :rules="[{ required: editing.kind === 'rotate', message: '请输入 Secret Key' }]">
            <InputPassword v-model:value="form.secretKey" autocomplete="new-password" :disabled="saving || stepUpOpen" />
          </FormItem>
        </template>
        <Button type="primary" html-type="submit" :loading="saving" :disabled="stepUpOpen" block>
          {{ editing.kind === 'create' ? '保存' : editing.kind === 'verify' ? '验证凭据' : '验证并更新' }}
        </Button>
      </Form>
    </Modal>
    <StepUpDialog v-if="stepUpOpen" :open="true" @close="stepUpOpen = false" @verified="identityVerified" />
    <Modal
      :open="Boolean(capabilityAccount)"
      title="能力矩阵"
      :footer="null"
      @cancel="capabilityAccount = null"
    >
      <Alert v-if="capabilityError" :message="capabilityError" type="error" show-icon />
      <Table v-else :columns="capabilityColumns" :data-source="capabilityRows" :pagination="false" :scroll="{ x: 'max-content' }" row-key="name">
        <template #bodyCell="{ column, record }">
          <StatusBadge v-if="column.key === 'status'" :value="record.status" />
          <template v-else-if="column.key === 'reason'">{{ record.reason || '-' }}</template>
        </template>
      </Table>
    </Modal>
  </Page>
</template>
