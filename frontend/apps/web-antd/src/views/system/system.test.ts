import { flushPromises, mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';

import { resetCsrfToken } from '@/api/request';
import { useSessionStore } from '@/stores/session';

import { resourcesApi, type SystemInfo } from '@/api/resources';

import SystemSettings from './index.vue';

const systemInfo: SystemInfo = {
  version: '0.14.9',
  environment: 'test',
  debug: false,
  allowed_hosts: ['localhost'],
  csrf_trusted_origins: [],
  provider_identity_network: { enabled: false, source: 'ENVIRONMENT' },
  node_status_sync: {
    enabled: false,
    interval_minutes: 60,
    last_scheduled_at: null,
    source: 'DEFAULT',
  },
  node_pool_sync: {
    enabled: false,
    interval_minutes: 15,
    creation_templates: [],
    last_scheduled_at: null,
    source: 'DEFAULT',
  },
  node_daily_restart: {
    enabled: false,
    time: '04:00',
    timezone: 'Asia/Shanghai',
    last_scheduled_at: null,
    source: 'DEFAULT',
  },
  usage_sync: {
    enabled: true,
    interval_minutes: 1,
    last_scheduled_at: null,
    source: 'DEFAULT',
  },
};

function mountSystemSettings(mfaEnabled = false) {
  const pinia = createPinia();
  setActivePinia(pinia);
  useSessionStore().applySession({ authenticated: true, mfa_required: false, mfa_enabled: mfaEnabled, admin: { username: 'admin' }, expires_at: '2035-11-08T16:00:00Z' });
  return mount(SystemSettings, {
    attachTo: document.body,
    global: { plugins: [pinia], stubs: { transition: false, 'transition-group': false } },
  });
}

describe('system provider identity network setting', () => {
  it('loads the effective value and source, then saves a toggle while disabling the control', async () => {
    vi.spyOn(resourcesApi, 'system').mockResolvedValue(systemInfo);
    let resolveUpdate!: (value: SystemInfo) => void;
    const update = vi.spyOn(resourcesApi, 'updateSystem').mockImplementation(
      () => new Promise((resolve) => { resolveUpdate = resolve; }),
    );
    const wrapper = mountSystemSettings();

    try {
      await flushPromises();
      expect(wrapper.text()).toContain('环境变量默认值');
      expect(wrapper.text()).toContain('否');
      expect(wrapper.text()).toContain('不授予云资源写入权限');
      expect(wrapper.text()).toContain('重复时间');
      expect((wrapper.get('input[aria-label="同步重复时间（分钟）"]').element as HTMLInputElement).value).toBe('60');

      const toggle = wrapper.get('[role="switch"]');
      expect(toggle.attributes('aria-checked')).toBe('false');
      await toggle.trigger('click');
      await vi.waitFor(() => expect(update).toHaveBeenCalledWith({
        provider_identity_network_enabled: true,
      }));
      expect(wrapper.get('[role="switch"]').attributes('disabled')).toBeDefined();

      resolveUpdate({
        ...systemInfo,
        provider_identity_network: { enabled: true, source: 'DATABASE' },
      });
      await flushPromises();
      expect(wrapper.text()).toContain('数据库设置');
      expect(wrapper.get('[role="switch"]').attributes('aria-checked')).toBe('true');
      expect(wrapper.get('[role="switch"]').attributes('disabled')).toBeUndefined();
    } finally {
      wrapper.unmount();
    }
  });

  it('saves the recurring node status interval in minutes', async () => {
    vi.spyOn(resourcesApi, 'system').mockResolvedValue(systemInfo);
    const update = vi.spyOn(resourcesApi, 'updateSystem').mockResolvedValue({
      ...systemInfo,
      node_status_sync: { ...systemInfo.node_status_sync, interval_minutes: 30 },
    });
    const wrapper = mountSystemSettings();

    try {
      await flushPromises();
      const intervalInput = wrapper.get('input[aria-label="同步重复时间（分钟）"]');
      await intervalInput.setValue('30');
      await wrapper.findAll('button').find((button) => button.text().includes('保存间隔'))!.trigger('click');
      await flushPromises();
      expect(update).toHaveBeenCalledWith({ node_status_sync_interval_minutes: 30 });
    } finally {
      wrapper.unmount();
    }
  });

  it('keeps the last effective value and shows an error when saving fails', async () => {
    vi.spyOn(resourcesApi, 'system').mockResolvedValue(systemInfo);
    vi.spyOn(resourcesApi, 'updateSystem').mockRejectedValue(new Error('设置保存失败'));
    const wrapper = mountSystemSettings();

    try {
      await flushPromises();
      await wrapper.get('[role="switch"]').trigger('click');
      await flushPromises();

      expect(wrapper.get('[role="switch"]').attributes('aria-checked')).toBe('false');
      expect(wrapper.get('[role="alert"]').text()).toContain('设置保存失败');
    } finally {
      wrapper.unmount();
    }
  });

  it('shows the normal page error state without exposing an active toggle after load failure', async () => {
    vi.spyOn(resourcesApi, 'system').mockRejectedValue(new Error('系统设置加载失败'));
    const wrapper = mountSystemSettings();

    try {
      await flushPromises();
      expect(wrapper.get('[role="alert"]').text()).toContain('系统设置加载失败');
      expect(wrapper.find('[role="switch"]').exists()).toBe(false);
    } finally {
      wrapper.unmount();
    }
  });
});

describe('node automation settings', () => {
  it('在默认关闭的同步开关旁说明 IPv4 故障处理与每日重启相互独立', async () => {
    vi.spyOn(resourcesApi, 'system').mockResolvedValue(systemInfo);
    const update = vi.spyOn(resourcesApi, 'updateSystem').mockResolvedValue({
      ...systemInfo, node_status_sync: { ...systemInfo.node_status_sync, enabled: true },
    });
    const wrapper = mountSystemSettings();
    try {
      await flushPromises();
      const toggle = wrapper.get('[aria-label="服务器状态同步"]');
      expect(toggle.attributes('aria-checked')).toBe('false');
      const warning = toggle.element.closest('tr')?.textContent;
      expect(warning).toContain('IPv4 连续 3 轮失败');
      expect(warning).toContain('每次故障只自动尝试一次停机再启动');
      expect(warning).toContain('独立于每日重启');
      expect(warning).toContain('动态 IPv4 可能变化');
      expect(warning).toContain('重新核验');
      expect(warning).toContain('通过后恢复发布');
      expect(warning).toContain('IPv6');
      expect(wrapper.text()).not.toContain('不会创建、启停或删除');
      await toggle.trigger('click');
      await flushPromises();
      expect(update).toHaveBeenCalledExactlyOnceWith({ node_status_sync_enabled: true });
      expect(wrapper.get('[aria-label="每日服务器重启"]').attributes('aria-checked')).toBe('false');
    } finally { wrapper.unmount(); }
  });

  it('saves the server alignment interval independently of template settings', async () => {
    vi.spyOn(resourcesApi, 'system').mockResolvedValue(systemInfo);
    const update = vi.spyOn(resourcesApi, 'updateSystem').mockResolvedValue(systemInfo);
    const wrapper = mountSystemSettings();

    try {
      await flushPromises();
      expect(wrapper.find('input[aria-label="创建模板地区"]').exists()).toBe(false);
      await wrapper.get('input[aria-label="服务器同步间隔（分钟）"]').setValue('30');
      await wrapper.findAll('button').find((button) => button.text().includes('保存服务器同步间隔'))!.trigger('click');
      await flushPromises();
      expect(update).toHaveBeenCalledExactlyOnceWith({ node_pool_sync_interval_minutes: 30 });
    } finally {
      wrapper.unmount();
    }
  });

  it('saves the daily restart local time and timezone', async () => {
    vi.spyOn(resourcesApi, 'system').mockResolvedValue(systemInfo);
    const update = vi.spyOn(resourcesApi, 'updateSystem').mockResolvedValue(systemInfo);
    const wrapper = mountSystemSettings();

    try {
      await flushPromises();
      await wrapper.get('input[aria-label="每日重启时间"]').setValue('05:30');
      await wrapper.get('input[aria-label="每日重启时区"]').setValue('America/New_York');
      await wrapper.findAll('button').find((button) => button.text().includes('保存重启计划'))!.trigger('click');
      await flushPromises();
      expect(update).toHaveBeenCalledWith({
        node_daily_restart_time: '05:30',
        node_daily_restart_timezone: 'America/New_York',
      });
    } finally {
      wrapper.unmount();
    }
  });

  it('saves the scheduled traffic and subscription usage sync interval', async () => {
    vi.spyOn(resourcesApi, 'system').mockResolvedValue(systemInfo);
    const update = vi.spyOn(resourcesApi, 'updateSystem').mockResolvedValue(systemInfo);
    const wrapper = mountSystemSettings();

    try {
      await flushPromises();
      await wrapper.get('input[aria-label="流量同步间隔（分钟）"]').setValue('10');
      await wrapper.findAll('button').find((button) => button.text().includes('保存流量间隔'))!.trigger('click');
      await flushPromises();
      expect(update).toHaveBeenCalledWith({ usage_sync_interval_minutes: 10 });
    } finally {
      wrapper.unmount();
    }
  });
});


describe('optional administrator authenticator', () => {
  const requests: Array<{ path: string; body: Record<string, unknown> }> = [];
  beforeEach(() => {
    resetCsrfToken();
    requests.length = 0;
    vi.spyOn(resourcesApi, 'system').mockResolvedValue(systemInfo);
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = String(input);
      let body: unknown;
      if (path.endsWith('/csrf')) body = { csrf_token: 'csrf' };
      else {
        const payload = JSON.parse(String(init?.body || '{}')) as Record<string, unknown>;
        requests.push({ path, body: payload });
        if (path.endsWith('/totp/setup')) body = { challenge_id: '11111111-1111-4111-8111-111111111111', secret: 'test-only-enrollment-key', otpauth_uri: '', expires_at: '2035-11-08T15:30:00Z' };
        else if (path.endsWith('/totp/confirm')) body = { authenticated: true, mfa_required: false, mfa_enabled: true, admin: { username: 'admin' }, expires_at: '2035-11-08T16:00:00Z', recovery_codes: ['test-only-recovery-code'] };
        else throw new Error('Unexpected authentication request');
      }
      return new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } });
    }));
  });
  afterEach(() => vi.unstubAllGlobals());

  it('未绑定的管理员可以直接选择绑定，打开设置不会主动发起验证', async () => {
    const wrapper = mountSystemSettings();
    try {
      await flushPromises();
      expect(wrapper.text()).toContain('未绑定验证器，使用密码登录');
      expect(wrapper.find('input[autocomplete="current-password"]').exists()).toBe(false);
      expect(wrapper.find('input[autocomplete="one-time-code"]').exists()).toBe(false);
      expect(wrapper.get('[data-testid="begin-optional-totp"]').attributes('disabled')).toBeUndefined();
      expect(requests).toEqual([]);
    } finally { wrapper.unmount(); }
  });

  it('已绑定时只显示登录验证说明，不再显示重复验证表单或绑定按钮', async () => {
    const wrapper = mountSystemSettings(true);
    try {
      await flushPromises();
      expect(wrapper.text()).toContain('已绑定验证器');
      expect(wrapper.find('[data-testid="begin-optional-totp"]').exists()).toBe(false);
      expect(wrapper.find('input[autocomplete="current-password"]').exists()).toBe(false);
      expect(wrapper.find('input[autocomplete="one-time-code"]').exists()).toBe(false);
      expect(requests).toEqual([]);
    } finally { wrapper.unmount(); }
  });

  it('登录会话失效后不再提供绑定入口', async () => {
    const wrapper = mountSystemSettings();
    try {
      await flushPromises();
      useSessionStore().applySession(null);
      await flushPromises();
      expect(wrapper.find('[data-testid="begin-optional-totp"]').exists()).toBe(false);
      expect(wrapper.text()).not.toContain('已绑定验证器');
      expect(requests).toEqual([]);
    } finally { wrapper.unmount(); }
  });

  it('starts enrollment only on explicit action and clears the setup key when cancelled or unmounted', async () => {
    const wrapper = mountSystemSettings();
    try {
      await flushPromises();
      await wrapper.get('[data-testid="begin-optional-totp"]').trigger('click');
      await flushPromises();
      expect(wrapper.text()).toContain('test-only-enrollment-key');
      expect(requests).toEqual([{ path: '/api/v1/auth/totp/setup', body: {} }]);
      expect(useSessionStore().sensitive.challengeId).toBe('11111111-1111-4111-8111-111111111111');
      await wrapper.get('[data-testid="cancel-optional-totp"]').trigger('click');
      expect(wrapper.text()).not.toContain('test-only-enrollment-key');
      expect(useSessionStore().sensitive.setupSecret).toBe('');
      expect(useSessionStore().session).toMatchObject({ authenticated: true, mfa_enabled: false });
      await wrapper.get('[data-testid="begin-optional-totp"]').trigger('click');
      await flushPromises();
      expect(useSessionStore().sensitive.setupSecret).toBe('test-only-enrollment-key');
    } finally { wrapper.unmount(); }
    expect(useSessionStore().sensitive.setupSecret).toBe('');
    expect(useSessionStore().sensitive.challengeId).toBe('');
  });

  it('confirms the explicit enrollment and removes one-time recovery codes after acknowledgement', async () => {
    const wrapper = mountSystemSettings();
    try {
      await flushPromises();
      await wrapper.get('[data-testid="begin-optional-totp"]').trigger('click');
      await flushPromises();
      await wrapper.get('input[aria-label="绑定验证码"]').setValue('654321');
      await wrapper.get('[data-testid="confirm-optional-totp"]').trigger('submit');
      await flushPromises();
      expect(requests[1]).toEqual({ path: '/api/v1/auth/totp/confirm', body: { challenge_id: '11111111-1111-4111-8111-111111111111', code: '654321' } });
      expect(useSessionStore().session).toMatchObject({ mfa_enabled: true });
      expect(wrapper.text()).toContain('test-only-recovery-code');
      expect(wrapper.text()).not.toContain('test-only-enrollment-key');
      expect(JSON.stringify({ ...localStorage })).not.toContain('test-only-recovery-code');
      await wrapper.get('[data-testid="acknowledge-optional-totp"]').trigger('click');
      expect(wrapper.text()).not.toContain('test-only-recovery-code');
      expect(useSessionStore().sensitive.recoveryCodes).toEqual([]);
      expect(useSessionStore().session).not.toHaveProperty('recovery_codes');
    } finally { wrapper.unmount(); }
  });
});
