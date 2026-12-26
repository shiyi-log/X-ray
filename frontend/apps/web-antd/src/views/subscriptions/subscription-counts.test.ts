import { flushPromises, mount } from '@vue/test-utils';
import { createMemoryHistory, createRouter } from 'vue-router';

import { resourcesApi, type AccessProfile, type Subscription } from '@/api/resources';

import SubscriptionList from './index.vue';

const oneReady = { expected: 1, assigned: 1, ready: 1, published: 1 };
const notReady = { expected: 3, assigned: 3, ready: 2, published: 2 };
const notAssigned = { expected: 3, assigned: 2, ready: 2, published: 2 };

function subscriptionPage(counts?: Subscription['node_counts'], revision = 1) {
  const subscription = {
    id: 'subscription-1',
    pool_id: 'pool-1',
    pool_name: 'Singapore',
    profile_id: 'profile-1',
    profile_name: 'phone',
    status: 'ACTIVE',
    current_token_status: 'ACTIVE',
    token_epoch: 1,
    current_revision: revision,
    public_version: `v${revision}`,
    revision_usable: true,
    // 模拟旧版响应中整个核对字段缺失的情况。
    ...(counts === undefined ? {} : { node_counts: counts }),
    formats: ['mihomo'],
    unavailable_reasons: {},
    created_at: '2026-11-06T00:00:00Z',
    updated_at: '2026-11-06T00:00:00Z',
  } as Subscription;
  return { items: [subscription], total: 1, page: 1, page_size: 25 };
}

function mountList() {
  vi.spyOn(resourcesApi, 'accessProfiles').mockResolvedValue({
    items: [] as AccessProfile[],
    total: 0,
    page: 1,
    page_size: 25,
  });
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/', component: SubscriptionList }],
  });
  return mount(SubscriptionList, { attachTo: document.body, global: { plugins: [router] } });
}

describe('subscription node count reconciliation', () => {
  it.each([
    ['NOT_READY', true, '节点未就绪', '部分已分配节点尚未通过健康检查', 'warning', notReady],
    ['ASSIGNMENT', true, '节点分配不一致', '已分配节点数量与节点池目标不一致', 'error', notAssigned],
    ['NOT_PUBLISHED', true, '订阅待同步', '健康节点尚未全部发布到当前订阅', 'warning', oneReady],
    [undefined, true, '节点不匹配', '订阅节点与节点池不一致', 'warning', notReady],
    ['UNKNOWN', true, '节点不匹配', '订阅节点与节点池不一致', 'warning', notReady],
    ['OK', true, '节点不匹配', '订阅节点与节点池不一致', 'warning', oneReady],
    [undefined, false, '节点一致', '当前订阅节点与节点池一致', 'success', oneReady],
    ['OK', false, '节点一致', '当前订阅节点与节点池一致', 'success', oneReady],
  ] as const)('节点核对原因 %s、mismatch=%s 时显示 %s', async (reason, mismatch, label, title, color, counts) => {
    vi.spyOn(resourcesApi, 'subscriptions').mockResolvedValue(subscriptionPage({
      ...counts,
      mismatch,
      // 旧版响应可能没有原因，后续版本的原因也可能超出当前枚举。
      ...(reason === undefined ? {} : { mismatch_reason: reason }),
    } as Subscription['node_counts']));
    const wrapper = mountList();
    try {
      await flushPromises();
      const row = wrapper.get('tr[data-row-key="profile-1"]');
      expect(row.text()).toContain(`已分配 ${counts.assigned} / ${counts.expected}`);
      expect(row.text()).toContain(`健康 ${counts.ready}`);
      expect(row.text()).toContain(`已发布 ${counts.published}`);
      const tag = row.get('td .ant-tag[title]');
      expect(tag.text()).toBe(label);
      expect(tag.attributes('title')).toBe(title);
      expect(tag.classes()).toContain(`ant-tag-${color}`);
    } finally {
      wrapper.unmount();
    }
  });

  it('等量替换节点后提示待同步，重新发布并刷新后恢复一致', async () => {
    const subscriptions = vi.spyOn(resourcesApi, 'subscriptions')
      .mockResolvedValueOnce(subscriptionPage({ ...oneReady, mismatch: true, mismatch_reason: 'NOT_PUBLISHED' }))
      .mockResolvedValue(subscriptionPage({ ...oneReady, mismatch: false, mismatch_reason: 'OK' }, 2));
    const wrapper = mountList();
    try {
      await flushPromises();
      const tag = () => wrapper.get('tr[data-row-key="profile-1"] td .ant-tag[title]');
      expect(tag().text()).toBe('订阅待同步');
      expect(tag().classes()).toContain('ant-tag-warning');
      await wrapper.get('button[aria-label="刷新订阅池"]').trigger('click');
      await flushPromises();
      expect(subscriptions).toHaveBeenCalledTimes(2);
      expect(tag().text()).toBe('节点一致');
      expect(tag().classes()).toContain('ant-tag-success');
      expect(tag().attributes('title')).toBe('当前订阅节点与节点池一致');
    } finally {
      wrapper.unmount();
    }
  });

  it('缺少节点核对结果时显示未核对', async () => {
    vi.spyOn(resourcesApi, 'subscriptions').mockResolvedValue(subscriptionPage());
    const wrapper = mountList();
    try {
      await flushPromises();
      const row = wrapper.get('tr[data-row-key="profile-1"]');
      expect(row.text()).toContain('未核对');
      expect(row.find('td .ant-tag[title]').exists()).toBe(false);
    } finally {
      wrapper.unmount();
    }
  });
});
