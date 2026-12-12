import { enableAutoUnmount, mount } from '@vue/test-utils';

import DangerConfirm from './DangerConfirm.vue';

enableAutoUnmount(afterEach);
afterEach(() => vi.unstubAllGlobals());

const labels = { title: '确认删除服务器', description: '提交前请核对目标服务器。' };
const preview = {
  id: '11111111-1111-4111-8111-111111111111',
  kind: 'node.delete',
  target_id: '22222222-2222-4222-8222-222222222222',
  required_phrase: '确认删除服务器',
  expires_at: new Date(Date.now() + 300_000).toISOString(),
  snapshot: {
    impacted_profiles: [{ id: '33333333-3333-4333-8333-333333333333', name: '共享设备' }],
  },
};

describe('DangerConfirm', () => {
  it('只有确认文本精确匹配且预览未过期时提交全新幂等键', async () => {
    vi.stubGlobal('crypto', { randomUUID: () => '44444444-4444-4444-8444-444444444444' });
    const wrapper = mount(DangerConfirm, { props: { ...labels, open: true, preview } });
    const button = wrapper.get('[data-testid="danger-submit"]');
    expect(button.attributes('disabled')).toBeDefined();

    await wrapper.get('[aria-label="确认文本"]').setValue(preview.required_phrase);
    expect(button.attributes('disabled')).toBeUndefined();
    await button.trigger('click');

    expect(wrapper.emitted('confirm')?.[0]).toEqual([
      {
        preview_id: preview.id,
        confirmation: preview.required_phrase,
        idempotency_key: '44444444-4444-4444-8444-444444444444',
      },
    ]);
  });

  it('预览刷新后清除旧确认文本，必须重新确认', async () => {
    const wrapper = mount(DangerConfirm, {
      props: { ...labels, open: true, preview },
    });
    await wrapper.get('[aria-label="确认文本"]').setValue(preview.required_phrase);
    await wrapper.setProps({
      preview: { ...preview, id: '55555555-5555-4555-8555-555555555555' },
    });

    expect((wrapper.get('[aria-label="确认文本"]').element as HTMLInputElement).value).toBe('');
    expect(wrapper.get('[data-testid="danger-submit"]').attributes('disabled')).toBeDefined();
  });

  it('预览失败时停止加载并提供手动刷新，禁止继续提交', async () => {
    const wrapper = mount(DangerConfirm, {
      props: { ...labels, open: true, preview: null },
    });
    expect(wrapper.text()).toContain('正在生成');
    await wrapper.setProps({ errorMessage: '预览请求失败' });
    expect(wrapper.text()).toContain('预览请求失败');
    expect(wrapper.text()).not.toContain('正在生成');
    expect(wrapper.find('a[href="/system"]').exists()).toBe(false);
    expect(wrapper.get('[data-testid="danger-submit"]').attributes('disabled')).toBeDefined();
    await wrapper.findAll('button').find((button) => button.text().includes('刷新预览'))!.trigger('click');
    expect(wrapper.emitted('refresh')).toHaveLength(1);
    expect(wrapper.emitted('confirm')).toBeUndefined();
  });
});
