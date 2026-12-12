<script setup lang="ts">
import { computed, onMounted, onScopeDispose, ref } from 'vue';

import { Alert, Button, Input, Space, Tag } from 'ant-design-vue';

import { useSessionStore } from '@/stores/session';

const session = useSessionStore();
const enrollmentCode = ref('');
const busy = ref(false);
const errorMessage = ref('');
const setupExpiresAt = ref('');
let disposed = false;

const canEnroll = computed(() => session.authenticated && session.session?.mfa_enabled === false);
const enrollmentActive = computed(() => Boolean(session.sensitive.setupSecret));
const recoveryCodesVisible = computed(() => session.sensitive.recoveryCodes.length > 0);

onMounted(async () => {
  if (session.loaded) return;
  try {
    await session.loadSession();
  } catch {
    errorMessage.value = '无法读取当前认证状态，请刷新页面重试。';
  }
});
onScopeDispose(() => {
  disposed = true;
  enrollmentCode.value = '';
  session.clearSensitive();
});

function clearEnrollment() {
  session.clearSensitive();
  enrollmentCode.value = '';
  setupExpiresAt.value = '';
}

async function beginEnrollment() {
  if (busy.value || !canEnroll.value) return;
  errorMessage.value = '';
  clearEnrollment();
  busy.value = true;
  try {
    const setup = await session.beginTotpSetup();
    if (disposed) session.clearSensitive();
    else setupExpiresAt.value = setup.expires_at;
  } catch (error) {
    if (!disposed) errorMessage.value = error instanceof Error ? error.message : '无法开始绑定';
  } finally {
    busy.value = false;
  }
}

async function confirmEnrollment() {
  if (busy.value || !canEnroll.value || !enrollmentCode.value.trim()) return;
  errorMessage.value = '';
  busy.value = true;
  try {
    await session.confirmTotp(enrollmentCode.value.trim());
    if (disposed) session.clearSensitive();
  } catch (error) {
    if (!disposed) errorMessage.value = error instanceof Error ? error.message : '绑定验证失败';
  } finally {
    enrollmentCode.value = '';
    busy.value = false;
  }
}
</script>

<template>
  <section aria-labelledby="account-security-title" class="border-t border-border pt-5">
    <h2 id="account-security-title" class="mb-4 text-base font-semibold">账号安全</h2>
    <Alert v-if="errorMessage" type="error" show-icon role="alert" :message="errorMessage" />
    <Space v-if="session.authenticated" direction="vertical" class="w-full" :size="16">
      <p v-if="session.session?.mfa_enabled"><Tag color="success">已绑定验证器</Tag>登录时需要输入密码和动态验证码。</p>
      <p v-else-if="canEnroll"><Tag>可选</Tag>未绑定验证器，使用密码登录。你可以自行选择绑定。</p>
      <template v-if="recoveryCodesVisible">
        <Alert type="warning" show-icon role="note" message="请安全保存恢复码，关闭后不会再次显示。" />
        <ol class="grid gap-2 sm:grid-cols-2">
          <li v-for="item in session.sensitive.recoveryCodes" :key="item"><code>{{ item }}</code></li>
        </ol>
        <Button data-testid="acknowledge-optional-totp" @click="clearEnrollment">我已安全保存</Button>
      </template>
      <form v-else-if="enrollmentActive" data-testid="confirm-optional-totp" class="grid max-w-lg gap-3" @submit.prevent="confirmEnrollment">
        <p>在你的验证器中录入此绑定密钥，再输入动态验证码完成绑定：</p>
        <code class="break-all" aria-label="验证器绑定密钥">{{ session.sensitive.setupSecret }}</code>
        <p class="text-xs text-muted-foreground">绑定信息有效期至 {{ new Date(setupExpiresAt).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai' }) }}。取消后仍使用密码登录。</p>
        <Input v-model:value="enrollmentCode" aria-label="绑定验证码" inputmode="numeric" autocomplete="one-time-code" :disabled="busy" />
        <Space>
          <Button type="primary" html-type="submit" :loading="busy">确认绑定</Button>
          <Button data-testid="cancel-optional-totp" :disabled="busy" @click="clearEnrollment">取消绑定</Button>
        </Space>
      </form>
      <Button v-else-if="canEnroll" data-testid="begin-optional-totp" :disabled="busy" :loading="busy" @click="beginEnrollment">绑定验证器（可选）</Button>
    </Space>
  </section>
</template>
