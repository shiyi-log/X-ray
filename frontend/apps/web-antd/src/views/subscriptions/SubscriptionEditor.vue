<script setup lang="ts">
import { reactive, ref, watch } from 'vue';
import { Alert, Button, Form, Input, Modal, Table, Tabs } from 'ant-design-vue';

import { resourcesApi, type SecretDelivery, type SubscriptionDetail } from '@/api/resources';

const props = defineProps<{ open: boolean; subscriptionId?: string }>();
const emit = defineEmits<{ close: []; saved: []; delivery: [value: SecretDelivery] }>();
const loading = ref(false);
const saving = ref(false);
const error = ref('');
const detail = ref<SubscriptionDetail>();
const tab = ref('profile');
const form = reactive({ name: '' });
const createKey = ref('');

watch(() => props.open, async (open) => {
  if (!open) return;
  error.value = '';
  loading.value = true;
  tab.value = 'profile';
  detail.value = undefined;
  createKey.value = props.subscriptionId ? '' : crypto.randomUUID();
  Object.assign(form, { name: '' });
  try {
    if (props.subscriptionId) {
      detail.value = await resourcesApi.subscriptionDetail(props.subscriptionId);
      form.name = detail.value.profile.name;
    }
  } catch (caught) {
    error.value = caught instanceof Error ? caught.message : '加载失败';
  } finally {
    loading.value = false;
  }
}, { immediate: true });

async function save() {
  if (loading.value || saving.value || (props.subscriptionId && !detail.value)) return;
  saving.value = true;
  error.value = '';
  try {
    const name = form.name.trim();
    if (!name) throw new Error('请输入名称');
    if (detail.value) {
      await resourcesApi.updateAccessProfile(detail.value.profile.id, { name });
    } else {
      const issued = await resourcesApi.createSubscription(name, createKey.value);
      emit('delivery', issued);
    }
    emit('saved');
    emit('close');
  } catch (caught) {
    error.value = caught instanceof Error ? caught.message : '保存失败';
  } finally {
    saving.value = false;
  }
}

function close() {
  if (loading.value || saving.value) return;
  emit('close');
}
</script>

<template>
  <Modal
    :open="open"
    :title="subscriptionId ? '管理订阅' : '创建订阅'"
    :width="720"
    :footer="null"
    :confirm-loading="saving"
    :mask-closable="false"
    @cancel="close"
  >
    <Alert v-if="error" type="error" show-icon :message="error" class="mb-4" role="alert" />
    <Tabs v-model:active-key="tab">
      <Tabs.TabPane key="profile" tab="订阅">
        <Form layout="vertical" :model="form" @finish="save">
          <Form.Item label="名称" name="name" :rules="[{ required: true, message: '请输入名称' }]">
            <Input v-model:value="form.name" :disabled="loading || saving || (!!subscriptionId && !detail)" />
          </Form.Item>
          <Alert
            v-if="!subscriptionId"
            type="info"
            show-icon
            message="创建后自动发布可用节点，订阅链接只交付一次。"
            class="mb-4"
          />
          <Button type="primary" html-type="submit" :loading="saving" :disabled="loading || (!!subscriptionId && !detail)">
            {{ subscriptionId ? '保存订阅' : '创建并发布' }}
          </Button>
        </Form>
      </Tabs.TabPane>
      <Tabs.TabPane v-if="detail" key="history" tab="发布历史">
        <Table
          :data-source="detail.assignments"
          row-key="protocol_id"
          :pagination="false"
          :columns="[
            { title: '协议', dataIndex: 'protocol' },
            { title: '目标代数', dataIndex: 'desired_generation' },
            { title: '已下发代数', dataIndex: 'applied_generation' },
            { title: '已确认', dataIndex: 'ready' },
          ]"
        />
        <Table
          class="mt-4"
          :data-source="detail.revisions"
          row-key="number"
          :pagination="false"
          :columns="[
            { title: '版本', dataIndex: 'number' },
            { title: '发布时间', dataIndex: 'published_at' },
            { title: '可用', dataIndex: 'usable' },
            { title: '格式', dataIndex: 'formats' },
          ]"
        />
      </Tabs.TabPane>
    </Tabs>
  </Modal>
</template>
