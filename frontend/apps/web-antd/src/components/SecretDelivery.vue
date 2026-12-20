<script setup lang="ts">
import { computed, onScopeDispose, ref, watch } from 'vue';
import { Check, Clipboard, KeyRound, X } from 'lucide-vue-next';

import { Alert, Button, Descriptions, Modal, Space } from 'ant-design-vue';
import QRCode from 'qrcode';

import type { SecretDelivery as SecretDeliveryValue } from '@/api/resources';
import { registerSensitiveClearer } from '@/api/request';

const props = defineProps<{ open: boolean; delivery: SecretDeliveryValue | null }>();
const emit = defineEmits<{ close: [] }>();
const secret = ref<SecretDeliveryValue | null>(null);
const copied = ref('');
const copyError = ref('');
const qrCode = ref('');
let timer: number | undefined;
let feedbackTimer: number | undefined;
let generation = 0;
let qrGeneration = 0;

function wipe() {
  generation += 1;
  secret.value = null;
  copied.value = '';
  copyError.value = '';
  qrGeneration += 1;
  qrCode.value = '';
  if (timer) window.clearTimeout(timer);
  if (feedbackTimer) window.clearTimeout(feedbackTimer);
  timer = undefined;
  feedbackTimer = undefined;
}

function close() {
  wipe();
  emit('close');
}

watch(
  () => [props.open, props.delivery] as const,
  ([open, value]) => {
    wipe();
    if (!open || !value) return;
    secret.value = { ...value };
    if (value.display_once !== false) timer = window.setTimeout(close, 5 * 60 * 1000);
  },
  { immediate: true },
);

const unregister = registerSensitiveClearer(() => {
  if (secret.value || props.open) close();
});
onScopeDispose(() => {
  unregister();
  wipe();
});

const unifiedUrl = computed(() => secret.value?.url || null);
const qrText = computed(() => unifiedUrl.value || '');
const displayOnce = computed(() => secret.value?.display_once !== false);
watch(qrText, async (value) => {
  const current = ++qrGeneration;
  qrCode.value = '';
  if (!value) return;
  try {
    const svg = await QRCode.toString(value, {
      type: 'svg', errorCorrectionLevel: 'M', margin: 2, width: 240,
    });
    if (current === qrGeneration) qrCode.value = `data:image/svg+xml;charset=UTF-8,${encodeURIComponent(svg)}`;
  } catch {
    if (current === qrGeneration) qrCode.value = '';
  }
}, { immediate: true });
function formatUrl(format: string) {
  if (!unifiedUrl.value) return null;
  try {
    const url = new URL(unifiedUrl.value);
    url.searchParams.set('format', format);
    return url.toString();
  } catch {
    return null;
  }
}

const shadowrocketUrl = computed(() => formatUrl('shadowrocket'));
const v2rayUrl = computed(() => formatUrl('v2ray'));

async function copy(label: string, value: string) {
  if (!props.open || !secret.value) return;
  const attempt = generation;
  copyError.value = '';
  copied.value = '';
  if (feedbackTimer) window.clearTimeout(feedbackTimer);
  feedbackTimer = undefined;
  try { await navigator.clipboard.writeText(value); }
  catch {
    if (generation === attempt && props.open && secret.value) {
      copyError.value = '剪贴板不可用，请手动复制订阅链接。';
    }
    return;
  }
  if (generation !== attempt || !props.open || !secret.value) return;
  copied.value = label;
  feedbackTimer = window.setTimeout(() => {
    if (generation === attempt && copied.value === label) copied.value = '';
    feedbackTimer = undefined;
  }, 1600);
}
</script>

