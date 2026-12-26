import { createPinia } from 'pinia';
import { onTestFinished } from 'vitest';
import { defineComponent, h } from 'vue';
import {
  createMemoryHistory,
  createRouter,
  loadRouteLocation,
  RouterView,
  type RouteRecordRaw,
} from 'vue-router';
import { flushPromises, mount } from '@vue/test-utils';

import { preferences, updatePreferences } from '@vben/preferences';

import LayoutContent from '../../../../packages/effects/layouts/src/basic/content/content.vue';

import { initComponentAdapter } from '@/adapter/components';
import { resourcesApi } from '@/api/resources';
import { useSessionStore } from '@/stores/session';

import { installSessionGuards } from './guards';
import { businessRoutes } from './index';

// 保留真实弹窗、传送和关闭回调，仅关闭 DOM 测试环境无法可靠完成的弹窗 CSS 动画。
// 路由切换继续使用 Vben 的真实 Transition 和 KeepAlive。
vi.mock('ant-design-vue', async (importOriginal) => {
  const ant = await importOriginal<typeof import('ant-design-vue')>();
  return {
    ...ant,
    Modal: {
      ...ant.Modal,
      props: {
        ...ant.Modal.props,
        transitionName: { type: String, default: '' },
        maskTransitionName: { type: String, default: '' },
      },
    },
  };
});

const pages = [
  ['/overview', '总览'],
  ['/cloud-accounts', '云账号'],
  ['/node-pools', '服务器表'],
  ['/nodes', '服务器管理'],
  ['/operations', '操作中心'],
  ['/subscriptions', '订阅池'],
  ['/audit', '审计日志'],
  ['/system', '系统设置'],
  ['/operations/local-operation', '操作详情'],
] as const;

function createTestRouter() {
  const root = businessRoutes.find((route) => route.name === 'Root')!;
  return createRouter({
    history: createMemoryHistory(),
    routes: [{ ...root, component: LayoutContent } as RouteRecordRaw],
  });
}

// 先加载实际路由模块，避免把首次编译九个页面的时间算进交互用例。
const warmup = createTestRouter();
await Promise.all(pages.map(([path]) => loadRouteLocation(warmup.resolve(path))));

// Vue 的切页动画跨渲染帧完成。等待实际 DOM 状态并保留最后一次断言的错误位置。
async function afterRender<T>(check: () => T): Promise<T> {
  for (let frame = 0; ; frame += 1) {
    await new Promise<void>((resolve) => requestAnimationFrame(() => resolve()));
    await flushPromises();
    try {
      return check();
    } catch (error) {
      if (frame === 29) throw error;
    }
  }
}

function setupNavigation() {
  // 不让页面的定时刷新消费为下一次导航准备的请求结果。
  vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
  onTestFinished(() => { vi.useRealTimers(); });
  const warn = vi.spyOn(console, 'warn').mockImplementation(() => {});
  const error = vi.spyOn(console, 'error').mockImplementation(() => {});
  const fetch = vi.fn(async (input: string) => {
    if (input !== '/api/v1/operations/local-operation/') {
      throw new Error('Unexpected network request');
    }
    return new Response(JSON.stringify({
      id: 'local-operation', kind: '', status: 'SUCCEEDED',
      steps: [], revocation_nodes: [], can_cancel: false,
    }), { status: 200, headers: { 'Content-Type': 'application/json' } });
  });
  vi.stubGlobal('fetch', fetch);
  const page = { items: [], total: 0, page: 1, page_size: 20 };
  vi.spyOn(resourcesApi, 'overview').mockResolvedValue({
    security_mode: 'NORMAL', counts: {}, recent_operations: [], recent_audit: [],
  } as never);
  vi.spyOn(resourcesApi, 'system').mockResolvedValue({
    version: 'local-test', environment: 'test', debug: false,
    allowed_hosts: [], csrf_trusted_origins: [],
  } as never);
  for (const name of [
    'cloudAccounts', 'nodePools', 'nodes', 'operations',
    'accessProfiles', 'subscriptions', 'auditEvents',
  ] as const) {
    vi.spyOn(resourcesApi, name).mockResolvedValue(page);
  }
  const pinia = createPinia();
  useSessionStore(pinia).applySession({
    authenticated: true, mfa_required: false, mfa_enabled: false,
    admin: { username: 'local-test' }, expires_at: null,
  });
  const router = createTestRouter();
  installSessionGuards(router);
  const savedTransition = { ...preferences.transition };
  const savedKeepAlive = preferences.tabbar.keepAlive;
  updatePreferences({
    transition: { enable: true, name: 'fade-slide' },
    tabbar: { keepAlive: true },
  });

  const render = () => mount(defineComponent({ render: () => h(RouterView) }), {
    attachTo: document.body,
    global: {
      plugins: [pinia, router, { install: initComponentAdapter }],
      stubs: { transition: false, 'transition-group': false },
    },
  });
  let wrapper: ReturnType<typeof render>;
  onTestFinished(() => {
    wrapper?.unmount();
    updatePreferences({
      transition: savedTransition,
      tabbar: { keepAlive: savedKeepAlive },
    });
    vi.unstubAllGlobals();
  });

  async function visit(path: string, title: string) {
    await router.push(path);
    wrapper ??= render();
    // out-in 过渡会先移除旧页面，等目标标题和请求结果都已呈现。
    await afterRender(() => {
      expect(wrapper.find('h1').exists(), `missing page heading for ${path}`).toBe(true);
      expect(wrapper.get('h1').text()).toBe(title);
      expect(wrapper.find('[role="status"]').exists(), `still loading ${path}`).toBe(false);
    });
    await flushPromises();
    expect(wrapper.find('.ant-alert-error').exists(), `unexpected alert on ${path}`).toBe(false);
    return wrapper;
  }

  function checkConsole() {
    expect(warn.mock.calls.map((args) => String(args[0]))).toEqual([]);
    expect(error).not.toHaveBeenCalled();
  }

  return { checkConsole, fetch, router, visit };
}

