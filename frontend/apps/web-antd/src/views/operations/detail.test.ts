import { flushPromises, mount } from '@vue/test-utils';
import { createMemoryHistory, createRouter } from 'vue-router';

import OperationDetail from './detail.vue';

describe('订阅池删除进度', () => {
  afterEach(() => vi.unstubAllGlobals());

  it.each([
    [false, 'SUCCEEDED', '未签发订阅链接', '无需清理节点凭据'],
    [true, 'SUCCEEDED', '链接已撤销', '无需清理节点凭据'],
    [true, 'PARTIALLY_SUCCEEDED', '链接已撤销', '节点访问撤销未确认'],
  ] as const)('链接失效为 %s、任务为 %s 时只展示已确认的结果', async (issued, status, message, progress) => {
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [{ path: '/operations/:id', component: OperationDetail }],
    });
    await router.push('/operations/test');
    const nodes = status === 'PARTIALLY_SUCCEEDED'
      ? [
          'REVOCATION_PROBE_UNCONFIRMED',
          'REVOCATION_POSITIVE_CONTROL_UNAVAILABLE',
          'REVOCATION_PROTOCOL_UNSUPPORTED',
          'NEW_UNRECOGNIZED_ERROR',
        ].map((code, index) => ({
          node_id: `node-${index}`, status: 'REVOCATION_UNCONFIRMED', last_error_code: code,
        }))
      : [];
    vi.stubGlobal('fetch', vi.fn(async () => Response.json({
      id: 'test', kind: 'subscription.revoke', status, link_revoked: issued,
      steps: [], revocation_nodes: nodes, can_cancel: false,
    })));
    const wrapper = mount(OperationDetail, { global: { plugins: [router] } });
    try {
      await flushPromises();
      expect(wrapper.text()).toContain(message);
      expect(wrapper.text()).toContain(progress);
      if (!issued) expect(wrapper.text()).not.toContain('链接已撤销');
      if (status === 'SUCCEEDED') expect(wrapper.text()).not.toContain('节点访问撤销未确认');
      if (status === 'PARTIALLY_SUCCEEDED') {
        expect(wrapper.text()).toContain('重试未完成项');
        expect(wrapper.get('[data-row-key="node-0"]').text()).toContain('核对节点配置版本');
        expect(wrapper.get('[data-row-key="node-1"]').text()).toContain('缺少同协议的对照凭据');
        expect(wrapper.get('[data-row-key="node-2"]').text()).toContain('当前协议不支持自动验证');
        expect(wrapper.get('[data-row-key="node-3"]').text()).toContain('NEW_UNRECOGNIZED_ERROR');
      }
    } finally { wrapper.unmount(); }
  });
});
