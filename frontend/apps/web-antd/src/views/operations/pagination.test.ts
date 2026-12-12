import { flushPromises, mount, RouterLinkStub } from '@vue/test-utils';

import Audit from '../audit/index.vue';
import Operations from './index.vue';

describe('管理列表分页', () => {
  afterEach(() => vi.unstubAllGlobals());

  it.each([
    { view: Operations, path: '/api/v1/operations/' },
    { view: Audit, path: '/api/v1/audit-events/' },
  ])('$path 可以查看第 26 条并刷新当前页', async ({ view, path }) => {
    const requests: string[] = [];
    vi.stubGlobal('fetch', async (input: string) => {
      requests.push(input);
      const page = Number(new URL(input, 'https://example.test').searchParams.get('page') || 1);
      const items = Array.from({ length: page === 1 ? 25 : 1 }, (_, i) => {
        const id = (page - 1) * 25 + i + 1;
        const target = { target_type: 'node', target_id: 'server-' + id };
        return view === Audit
          ? { ...target, id, action: 'node.create', result: 'SUCCEEDED', created_at: '2026-12-13T00:00:00Z' }
          : { ...target, id: String(id), kind: 'node.create', status: 'SUCCEEDED' };
      });
      return Response.json({ items, total: 26, page, page_size: 25 });
    });
    const wrapper = mount(view, { global: { stubs: { RouterLink: RouterLinkStub } } });
    try {
      await flushPromises();
      expect(wrapper.text()).toContain('server-25');
      await wrapper.get('.ant-pagination-item-2').trigger('click');
      await flushPromises();
      expect(wrapper.text()).toContain('server-26');
      expect(wrapper.text()).not.toContain('server-25');
      await wrapper.get('button[aria-label="刷新"]').trigger('click');
      await flushPromises();
      expect(requests).toEqual([1, 2, 2].map(page => path + '?page=' + page + '&page_size=25'));
      expect(wrapper.text()).toContain('server-26');
    } finally {
      wrapper.unmount();
    }
  });
});
