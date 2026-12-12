import { flushPromises, mount, RouterLinkStub } from '@vue/test-utils';
import { h, KeepAlive, nextTick, ref } from 'vue';

import { resourcesApi } from '@/api/resources';

import Overview from './index.vue';

const global = { stubs: { RouterLink: RouterLinkStub } };

describe('总览订阅池统计', () => {
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    vi.useRealTimers();
  });

  it('离开页面时取消总览后台请求', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    const late = Promise.withResolvers<Response>();
    const get = vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) =>
      init?.signal ? late.promise : Response.json({ counts: { subscriptions: 1 } }));
    vi.stubGlobal('fetch', get);
    const wrapper = mount(Overview, { global });
    try {
      await flushPromises();
      await vi.advanceTimersByTimeAsync(30_000);
      expect(get).toHaveBeenCalledTimes(2);
    } finally {
      wrapper.unmount();
      late.resolve(Response.json({ counts: { subscriptions: 3 } }));
    }
    expect(get.mock.calls[1]?.[1]?.signal?.aborted).toBe(true);
  });

  it.each([
    [{ subscriptions: 7, subscription_pool: 1 }, 1],
    [{ subscriptions: 7, subscription_pool: 0 }, 0],
    [{ subscriptions: 7 }, 7],
  ] as const)('优先显示池内记录数，旧接口缺少该字段时兼容历史数 %j', async (counts, expected) => {
    vi.spyOn(resourcesApi, 'overview').mockResolvedValue({ counts });
    const wrapper = mount(Overview, { global });
    try {
      await flushPromises();
      expect(wrapper.get('[aria-label^="订阅池 "]').attributes('aria-label')).toBe(`订阅池 ${expected}`);
    } finally { wrapper.unmount(); }
  });

  it('只在总览可见时轮询，返回缓存页立即更新，卸载后停止', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    const visible = ref(true);
    let count = 0;
    const load = vi.spyOn(resourcesApi, 'overview').mockImplementation(async () => ({
      counts: { subscription_pool: ++count },
    }));
    const wrapper = mount({
      render: () => h(KeepAlive, null, () => visible.value ? h(Overview) : null),
    }, { global });
    try {
      await flushPromises();
      expect(load).toHaveBeenCalledTimes(1);
      visible.value = false;
      await nextTick();
      await vi.advanceTimersByTimeAsync(30_000);
      document.dispatchEvent(new Event('visibilitychange'));
      expect(load).toHaveBeenCalledTimes(1);
      visible.value = true;
      await flushPromises();
      expect(load).toHaveBeenCalledTimes(2);
      expect(wrapper.get('[aria-label="订阅池 2"]').text()).toContain('2');
      await vi.advanceTimersByTimeAsync(30_000);
      expect(load).toHaveBeenCalledTimes(3);
      expect(wrapper.get('[aria-label="订阅池 3"]').text()).toContain('3');
    } finally { wrapper.unmount(); }
    await vi.advanceTimersByTimeAsync(30_000);
    document.dispatchEvent(new Event('visibilitychange'));
    expect(load).toHaveBeenCalledTimes(3);
  });

  it('静默请求不覆盖后发的手动刷新，失败时保留最近一次成功值', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    const pending = Promise.withResolvers<{ counts: { subscriptions: number } }>();
    const load = vi.spyOn(resourcesApi, 'overview')
      .mockResolvedValueOnce({ counts: { subscriptions: 1 } })
      .mockReturnValueOnce(pending.promise)
      .mockResolvedValueOnce({ counts: { subscriptions: 2 } })
      .mockRejectedValue(new Error('刷新失败'));
    const wrapper = mount(Overview, { global });
    try {
      await flushPromises();
      await vi.advanceTimersByTimeAsync(60_000);
      expect(load).toHaveBeenCalledTimes(2);
      expect(wrapper.find('[aria-label="订阅池 1"]').exists()).toBe(true);
      await wrapper.get('button[aria-label="刷新"]').trigger('click');
      await flushPromises();
      pending.resolve({ counts: { subscriptions: 9 } });
      await flushPromises();
      await vi.advanceTimersByTimeAsync(30_000);
      expect(load).toHaveBeenCalledTimes(4);
      expect(wrapper.find('[aria-label="订阅池 2"]').exists()).toBe(true);
    } finally { wrapper.unmount(); }
  });
});
