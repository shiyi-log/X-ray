import { flushPromises, mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { createMemoryHistory, createRouter } from 'vue-router';

import { useSessionStore } from '@/stores/session';

import LoginView from './login.vue';

async function mountLogin() {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/login', component: { template: '<div />' } },
      { path: '/overview', component: { template: '<div />' } },
    ],
  });
  await router.push('/login?redirect=/overview');
  const wrapper = mount(LoginView, {
    global: { plugins: [createPinia(), router] },
  });
  await flushPromises();
  return { wrapper, router };
}

describe('安全登录', () => {
  beforeEach(() => setActivePinia(createPinia()));

  it('未绑定验证器时密码登录保留服务端会话，并且不保存密码', async () => {
    const password = 'test-only-local-password';
    const fetch = vi.fn(async (input: RequestInfo | URL) => {
      const body = String(input).endsWith('/csrf')
        ? { csrf_token: 'csrf' }
        : { authenticated: true, mfa_required: false, mfa_enabled: false, admin: { username: 'admin' }, expires_at: '2035-11-08T16:00:00Z' };
      return new Response(JSON.stringify(body), {
        status: 200, headers: { 'Content-Type': 'application/json' },
      });
    });
    vi.stubGlobal('fetch', fetch);
    const { wrapper, router } = await mountLogin();
    try {
      await wrapper.get('[data-testid="username"]').setValue('admin');
      await wrapper.get('[data-testid="password"]').setValue(password);
      await wrapper.get('[aria-label="login"]').trigger('click');
      await vi.waitFor(() => expect(router.currentRoute.value.path).toBe('/overview'));
      expect(wrapper.find('[data-testid="totp-code"]').exists()).toBe(false);
      expect(useSessionStore().session).toMatchObject({ authenticated: true, mfa_enabled: false });
      expect((wrapper.get('[data-testid="password"]').element as HTMLInputElement).value).toBe('');
      expect(JSON.stringify({ ...localStorage })).not.toContain(password);
      expect(JSON.stringify({ ...sessionStorage })).not.toContain(password);
      expect(localStorage.getItem('accessToken')).toBeNull();
    } finally {
      wrapper.unmount();
    }
  });

  it('密码阶段只进入 MFA，不创建前端令牌', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        if (String(input).endsWith('/csrf')) {
          return new Response(JSON.stringify({ csrf_token: 'csrf' }), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        }
        return new Response(
          JSON.stringify({
            challenge_id: '11111111-1111-4111-8111-111111111111',
            mfa_required: true,
            totp_setup_required: false,
            expires_at: '2026-09-17T12:00:00Z',
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        );
      }),
    );
    const { wrapper } = await mountLogin();

    await wrapper.get('[data-testid="username"]').setValue('admin');
    await wrapper.get('[data-testid="password"]').setValue('correct horse battery staple');
    await wrapper.get('[aria-label="login"]').trigger('click');
    await flushPromises();

    await vi.waitFor(() => expect(wrapper.find('[data-testid="totp-code"]').exists()).toBe(true));
    expect(localStorage.getItem('accessToken')).toBeNull();
    wrapper.unmount();
  });

  it.each([200, 503])('本地登录能力查询返回 %i 时，密码和动态码页面均无恢复码入口', async (status) => {
    const fetch = vi.fn(async (input: RequestInfo | URL) => {
      const path = String(input);
      if (path.endsWith('/local-login/status')) {
        return Response.json({ enabled: false }, { status });
      }
      if (path.endsWith('/csrf')) return Response.json({ csrf_token: 'csrf' });
      if (path.endsWith('/login')) {
        return Response.json({
          challenge_id: '11111111-1111-4111-8111-111111111111',
          mfa_required: true,
          totp_setup_required: false,
        });
      }
      if (path.endsWith('/totp/verify')) {
        return Response.json({ authenticated: true, mfa_enabled: true, mfa_required: false });
      }
      throw new Error('Unexpected auth request');
    });
    vi.stubGlobal('fetch', fetch);
    const { wrapper, router } = await mountLogin();
    const expectNoRecovery = () => {
      expect(wrapper.text()).not.toContain('恢复码');
      expect(wrapper.find('[data-testid="use-recovery"], [data-testid="recovery-code"]').exists()).toBe(false);
    };
    try {
      expectNoRecovery();
      await wrapper.get('[data-testid="username"]').setValue('admin');
      await wrapper.get('[data-testid="password"]').setValue('test-only-local-password');
      await wrapper.get('[aria-label="login"]').trigger('click');
      await vi.waitFor(() => expect(wrapper.find('[data-testid="totp-code"]').exists()).toBe(true));
      expectNoRecovery();
      const code = wrapper.get('[data-testid="totp-code"]');
      expect(code.attributes('inputmode')).toBe('numeric');
      expect(code.attributes('autocomplete')).toBe('one-time-code');
      await code.setValue('123456');
      await wrapper.get('form').trigger('submit');
      await vi.waitFor(() => expect(router.currentRoute.value.path).toBe('/overview'));
      expect(fetch.mock.calls.map(([path]) => String(path))).toContain('/api/v1/auth/totp/verify');
    } finally {
      wrapper.unmount();
    }
  });

  it('服务端开放本地能力时，一键登录建立会话并跳转', async () => {
    const fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = String(input);
      if (path.endsWith('/csrf')) {
        return new Response(JSON.stringify({ csrf_token: 'csrf' }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      if (path.endsWith('/local-login/status')) {
        return new Response(JSON.stringify({ enabled: true }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      if (path.endsWith('/local-login') && init?.method === 'POST') {
        return new Response(
          JSON.stringify({
            authenticated: true,
            mfa_required: false,
            mfa_enabled: false,
            admin: { username: 'admin' },
            expires_at: '2026-10-31T06:00:00Z',
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        );
      }
      throw new Error('Unexpected auth request');
    });
    vi.stubGlobal('fetch', fetch);
    const { wrapper, router } = await mountLogin();

    expect(wrapper.get('[data-testid="local-one-click-login"]').text()).toContain('本地一键登录');
    await wrapper.get('[data-testid="local-one-click-login"]').trigger('click');
    await vi.waitFor(() => expect(router.currentRoute.value.path).toBe('/overview'));
    expect(fetch).toHaveBeenCalledWith(
      '/api/v1/auth/local-login',
      expect.objectContaining({ method: 'POST' }),
    );
    const loginCall = fetch.mock.calls.find(([input, init]) =>
      String(input).endsWith('/local-login') && init?.method === 'POST',
    );
    expect(new Headers(loginCall?.[1]?.headers).get('X-CSRFToken')).toBe('csrf');
    expect(wrapper.find('[data-testid="use-recovery"]').exists()).toBe(false);
    wrapper.unmount();
  });
});