describe('business page navigation inside the Vben content layout', () => {
  // 相邻场景在同一页面交接，保留原有的每一条跨页路径和回访断言。
  it.each([
    { name: '总览和云账号复访', requests: 0, steps: [pages[0], pages[1], pages[2], pages[1], pages[0]] },
    { name: '服务器表到订阅池', requests: 0, steps: pages.slice(2, 6) },
    { name: '订阅池到操作详情再到云账号', requests: 1, steps: [...pages.slice(5), pages[1]] },
  ])('真实过渡下的导航：$name', async ({ steps, requests }) => {
    const { checkConsole, fetch, router, visit } = setupNavigation();
    for (const [path, title] of steps) {
      await visit(path, title);
      if (path === '/node-pools') {
        expect(router.currentRoute.value.meta.title).toBe('服务器表');
      }
    }
    expect(fetch).toHaveBeenCalledTimes(requests);
    checkConsole();
  }, 30_000);

  it.each([
    ['/cloud-accounts', '云账号', '添加账号', '添加云账号'],
    ['/node-pools', '服务器表', '设置台数', '设置台数'],
    ['/nodes', '服务器管理', '设置台数', '设置台数'],
    ['/nodes', '服务器管理', '创建服务器', '创建服务器'],
  ])('%s 上的%s打开并关闭“%s”后仍保留当前路由', async (path, title, buttonText, dialogTitle) => {
    const { checkConsole, router, visit } = setupNavigation();
    const wrapper = await visit(path, title);
    const button = wrapper.findAll('button').find((item) => item.text().trim() === buttonText);
    expect(button, `missing button on ${path}`).toBeDefined();
    await button!.trigger('click');
    const visibleDialogs = () => [...document.querySelectorAll<HTMLElement>('[role="dialog"]')]
      .filter((item) => item.style.display !== 'none');
    const dialog = await afterRender(() => {
      const [visible] = visibleDialogs();
      expect(visible, `missing dialog on ${path}`).toBeDefined();
      expect(visible!.textContent).toContain(dialogTitle);
      expect(visible!.querySelector('.ant-modal-close')).not.toBeNull();
      return visible!;
    });
    dialog.querySelector<HTMLElement>('.ant-modal-close')!.click();
    // 关闭时弹窗可能被隐藏或卸载，重新查询以排除仍可见的替代节点。
    await afterRender(() => expect(visibleDialogs()).toHaveLength(0));
    expect(router.currentRoute.value.path).toBe(path);
    expect(wrapper.get('h1').text()).toBe(title);
    checkConsole();
  });

  it('重新进入服务器管理后可以重试失败请求', async () => {
    const { checkConsole, router, visit } = setupNavigation();
    const wrapper = await visit('/nodes', '服务器管理');
    await visit('/overview', '总览');
    vi.mocked(resourcesApi.nodes).mockRejectedValueOnce(new Error('本地模拟网络错误'));
    await router.push('/nodes');
    await afterRender(() => {
      expect(wrapper.find('h1').exists()).toBe(true);
      expect(wrapper.get('h1').text()).toBe('服务器管理');
      expect(wrapper.find('.ant-alert-error').exists()).toBe(true);
      expect(wrapper.get('.ant-alert-error').text()).toContain('本地模拟网络错误');
    });
    await wrapper.get('[aria-label="重试"]').trigger('click');
    await afterRender(() => {
      expect(wrapper.find('.ant-alert-error').exists()).toBe(false);
      expect(wrapper.text()).toContain('暂无服务器');
    });
    checkConsole();
  });
});