<template>
  <Modal
    v-if="open && secret"
    :open="true"
    :get-container="false"
    :destroy-on-close="true"
    :closable="false"
    :mask-closable="false"
    :keyboard="false"
    :width="720"
    @cancel="close"
  >
    <template #title>
      <div class="flex items-center justify-between gap-4">
        <Space>
          <KeyRound :size="20" />
          <span id="secret-title">一次性交付</span>
        </Space>
        <Button type="text" aria-label="关闭" title="关闭" @click="close">
          <template #icon><X :size="18" /></template>
        </Button>
      </div>
    </template>
    <Space direction="vertical" class="w-full" :size="16">
      <p class="text-muted-foreground">{{ displayOnce ? '关闭或五分钟后清除交付内容。' : '链接固定，关闭弹窗后仍可通过订阅链接入口再次查看。' }}</p>
      <Alert v-if="displayOnce" type="warning" show-icon message="链接仅在服务端加密保存；可在订阅列表重新打开，撤销后不能再读取。浏览器不会保存 Token 或订阅 URL。" />
      <Alert v-else type="info" show-icon message="这是固定订阅链接。服务端不会轮换链接，撤销订阅后链接才会失效。" />
      <Alert v-if="copyError" type="error" :message="copyError" />
      <Alert v-if="secret.published_revision === null" type="warning" show-icon message="订阅已创建，节点就绪后自动发布。发布前链接暂不可用。" />
      <Alert v-else-if="typeof secret.published_revision === 'number'" type="success" show-icon message="订阅已发布，链接现在可用。" />
      <Alert type="info" message="统一链接默认返回 Mihomo 配置，包含所有已发布且受支持的协议。" />
      <div v-if="unifiedUrl && qrCode" class="flex flex-col items-center gap-2 rounded border border-border p-4" data-testid="subscription-qrcode-panel">
        <img :src="qrCode" alt="订阅链接二维码" data-testid="subscription-qrcode" class="size-60" />
        <span class="text-sm text-muted-foreground">扫码导入统一订阅链接</span>
      </div>
      <Descriptions :column="1" bordered layout="vertical">
        <Descriptions.Item label="Token">
          <div class="flex items-start justify-between gap-3">
            <code class="min-w-0 break-all">{{ secret.token }}</code>
            <Button data-testid="copy-token" @click="copy('token', secret.token)">
              <template #icon>
                <Check v-if="copied === 'token'" :size="16" />
                <Clipboard v-else :size="16" />
              </template>
              {{ copied === 'token' ? '已复制' : '复制' }}
            </Button>
          </div>
        </Descriptions.Item>
        <Descriptions.Item v-if="unifiedUrl" label="统一订阅链接">
          <div class="flex items-start justify-between gap-3">
            <code data-testid="unified-url" class="min-w-0 break-all">{{ unifiedUrl }}</code>
            <Button aria-label="复制统一订阅链接" title="复制统一订阅链接" @click="copy('unified-url', unifiedUrl)">
              <template #icon>
                <Check v-if="copied === 'unified-url'" :size="16" />
                <Clipboard v-else :size="16" />
              </template>
              {{ copied === 'unified-url' ? '已复制' : '复制订阅链接' }}
            </Button>
          </div>
        </Descriptions.Item>
        <Descriptions.Item v-if="shadowrocketUrl" label="小火箭订阅链接">
          <div class="flex items-start justify-between gap-3">
            <code data-testid="shadowrocket-url" class="min-w-0 break-all">{{ shadowrocketUrl }}</code>
            <Button aria-label="复制小火箭链接" title="复制小火箭链接" @click="copy('shadowrocket-url', shadowrocketUrl)">
              <template #icon>
                <Check v-if="copied === 'shadowrocket-url'" :size="16" />
                <Clipboard v-else :size="16" />
              </template>
              {{ copied === 'shadowrocket-url' ? '已复制' : '复制小火箭链接' }}
            </Button>
          </div>
        </Descriptions.Item>
        <Descriptions.Item v-if="v2rayUrl" label="V2Ray 订阅链接">
          <div class="flex items-start justify-between gap-3">
            <code data-testid="v2ray-url" class="min-w-0 break-all">{{ v2rayUrl }}</code>
            <Button aria-label="复制 V2Ray 链接" title="复制 V2Ray 链接" @click="copy('v2ray-url', v2rayUrl)">
              <template #icon>
                <Check v-if="copied === 'v2ray-url'" :size="16" />
                <Clipboard v-else :size="16" />
              </template>
              {{ copied === 'v2ray-url' ? '已复制' : '复制 V2Ray 链接' }}
            </Button>
          </div>
        </Descriptions.Item>
      </Descriptions>
    </Space>
    <template #footer>
      <Button type="primary" @click="close">我已安全保存并关闭</Button>
    </template>
  </Modal>
</template>
