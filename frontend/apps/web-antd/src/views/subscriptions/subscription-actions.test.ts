import { flushPromises, mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { createMemoryHistory, createRouter } from 'vue-router';

import { registerSensitiveClearer, resetCsrfToken } from '@/api/request';
import { useSessionStore } from '@/stores/session';

import SubscriptionList from './index.vue';

const subscription = {
  id: 'subscription-1', pool_id: 'pool', pool_name: 'pool', profile_id: 'profile-1',
  profile_name: 'phone', status: 'ACTIVE', current_token_status: 'ACTIVE', token_epoch: 1,
  current_revision: 1, public_version: 'v1', revision_usable: true, formats: ['mihomo'],
  unavailable_reasons: {}, created_at: '2026-11-06T00:00:00Z', updated_at: '2026-11-06T00:00:00Z',
};
const profile = { id: 'profile-2', name: 'tablet', status: 'ACTIVE', publishing_frozen: false, credential_count: 0, subscription_id: null };
const page = (items: unknown[]) => ({ items, total: items.length, page: 1, page_size: 25 });
function response(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
}
function button(root: ReturnType<typeof mount>, text: string) {
  const found = root.findAll('button').find((item) => item.text().replace(/\s/g, '').includes(text));
  expect(found, `missing action: ${text}`).toBeDefined();
  return found!;
}
function mountList({ realTransitions = true } = {}) {
  const pinia = createPinia();
  setActivePinia(pinia);
  useSessionStore().applySession({ authenticated: true, mfa_enabled: false, mfa_required: false, admin: { username: 'admin' }, expires_at: null });
  const router = createRouter({ history: createMemoryHistory(), routes: [] });
  return mount(SubscriptionList, {
    attachTo: document.body,
    global: {
      plugins: [pinia, router],
      stubs: { transition: !realTransitions, 'transition-group': !realTransitions },
    },
  });
}

describe('subscription sensitive actions and link entry', () => {
  beforeEach(() => {
    resetCsrfToken();
    // 只由刷新用例推进轮询，避免真实计时打断分页请求次数断言。
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it('翻页时中止已签发和待签发的后台请求，迟到快照不能覆盖新页', async () => {
    const late = Promise.withResolvers<void>();
    const signals: Array<AbortSignal | null | undefined> = [];
    const reads: number[] = [];
    let defer = false;
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(String(input), 'https://example.test');
      const current = Number(url.searchParams.get('page'));
      const pending = url.pathname === '/api/v1/access-profiles/';
      if (!pending) reads.push(current);
      if (defer) {
        signals.push(init?.signal);
        await late.promise;
      }
      if (pending) return response(page([]));
      return response({
        page: current, total: 2, page_size: 1,
        items: [{ ...subscription, profile_name: `phone-${current}` }],
      });
    }));
    const wrapper = mountList();
    try {
      await flushPromises();
      defer = true;
      await vi.advanceTimersByTimeAsync(30_000);
      expect(signals).toHaveLength(2);
      defer = false;
      await wrapper.get('.ant-pagination-item-2').trigger('click');
      await flushPromises();
      expect(signals.map((signal) => signal?.aborted)).toEqual([true, true]);
      late.resolve();
      await flushPromises();
      expect(wrapper.get('table').text()).toContain('phone-2');
      await vi.advanceTimersByTimeAsync(30_000);
      expect(reads).toEqual([1, 1, 2, 2]);
    } finally {
      late.resolve();
      wrapper.unmount();
    }
  });

  it('切回可见页面刷新池内两类记录，保留搜索词，弹窗中暂停轮询', async () => {
    const visibility = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible');
    const queries: string[] = [];
    let profileReads = 0;
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const url = new URL(String(input), 'https://example.test');
      if (url.pathname === '/api/v1/access-profiles/') {
        profileReads += 1;
        return response(page(profileReads > 1 ? [{ ...profile, name: 'phone-pending' }] : []));
      }
      queries.push(url.searchParams.get('q') || '');
      return response(page([{ ...subscription, profile_name: `phone-${queries.length}` }]));
    }));
    const wrapper = mountList();
    try {
      await flushPromises();
      await wrapper.get('input[aria-label="搜索订阅名称"]').setValue('phone');
      await wrapper.get('.ant-input-search-button').trigger('click');
      await flushPromises();
      visibility.mockReturnValue('hidden');
      document.dispatchEvent(new Event('visibilitychange'));
      await vi.advanceTimersByTimeAsync(30_000);
      expect(queries).toEqual(['', 'phone']);
      visibility.mockReturnValue('visible');
      document.dispatchEvent(new Event('visibilitychange'));
      await flushPromises();
      expect(queries).toEqual(['', 'phone', 'phone']);
      expect(profileReads).toBe(2);
      expect(wrapper.get('table').text()).toContain('phone-3');
      expect(wrapper.get('table').text()).toContain('phone-pending');
      await button(wrapper, '订阅链接').trigger('click');
      await flushPromises();
      await vi.advanceTimersByTimeAsync(30_000);
      expect(queries).toHaveLength(4);
      expect(profileReads).toBe(2);
    } finally {
      wrapper.unmount();
      visibility.mockRestore();
    }
  });

  it.each([
    ['phone', '/api/v1/subscriptions/subscription-1/', 0],
    ['tablet', '/api/v1/access-profiles/profile-2/', undefined],
    ['phone', '/api/v1/subscriptions/subscription-1/', 2],
    ['tablet', '/api/v1/access-profiles/profile-2/', 1],
  ] as const)('单击删除 %s，直接提交一次并按 %s 返回的未确认节点数 %s 提示', async (name, url, unconfirmed) => {
    const requests: string[] = [];
    let removed = false;
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = new URL(String(input), 'https://example.test');
      if (path.pathname.endsWith('/csrf')) return response({ csrf_token: 'fixture-csrf' });
      if (init?.method !== 'GET') {
        requests.push(path.pathname);
        expect(init?.method).toBe('DELETE');
        expect(new Headers(init?.headers).get('Idempotency-Key')).toMatch(/^[a-f0-9-]{36}$/);
        expect(new Headers(init?.headers).has('X-CSRFToken')).toBe(true);
        expect(init?.body).toBeUndefined();
        removed = true;
        return response({
          operation_id: 'op-1', status: 'PENDING', link_revoked: name === 'phone',
          unconfirmed_nodes: unconfirmed,
        }, 202);
      }
      expect(path.searchParams.get('in_pool')).toBe('true');
      if (path.pathname === '/api/v1/access-profiles/') {
        return response(page(removed && name === 'tablet' ? [] : [profile]));
      }
      return response(page(removed && name === 'phone' ? [] : [subscription]));
    }));
    const wrapper = mountList();
    try {
      await flushPromises();
      const remove = wrapper.get(`button[aria-label="删除订阅${name}"]`);
      await Promise.all([remove.trigger('click'), remove.trigger('click')]);
      await flushPromises();
      expect(requests).toEqual([url]);
      expect(document.querySelector('[role="dialog"]')).toBeNull();
      expect(wrapper.get('table').text()).not.toContain(name);
      expect(wrapper.get('table').text()).toContain(name === 'phone' ? 'tablet' : 'phone');
      expect(wrapper.text()).toContain('共 1 条记录');
      expect(wrapper.text().includes('订阅链接已失效')).toBe(name === 'phone');
      const notice = wrapper.get(unconfirmed ? '.ant-alert-warning[role="alert"]' : '.ant-alert-success[role="status"]');
      expect(notice.text()).toContain(`已从订阅池删除「${name}」`);
      expect(notice.get('a[href="/operations/op-1"]').text()).toContain('查看清理进度');
      if (unconfirmed) {
        expect(notice.text()).toContain(`${unconfirmed} 个节点`);
        expect(notice.text()).toContain('已导入的客户端可能仍可连接');
        if (name === 'tablet') expect(notice.text()).toContain('未签发订阅链接');
      } else {
        expect(notice.text()).not.toContain('仍可连接');
      }
    } finally { wrapper.unmount(); }
  });

  it('删除末页最后一条后返回上一页，保留其他订阅', async () => {
    let deleted = false;
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(String(input), 'https://example.test');
      if (url.pathname.endsWith('/csrf')) return response({ csrf_token: 'fixture-csrf' });
      if (init?.method === 'DELETE') {
        deleted = true;
        return response({ operation_id: 'op-last', link_revoked: false }, 202);
      }
      if (url.pathname === '/api/v1/access-profiles/') return response(page(deleted ? [] : [profile]));
      const current = Number(url.searchParams.get('page'));
      return response({ page: current, items: current === 1 ? [subscription] : [], total: 1, page_size: 1 });
    }));
    const wrapper = mountList();
    try {
      await flushPromises();
      await wrapper.get('.ant-pagination-item-2').trigger('click');
      await flushPromises();
      await wrapper.get('button[aria-label="删除订阅tablet"]').trigger('click');
      await flushPromises();
      expect(wrapper.get('table').text()).toContain('phone');
      expect(wrapper.text()).toContain('共 1 条记录');
      expect(wrapper.find('.ant-pagination-item-2').exists()).toBe(false);
    } finally { wrapper.unmount(); }
  });

  it('删除失败保留原行并允许重试，不显示二次确认', async () => {
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = String(input);
      if (path.endsWith('/csrf')) return response({ csrf_token: 'fixture-csrf' });
      if (init?.method === 'DELETE') return response({ code: 'NOT_READY', message: '节点状态未确认' }, 409);
      return response(page(path.startsWith('/api/v1/access-profiles/') ? [] : [subscription]));
    }));
    const wrapper = mountList();
    try {
      await flushPromises();
      await wrapper.get('button[aria-label="删除订阅phone"]').trigger('click');
      await flushPromises();
      expect(wrapper.text()).toContain('节点状态未确认');
      expect(wrapper.get('button[aria-label="删除订阅phone"]').attributes('disabled')).toBeUndefined();
      expect(document.querySelector('[role="dialog"]')).toBeNull();
    } finally { wrapper.unmount(); }
  });

  it('shows issued and pending records in the same pool and searches pending names', async () => {
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const url = new URL(String(input), 'https://example.test');
      if (url.pathname === '/api/v1/access-profiles/') return response(page([profile]));
      return response(page(url.searchParams.get('q') ? [] : [subscription]));
    }));
    const wrapper = mountList();

    try {
      await flushPromises();
      expect(wrapper.findAll('table')).toHaveLength(1);
      expect(wrapper.get('table').text()).toContain('phone');
      expect(wrapper.get('table').text()).toContain('tablet');
      expect(wrapper.get(`tr[data-row-key="${profile.id}"]`).text()).toContain('未签发');
      expect(wrapper.text()).not.toContain('当前没有已签发的 Token');
      await wrapper.get('input[aria-label="搜索订阅名称"]').setValue('tablet');
      await wrapper.get('.ant-input-search-button').trigger('click');
      await flushPromises();
      expect(wrapper.get('table').text()).toContain('tablet');
      expect(wrapper.get('table').text()).not.toContain('phone');
    } finally { wrapper.unmount(); }
  });

  it('keeps pending records from later profile pages reachable in the pool pager', async () => {
    const issued = Array.from({ length: 25 }, (_, idx) => ({
      ...subscription, id: `sub-${idx}`, profile_id: `linked-${idx}`, profile_name: `phone-${idx}`,
    }));
    const profilePages: number[] = [];
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const url = new URL(String(input), 'https://example.test');
      const current = Number(url.searchParams.get('page') || 1);
      if (url.pathname === '/api/v1/access-profiles/') {
        profilePages.push(current);
        const items = current === 1
          ? [{ ...profile, id: 'linked-0', name: 'phone-0', subscription_id: 'sub-0' }]
          : [profile];
        return response({ items, total: 2, page: current, page_size: 1 });
      }
      return response({ items: current === 1 ? issued : [], total: issued.length, page: current, page_size: 25 });
    }));
    const wrapper = mountList();

    try {
      await flushPromises();
      expect(profilePages).toEqual([1, 2]);
      expect(wrapper.get('table').text()).not.toContain('tablet');
      await wrapper.get('.ant-pagination-item-2').trigger('click');
      await flushPromises();
      expect(wrapper.get('table').text()).toContain('tablet');
      expect(wrapper.get('table').text()).not.toContain('phone-0');
      expect(profilePages).toEqual([1, 2]);
    } finally { wrapper.unmount(); }
  });

  it('keeps a record seen on an issued page out of a stale pending snapshot on later pages', async () => {
    const issued = Array.from({ length: 25 }, (_, idx) => ({
      ...subscription, id: `sub-${idx}`, profile_id: `linked-${idx}`, profile_name: `phone-${idx}`,
    }));
    const staleProfile = { ...profile, id: 'linked-0', name: 'phone-0' };
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const url = new URL(String(input), 'https://example.test');
      const current = Number(url.searchParams.get('page') || 1);
      if (url.pathname === '/api/v1/access-profiles/') return response(page([staleProfile, profile]));
      return response({ items: current === 1 ? issued : [], total: issued.length, page: current, page_size: 25 });
    }));
    const wrapper = mountList();

    try {
      await flushPromises();
      expect(wrapper.get('tr[data-row-key="linked-0"]').text()).toContain('Token #1');
      expect(wrapper.text()).toContain('共 26 条记录');
      await wrapper.get('.ant-pagination-item-2').trigger('click');
      await flushPromises();
      expect(wrapper.find('tr[data-row-key="linked-0"]').exists()).toBe(false);
      expect(wrapper.get(`tr[data-row-key="${profile.id}"]`).text()).toContain('未签发');
      expect(wrapper.text()).toContain('共 26 条记录');
    } finally { wrapper.unmount(); }
  });

  it.each(['success', 'failure'] as const)(
    'keeps issued records available after the page split changes and the pending refresh reports %s',
    async (refresh) => {
      const issued = Array.from({ length: 25 }, (_, idx) => ({
        ...subscription, id: `sub-${idx}`, profile_id: `linked-${idx}`, profile_name: `phone-${idx}`,
      }));
      const promoted = { ...profile, id: 'promoted', name: 'aardvark' };
      const promotedSubscription = {
        ...subscription, id: 'sub-promoted', profile_id: promoted.id, profile_name: promoted.name,
      };
      let promotedByAnotherSession = false;
      let profileRequests = 0;
      vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
        const url = new URL(String(input), 'https://example.test');
        if (url.pathname === '/api/v1/access-profiles/') {
          profileRequests += 1;
          if (promotedByAnotherSession && refresh === 'failure') {
            return response({ code: 'REQUEST_FAILED', message: '读取失败' }, 500);
          }
          return response(page([
            promotedByAnotherSession ? { ...promoted, subscription_id: promotedSubscription.id } : promoted,
            profile,
          ]));
        }
        const current = Number(url.searchParams.get('page') || 1);
        const allIssued = promotedByAnotherSession ? [promotedSubscription, ...issued] : issued;
        return response({
          items: allIssued.slice((current - 1) * 25, current * 25),
          total: allIssued.length, page: current, page_size: 25,
        });
      }));
      const wrapper = mountList();

      try {
        await flushPromises();
        expect(profileRequests).toBe(1);
        promotedByAnotherSession = true;
        await wrapper.get('.ant-pagination-item-2').trigger('click');
        await flushPromises();
        expect(wrapper.get('tr[data-row-key="linked-24"]').text()).toContain('Token #1');
        expect(wrapper.find('tr[data-row-key="promoted"]').exists()).toBe(false);
        expect(profileRequests).toBe(2);
        if (refresh === 'failure') {
          expect(wrapper.text()).toContain('待签发记录加载失败');
          expect(button(wrapper, '订阅链接').attributes('disabled')).toBeUndefined();
        } else {
          expect(wrapper.get(`tr[data-row-key="${profile.id}"]`).text()).toContain('未签发');
          expect(wrapper.text()).toContain('共 27 条记录');
        }
      } finally { wrapper.unmount(); }
    },
  );

  it('uses a single focused empty state for an empty subscription pool', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => response(page([]))));
    const wrapper = mountList();

    try {
      await flushPromises();
      expect(wrapper.findAll('.ant-empty')).toHaveLength(1);
      expect(wrapper.get('.ant-empty').text()).toContain('暂无订阅');
      expect(wrapper.text()).not.toContain('待签发 Token');
      expect(button(wrapper, '创建订阅').attributes('disabled')).toBeUndefined();
    } finally { wrapper.unmount(); }
  });

  it('shows waiting for first publication only when an active token exists', async () => {
    const waiting = { ...subscription, profile_name: 'waiting', current_revision: null, revision_usable: false };
    const revoked = {
      ...waiting, id: 'subscription-2', profile_id: 'profile-2', profile_name: 'revoked', current_token_status: 'REVOKED',
    };
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => response(
      page(String(input).startsWith('/api/v1/access-profiles/') ? [] : [waiting, revoked]),
    )));
    const wrapper = mountList();

    try {
      await flushPromises();
      const entries = wrapper.findAll('tbody tr');
      expect(entries.find((row) => row.text().includes('waiting'))?.text()).toContain('等待节点就绪');
      expect(entries.find((row) => row.text().includes('revoked'))?.text()).toContain('未发布');
    } finally { wrapper.unmount(); }
  });

  it('keeps issued subscriptions available if the pending records cannot be read', async () => {
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      return String(input).startsWith('/api/v1/access-profiles/')
        ? response({ code: 'REQUEST_FAILED', message: '读取失败' }, 500)
        : response(page([subscription]));
    }));
    const wrapper = mountList();

    try {
      await flushPromises();
      expect(wrapper.text()).toContain('待签发记录加载失败');
      expect(wrapper.get('table').text()).toContain('phone');
      expect(button(wrapper, '订阅链接').attributes('disabled')).toBeUndefined();
    } finally { wrapper.unmount(); }
  });

  it('reports a first-issuance failure without prompting for a password and permits retry', async () => {
    let issued = false;
    let issuanceWrites = 0;
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const path = String(input);
      if (path.endsWith('/csrf')) return response({ csrf_token: 'fixture-csrf' });
      if (path.endsWith('/subscription/')) {
        issuanceWrites += 1;
        issued = issuanceWrites > 1;
        return issued
          ? response({ subscription_id: 'new', token: 'fixture-token', url: 'https://example.test/s/fixture', display_once: true })
          : response({ code: 'ACTION_UNAVAILABLE', message: '签发暂不可用' }, 403);
      }
      if (path.startsWith('/api/v1/access-profiles/')) {
        return response(page([issued ? { ...profile, subscription_id: 'new' } : profile]));
      }
      return response(page(issued ? [{ ...subscription, id: 'new', profile_id: profile.id, profile_name: profile.name }] : []));
    }));
    const wrapper = mountList();
    try {
      await flushPromises();
      await button(wrapper, '签发Token').trigger('click');
      await flushPromises();
      expect(issuanceWrites).toBe(1);
      expect(document.querySelector('[aria-label="当前管理员密码"]')).toBeNull();
      expect(wrapper.text()).toContain('签发暂不可用');
      await button(wrapper, '签发Token').trigger('click');
      await flushPromises();
      expect(issuanceWrites).toBe(2);
      expect(wrapper.text()).toContain('复制订阅链接');
      expect(wrapper.findAll(`tr[data-row-key="${profile.id}"]`)).toHaveLength(1);
      expect(wrapper.get(`tr[data-row-key="${profile.id}"]`).text()).toContain('Token #1');
      expect(wrapper.get(`tr[data-row-key="${profile.id}"]`).text()).not.toContain('签发');
      expect(localStorage.length).toBe(0);
      expect(sessionStorage.length).toBe(0);
    } finally { wrapper.unmount(); }
  });

  it('opens history from the issued row using its subscription id', async () => {
    const requests: string[] = [];
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const path = String(input);
      if (path.includes('/tokens/')) {
        requests.push(path);
        return response(page([{
          id: 'token-history-item', subscription_id: subscription.id, token_epoch: 1,
          status: 'ACTIVE', is_current: true, created_at: '2026-11-06T00:00:00Z', revoked_at: null,
        }]));
      }
      return response(page(path.startsWith('/api/v1/access-profiles/') ? [] : [subscription]));
    }));
    const wrapper = mountList();

    try {
      await flushPromises();
      expect(wrapper.findAll('table')).toHaveLength(1);
      await wrapper.get('button[aria-label="phone的更多操作"]').trigger('click');
      await flushPromises();
      const history = Array.from(document.querySelectorAll<HTMLElement>('[role="menuitem"]'))
        .find((item) => item.textContent?.includes('Token 历史'));
      expect(history).toBeDefined();
      history!.click();
      await flushPromises();
      expect(requests).toEqual(['/api/v1/subscriptions/subscription-1/tokens/?page=1&page_size=25']);
      expect(wrapper.text()).toContain('撤销此 Token');
    } finally { wrapper.unmount(); }
  });

  it('opens the persistent subscription link directly without rotation confirmation', async () => {
    let links = 0;
    let rotations = 0;
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const path = String(input);
      if (path.endsWith('/csrf')) return response({ csrf_token: 'fixture-csrf' });
      if (path.endsWith('/link/')) {
        links += 1;
        return response({ subscription_id: 'subscription-1', token: 'fixture-token', url: 'https://example.test/s/fixed', display_once: false, stable: true });
      }
      if (path.endsWith('/rotate/')) { rotations += 1; return response({ subscription_id: 'subscription-1', token: 'fixture-token', url: 'https://example.test/s/new', display_once: true }); }
      if (path.startsWith('/api/v1/access-profiles/')) return response(page([]));
      return response(page([subscription]));
    }));
    const wrapper = mountList();
    try {
      await flushPromises();
      await button(wrapper, '订阅链接').trigger('click');
      await flushPromises();
      await flushPromises();
      expect(links).toBe(1);
      expect(rotations).toBe(0);
      expect(document.body.textContent).toContain('链接固定');
      expect(wrapper.text()).toContain('复制订阅链接');
      expect(wrapper.text()).toContain('复制小火箭链接');
      expect(wrapper.text()).toContain('复制 V2Ray 链接');
      expect(wrapper.find('[data-testid="subscription-qrcode"]').exists()).toBe(true);
    } finally { wrapper.unmount(); }
  });

  it('固定链接不可恢复时直接显示失败原因，保留当前会话', async () => {
    let linkReads = 0;
    let unexpectedRequests = 0;
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = String(input);
      if (path.startsWith('/api/v1/access-profiles/?')) return response(page([]));
      if (path.startsWith('/api/v1/subscriptions/?')) return response(page([subscription]));
      if (init?.method === 'GET' && path === `/api/v1/subscriptions/${subscription.id}/link/`) {
        linkReads += 1;
        return response({ code: 'SUBSCRIPTION_LINK_NOT_RECOVERABLE', message: '订阅链接不可恢复' }, 409);
      }
      unexpectedRequests += 1;
      throw new Error('发生非预期请求');
    }));
    // 只隔离过渡动画，保留真实表格、点击、请求处理和错误提示。
    const wrapper = mountList({ realTransitions: false });
    const session = useSessionStore();
    const cleared = vi.fn();
    const unregister = registerSensitiveClearer(cleared);
    try {
      await flushPromises();
      await button(wrapper, '订阅链接').trigger('click');
      await flushPromises();
      await vi.waitFor(() => {
        expect(wrapper.get('[role="alert"]').text()).toContain('订阅链接不可恢复');
      });
      expect(linkReads).toBe(1);
      expect(unexpectedRequests).toBe(0);
      expect(cleared).not.toHaveBeenCalled();
      expect(session.authenticated).toBe(true);
      expect(document.querySelector('[aria-label="当前管理员密码"]')).toBeNull();
      expect(wrapper.text()).not.toContain('复制订阅链接');
      expect(wrapper.find('[data-testid="subscription-qrcode"]').exists()).toBe(false);
    } finally {
      unregister();
      wrapper.unmount();
    }
  });
});
