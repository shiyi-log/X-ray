import { DOMWrapper, flushPromises, mount, RouterLinkStub } from '@vue/test-utils';
import { h, KeepAlive, nextTick, ref } from 'vue';

import { ApiError } from '@/api/request';
import {
  resourcesApi,
  SUPPORTED_REGIONS,
  type ManagedNode,
  type NodePool,
  type Page,
  type SystemInfo,
} from '@/api/resources';

import NodePools from './index.vue';

function quantityDialog() {
  return new DOMWrapper(document.querySelector('[role="dialog"]')!);
}

async function addRegion(dialog: ReturnType<typeof quantityDialog>, region: string) {
  const select = dialog.get('.ant-select-selector');
  await select.trigger('mousedown');
  await dialog.get('[aria-label="添加地区"] input[role="combobox"]').setValue(region);
  await flushPromises();
  const option = [...document.querySelectorAll<HTMLElement>('.ant-select-item-option')]
    .find((element) => element.textContent?.includes(region));
  expect(option).toBeDefined();
  option!.click();
  await flushPromises();
}

describe('node pool region allocation', () => {
  beforeEach(() => {
    vi.spyOn(resourcesApi, 'system').mockResolvedValue({
      provider_identity_network: { enabled: false, source: 'ENVIRONMENT' },
      node_status_sync: { enabled: false, interval_minutes: 60, last_scheduled_at: null, source: 'DEFAULT' },
      node_pool_sync: { creation_templates: [], enabled: false, interval_minutes: 15, last_scheduled_at: null, source: 'DEFAULT' },
      node_daily_restart: { enabled: false, time: '04:00', timezone: 'Asia/Shanghai', last_scheduled_at: null, source: 'DEFAULT' },
      usage_sync: { enabled: false, interval_minutes: 1, last_scheduled_at: null, source: 'DEFAULT' },
    });
    vi.spyOn(resourcesApi, 'cloudAccounts').mockResolvedValue({
      items: [], total: 0, page: 1, page_size: 20,
    });
    vi.spyOn(resourcesApi, 'nodes').mockResolvedValue({
      items: [], total: 0, page: 1, page_size: 25,
    });
  });

  it('返回缓存的服务器表时同步更新实例和配置，首次挂载只请求一次', async () => {
    const active = ref(true);
    const load = vi.mocked(resourcesApi.nodes).mockResolvedValueOnce({
      items: [{ id: 'node-1', name: '旧实例', provider: 'aws_lightsail', region: 'us-east-1' } as ManagedNode],
      total: 1, page: 1, page_size: 100,
    });
    const pools = vi.spyOn(resourcesApi, 'nodePools').mockResolvedValue({
      items: [], total: 0, page: 1, page_size: 20,
    });
    const wrapper = mount({
      render: () => h(KeepAlive, null, () => active.value ? h(NodePools) : null),
    });
    try {
      await flushPromises();
      expect(load).toHaveBeenCalledExactlyOnceWith(1, 100);
      expect(pools).toHaveBeenCalledTimes(1);
      expect(wrapper.text()).toContain('旧实例');
      active.value = false;
      await nextTick();
      active.value = true;
      await flushPromises();
      expect(load).toHaveBeenCalledTimes(2);
      expect(pools).toHaveBeenCalledTimes(2);
      expect(wrapper.text()).not.toContain('旧实例');
      expect(wrapper.text()).toContain('暂无受管 Lightsail 服务器');
    } finally { wrapper.unmount(); }
  });

  it('返回服务器表时保留有效页码，实例减少后回到可用页', async () => {
    const active = ref(true);
    const items = Array.from({ length: 11 }, (_, i) => ({
      id: String(i), name: `实例第${i + 1}台`, provider: 'aws_lightsail', region: 'us-east-1',
    } as ManagedNode));
    const load = vi.mocked(resourcesApi.nodes).mockResolvedValue({
      items, total: items.length, page: 1, page_size: 100,
    });
    vi.spyOn(resourcesApi, 'nodePools').mockResolvedValue({
      items: [], total: 0, page: 1, page_size: 20,
    });
    const wrapper = mount({
      render: () => h(KeepAlive, null, () => active.value ? h(NodePools) : null),
    });
    async function revisit() {
      active.value = false;
      await nextTick();
      active.value = true;
      await flushPromises();
    }
    try {
      await flushPromises();
      await wrapper.get('.ant-pagination-item-2').trigger('click');
      expect(wrapper.text()).toContain('实例第11台');
      await revisit();
      expect(wrapper.text()).toContain('实例第11台');
      load.mockResolvedValueOnce({ items: items.slice(0, 1), total: 1, page: 1, page_size: 100 });
      await revisit();
      expect(wrapper.text()).toContain('实例第1台');
      expect(wrapper.text()).not.toContain('实例第11台');
    } finally { wrapper.unmount(); }
  });

  it('服务器表等待所有资源加载结束后合并多次切回的刷新', async () => {
    const active = ref(true);
    let finish!: () => void;
    const wait = new Promise<void>((resolve) => { finish = resolve; });
    const page = { items: [], total: 0, page: 1, page_size: 20 };
    const pools = vi.spyOn(resourcesApi, 'nodePools').mockResolvedValue(page)
      .mockImplementationOnce(async () => { await wait; return page; });
    const wrapper = mount({
      render: () => h(KeepAlive, null, () => active.value ? h(NodePools) : null),
    });
    try {
      await flushPromises();
      for (let i = 0; i < 2; i++) {
        active.value = false;
        await nextTick();
        active.value = true;
        await nextTick();
      }
      expect(pools).toHaveBeenCalledTimes(1);
      expect(resourcesApi.nodes).toHaveBeenCalledTimes(1);
      finish();
      await flushPromises();
      expect(pools).toHaveBeenCalledTimes(2);
      expect(resourcesApi.nodes).toHaveBeenCalledTimes(2);
    } finally { finish(); wrapper.unmount(); }
  });

  it('edits only configured targets and preserves historical and hidden zero allocations', async () => {
    expect(SUPPORTED_REGIONS).toContain('eu-west-1');

    const page: Page<NodePool> & { allocation_write_guard: boolean } = {
      items: [{
        id: 'pool-1', name: 'IP', region: 'ap-southeast-1', quota: 3,
        allow_create: false,
        used: 1, available: 2,
        regions: ['ap-southeast-1', 'af-south-1'],
        allocations: [
          { region: 'ap-southeast-1', quota: 2, used: 1, available: 1 },
          { region: 'af-south-1', quota: 2, used: 1, available: 1 },
          { region: 'eu-west-1', quota: 0, used: 0, available: 0 },
        ],
      }],
      allocation_write_guard: true,
      total: 1,
      page: 1,
      page_size: 20,
    };
    vi.spyOn(resourcesApi, 'nodePools').mockResolvedValue(page);
    const updatePool = vi.spyOn(resourcesApi, 'updateNodePool').mockResolvedValue(page.items[0]!);
    const createPool = vi.spyOn(resourcesApi, 'createNodePool').mockResolvedValue(page.items[0]!);
    const wrapper = mount(NodePools, {
      attachTo: document.body,
      global: { stubs: { transition: false, 'transition-group': false } },
    });

    try {
      await flushPromises();
      expect(wrapper.text()).toContain('新加坡（ap-southeast-1）');
      expect(wrapper.text()).toContain('非洲（南非）（af-south-1）');
      expect(wrapper.text()).not.toContain('总额度');
      expect(wrapper.text()).not.toContain('占用');
      expect(wrapper.text()).not.toContain('可用');
      expect(wrapper.text()).not.toContain('1/2');
      expect(wrapper.text()).not.toContain('0/1');
      expect(wrapper.text()).not.toContain('暂停创建');
      expect(wrapper.get('[aria-label="允许创建服务器"]').attributes('aria-checked')).toBe('false');
      expect(wrapper.find('[aria-label="批量地区分配"]').exists()).toBe(false);
      expect(wrapper.find('[aria-label^="编辑地区"]').exists()).toBe(false);
      await wrapper.get('[aria-label="设置台数"]').trigger('click');
      await flushPromises();
      const dialog = quantityDialog();
      expect(dialog.text()).toContain('设置台数');
      expect(dialog.text()).toContain('非洲（南非）（af-south-1）（历史地区）');
      expect(dialog.findAll('input[aria-label$="目标台数"]')).toHaveLength(2);
      expect(dialog.find('[aria-label="允许创建服务器"]').exists()).toBe(false);
      await dialog.get('[aria-label="ap-southeast-1目标台数"]').setValue('4');
      expect(updatePool).not.toHaveBeenCalled();
      await dialog.get('.ant-modal-footer button.ant-btn-primary').trigger('click');
      await vi.waitFor(() => expect(updatePool).toHaveBeenCalledTimes(1));
      expect(updatePool).toHaveBeenCalledWith('pool-1', {
        expected_allocations: [
          { region: 'ap-southeast-1', quota: 2, used: 1 },
          { region: 'af-south-1', quota: 2, used: 1 },
          { region: 'eu-west-1', quota: 0, used: 0 },
        ],
        allocations: [
          { region: 'ap-southeast-1', quota: 4 },
          { region: 'af-south-1', quota: 2 },
          { region: 'eu-west-1', quota: 0 },
        ],
      });
      expect(createPool).not.toHaveBeenCalled();
    } finally {
      wrapper.unmount();
    }
  });

  it('creates the single pool only when no configuration exists', async () => {
    const emptyPage = { items: [], total: 0, page: 1, page_size: 20, allocation_write_guard: true };
    vi.spyOn(resourcesApi, 'nodePools').mockResolvedValue(emptyPage);
    const createPool = vi.spyOn(resourcesApi, 'createNodePool').mockResolvedValue({
      id: 'pool-1', name: 'IP', region: 'ap-southeast-1', quota: 3,
      allow_create: false,
      used: 0, available: 3,
      regions: ['ap-southeast-1'],
      allocations: [{ region: 'ap-southeast-1', quota: 3, used: 0, available: 3 }],
    });
    const updatePool = vi.spyOn(resourcesApi, 'updateNodePool');
    const wrapper = mount(NodePools, {
      attachTo: document.body,
      global: { stubs: { transition: false, 'transition-group': false } },
    });

    try {
      await flushPromises();
      await wrapper.get('[aria-label="设置台数"]').trigger('click');
      await flushPromises();
      const dialog = quantityDialog();
      expect(dialog.findAll('input[aria-label$="目标台数"]')).toHaveLength(0);
      expect(dialog.get('.ant-modal-footer button.ant-btn-primary').attributes('disabled')).toBeDefined();
      await addRegion(dialog, 'ap-southeast-1');
      await dialog.get('[aria-label="ap-southeast-1目标台数"]').setValue('3');
      await dialog.get('.ant-modal-footer button.ant-btn-primary').trigger('click');
      await vi.waitFor(() => expect(createPool).toHaveBeenCalledTimes(1));
      expect(createPool).toHaveBeenCalledWith({
        create_only: true,
        allocations: [{ region: 'ap-southeast-1', quota: 3 }],
      });
      expect(updatePool).not.toHaveBeenCalled();
    } finally {
      wrapper.unmount();
    }
  });

  it('keeps the draft after a failed save and reloads saved values after retry', async () => {
    const initialPool: NodePool = {
      id: 'pool-1', name: 'IP', region: 'us-east-1', quota: 1,
      allow_create: false, used: 0, available: 1,
      regions: ['us-east-1'],
      allocations: [{ region: 'us-east-1', quota: 1, used: 0, available: 1 }],
    };
    const savedPool: NodePool = {
      ...initialPool, quota: 2, available: 2,
      allocations: [{ region: 'us-east-1', quota: 2, used: 0, available: 2 }],
    };
    const pools = vi.spyOn(resourcesApi, 'nodePools')
      .mockResolvedValue({ items: [initialPool], total: 1, page: 1, page_size: 20 });
    const updatePool = vi.spyOn(resourcesApi, 'updateNodePool')
      .mockRejectedValueOnce(new Error('暂时无法保存'))
      .mockResolvedValue(savedPool);
    const wrapper = mount(NodePools, {
      attachTo: document.body,
      global: { stubs: { transition: false, 'transition-group': false } },
    });

    try {
      await flushPromises();
      await wrapper.get('[aria-label="设置台数"]').trigger('click');
      await flushPromises();
      let dialog = quantityDialog();
      await dialog.get('[aria-label="us-east-1目标台数"]').setValue('2');
      await dialog.get('.ant-modal-footer button.ant-btn-primary').trigger('click');
      await vi.waitFor(() => expect(dialog.text()).toContain('暂时无法保存'));
      expect((dialog.get('[aria-label="us-east-1目标台数"]').element as HTMLInputElement).value).toBe('2');
      expect(updatePool).toHaveBeenCalledExactlyOnceWith('pool-1', {
        allocations: [{ region: 'us-east-1', quota: 2 }],
      });
      expect(pools).toHaveBeenCalledTimes(2);
      await dialog.get('.ant-modal-footer button.ant-btn-primary').trigger('click');
      await vi.waitFor(() => expect(pools).toHaveBeenCalledTimes(3));
      expect(updatePool).toHaveBeenCalledTimes(2);
      await wrapper.get('[aria-label="设置台数"]').trigger('click');
      await flushPromises();
      dialog = quantityDialog();
      expect(dialog.text()).not.toContain('暂时无法保存');
      expect((dialog.get('[aria-label="us-east-1目标台数"]').element as HTMLInputElement).value).toBe('2');
    } finally {
      wrapper.unmount();
    }
  });

  it('presents the pool as regions, current automation and read-only Lightsail instances', async () => {
    const update = vi.spyOn(resourcesApi, 'updateSystem');
    const lightsail: ManagedNode = {
      id: 'lightsail', name: 'Lightsail fixture', provider: 'aws_lightsail',
      region: 'ap-southeast-1', raw_cloud_state: 'running', health_state: 'HEALTHY',
      provisioning_state: 'READY', security_state: 'OPEN', metering_coverage: 'SUPPORTED',
      traffic_state: 'NO_DATA', traffic_download_bytes: 0, traffic_total_bytes: 0, traffic_upload_bytes: 0,
      addresses: [{ value: '203.0.113.7', family: 4 }],
    };
    const swas: ManagedNode = {
      ...lightsail, id: 'swas', name: 'SWAS fixture', provider: 'aliyun_swas', addresses: [],
    };
    vi.mocked(resourcesApi.nodes)
      .mockResolvedValueOnce({ items: [swas], total: 2, page: 1, page_size: 1 })
      .mockResolvedValueOnce({ items: [lightsail], total: 2, page: 2, page_size: 1 });
    vi.spyOn(resourcesApi, 'nodePools').mockResolvedValue({
      items: [], total: 0, page: 1, page_size: 20,
    });
    const wrapper = mount(NodePools);
    try {
      await flushPromises();
      expect(wrapper.get('h1').text()).toBe('服务器表');
      expect(wrapper.find('[aria-label="刷新服务器表"]').exists()).toBe(true);
      expect(wrapper.text()).toContain('地区配置');
      expect(wrapper.text()).toContain('单台月费上限（美元）');
      expect(wrapper.text()).toContain('自动调度');
      expect(wrapper.text()).toContain('受管 Lightsail 服务器');
      expect(wrapper.text()).toContain('203.0.113.7');
      expect(wrapper.text()).toContain('running');
      expect(wrapper.text()).toContain('未核验');
      expect(wrapper.text()).toContain('只读');
      expect(wrapper.text()).not.toContain('SWAS fixture');
      expect(resourcesApi.nodes).toHaveBeenCalledWith(2, 100);
      expect(update).not.toHaveBeenCalled();
    } finally {
      wrapper.unmount();
    }
  });

  it('云账号已停用时提示替换模板并允许关闭数量对齐', async () => {
    const defaults = await resourcesApi.system();
    const enabled: SystemInfo = {
      ...defaults,
      node_pool_sync: {
        ...defaults.node_pool_sync, enabled: true,
        creation_templates: [{
          cloud_account_id: 'account-1', plan_id: 'nano', image_id: 'ubuntu',
        }],
      },
    };
    vi.mocked(resourcesApi.system).mockResolvedValue(enabled);
    vi.spyOn(resourcesApi, 'nodePools').mockResolvedValue({
      items: [{
        id: 'pool-1', name: 'IP', region: 'ap-southeast-1', quota: 1,
        allow_create: true, used: 0, available: 1,
      }],
      total: 1, page: 1, page_size: 20,
    });
    vi.mocked(resourcesApi.cloudAccounts).mockResolvedValue({
      items: [{
        id: 'account-1', name: '旧账号', provider: 'aws_lightsail', enabled: false,
        credential_version: 1, external_account_id: 'disabled',
      }],
      total: 1, page: 1, page_size: 20,
    });
    const update = vi.spyOn(resourcesApi, 'updateSystem').mockResolvedValue({
      ...enabled, node_pool_sync: { ...enabled.node_pool_sync, enabled: false },
    });
    const wrapper = mount(NodePools, { global: { stubs: { RouterLink: RouterLinkStub } } });
    try {
      await flushPromises();
      expect(wrapper.text()).toContain('旧账号（已停用）');
      expect(wrapper.text()).toContain('通用模板的云账号不可用');
      await wrapper.get('[aria-label="服务器数量对齐"]').trigger('click');
      await wrapper.get('form').trigger('submit');
      await flushPromises();
      expect(update).toHaveBeenCalledExactlyOnceWith({ node_pool_sync_enabled: false });
      await wrapper.get('[aria-label="服务器数量对齐"]').trigger('click');
      expect(wrapper.get('button[type="submit"]').attributes('disabled')).toBeDefined();
    } finally {
      wrapper.unmount();
    }
  });

  it('各地区展示同一账号和套餐，新增目标地区无需单独配置模板', async () => {
    const defaults = await resourcesApi.system();
    vi.mocked(resourcesApi.system).mockResolvedValue({
      ...defaults,
      node_pool_sync: {
        ...defaults.node_pool_sync,
        creation_templates: [{ cloud_account_id: 'account-1', plan_id: 'nano', image_id: 'ubuntu' }],
      },
    });
    vi.mocked(resourcesApi.cloudAccounts).mockResolvedValue({
      items: [{
        id: 'account-1', name: '通用账号', provider: 'aws_lightsail', enabled: true,
        credential_version: 1, external_account_id: 'verified',
      }],
      total: 1, page: 1, page_size: 20,
    });
    vi.spyOn(resourcesApi, 'nodePools').mockResolvedValue({
      items: [{
        id: 'pool-1', name: 'IP', region: 'ap-southeast-1', quota: 3,
        allow_create: true, used: 2, available: 1,
        allocations: [
          { region: 'ap-southeast-1', quota: 2, used: 2 },
          { region: 'ap-east-1', quota: 1, used: 0 },
          { region: 'us-east-1', quota: 0, used: 0 },
        ],
      }],
      total: 1, page: 1, page_size: 20,
    });
    const wrapper = mount(NodePools, { global: { stubs: { RouterLink: RouterLinkStub } } });
    try {
      await flushPromises();
      for (const region of ['ap-southeast-1', 'ap-east-1']) {
        const row = wrapper.get(`tr[data-row-key="${region}"]`);
        expect(row.text()).toContain('通用账号');
        expect(row.text()).toContain('nano');
      }
      expect(wrapper.find('tr[data-row-key="us-east-1"]').exists()).toBe(false);
      await wrapper.get('[aria-label="服务器数量对齐"]').trigger('click');
      expect(wrapper.get('button[type="submit"]').attributes('disabled')).toBeUndefined();
      expect(wrapper.text()).toContain('可能产生费用');
    } finally {
      wrapper.unmount();
    }
  });

  it('旧模板冲突时不擅自套用任何一套，并指引配置通用模板', async () => {
    const defaults = await resourcesApi.system();
    vi.mocked(resourcesApi.system).mockResolvedValue({
      ...defaults,
      node_pool_sync: {
        ...defaults.node_pool_sync,
        legacy_creation_templates: ['nano', 'micro'].map((plan_id) => ({
          cloud_account_id: 'account-1', plan_id, image_id: 'ubuntu',
        })),
      },
    });
    vi.spyOn(resourcesApi, 'nodePools').mockResolvedValue({
      items: [{
        id: 'pool-1', name: 'IP', region: 'ap-east-1', quota: 1,
        allow_create: true, used: 0, available: 1,
      }],
      total: 1, page: 1, page_size: 20,
    });
    const wrapper = mount(NodePools, { global: { stubs: { RouterLink: RouterLinkStub } } });
    try {
      await flushPromises();
      await wrapper.get('[aria-label="服务器数量对齐"]').trigger('click');
      expect(wrapper.text()).toContain('旧地区模板配置不一致');
      expect(wrapper.text()).not.toContain('nano');
      expect(wrapper.text()).not.toContain('micro');
      expect(wrapper.get('button[type="submit"]').attributes('disabled')).toBeDefined();
      expect(wrapper.getComponent(RouterLinkStub).props('to')).toEqual({
        name: 'subscriptions', query: { config: 'templates' },
      });
    } finally {
      wrapper.unmount();
    }
  });

  it.each([0, 2])('无模板时仅在目标总数大于零时阻止启用数量对齐（目标 %i）', async (quota) => {
    vi.spyOn(resourcesApi, 'nodePools').mockResolvedValue({
      items: [{
        id: 'pool-1', name: 'IP', region: 'ap-southeast-1', quota,
        allow_create: true, used: 0, available: quota,
        allocations: [
          { region: 'ap-southeast-1', quota },
          { region: 'us-east-1', quota: 0 },
        ],
      }],
      total: 1, page: 1, page_size: 20,
    });
    const wrapper = mount(NodePools, { global: { stubs: { RouterLink: RouterLinkStub } } });

    try {
      await flushPromises();
      await wrapper.get('[aria-label="服务器数量对齐"]').trigger('click');
      const disabled = wrapper.get('button[type="submit"]').attributes('disabled');
      if (!quota) {
        expect(disabled).toBeUndefined();
        expect(wrapper.findComponent(RouterLinkStub).exists()).toBe(false);
        return;
      }
      expect(disabled).toBeDefined();
      expect(wrapper.text()).toContain('请先在订阅管理中设置通用模板');
      expect(wrapper.getComponent(RouterLinkStub).props('to')).toEqual({
        name: 'subscriptions', query: { config: 'templates' },
      });
    } finally {
      wrapper.unmount();
    }
  });

  it('removes only the selected unused region without setting its target to zero', async () => {
    const pool: NodePool = {
      id: 'pool-1', name: 'IP', region: 'ap-southeast-1', quota: 3,
      allow_create: false, used: 1, available: 2,
      allocations: [
        { region: 'ap-southeast-1', quota: 2, used: 1, available: 1 },
        { region: 'us-east-1', quota: 1, used: 0, available: 1 },
      ],
    };
    vi.spyOn(resourcesApi, 'nodePools').mockResolvedValue({
      items: [pool], total: 1, page: 1, page_size: 20, allocation_write_guard: true,
    });
    const update = vi.spyOn(resourcesApi, 'updateNodePool').mockResolvedValue({
      ...pool, allocations: [pool.allocations![0]!],
    });
    const wrapper = mount(NodePools, { attachTo: document.body });
    try {
      await flushPromises();
      await wrapper.get('[aria-label="设置台数"]').trigger('click');
      await flushPromises();
      const dialog = quantityDialog();
      expect(dialog.get('button[aria-label="移除地区 新加坡（ap-southeast-1）"]').attributes('disabled')).toBeDefined();
      await dialog.get('button[aria-label="移除地区 北弗吉尼亚（us-east-1）"]').trigger('click');
      expect(update).not.toHaveBeenCalled();
      await dialog.get('.ant-modal-footer button.ant-btn-primary').trigger('click');
      await vi.waitFor(() => expect(update).toHaveBeenCalledWith('pool-1', {
        expected_allocations: [
          { region: 'ap-southeast-1', quota: 2, used: 1 },
          { region: 'us-east-1', quota: 1, used: 0 },
        ],
        allocations: [{ region: 'ap-southeast-1', quota: 2 }],
      }));
      await flushPromises();
      expect(wrapper.text()).not.toContain('北弗吉尼亚');
    } finally {
      wrapper.unmount();
    }
  });

  it('saves a single region target while preserving the latest other allocations', async () => {
    const pool: NodePool = {
      id: 'pool-1', name: 'IP', region: 'ap-southeast-1', quota: 3,
      allow_create: true, used: 0, available: 3,
      allocations: [
        { region: 'ap-southeast-1', quota: 2, used: 0, available: 2 },
        { region: 'us-east-1', quota: 1, used: 0, available: 1 },
      ],
    };
    const page = { items: [pool], total: 1, page: 1, page_size: 20, allocation_write_guard: true };
    const latest: NodePool = {
      ...pool, quota: 7, available: 7,
      allocations: [
        { region: 'ap-southeast-1', quota: 2, used: 0, available: 2 },
        { region: 'us-east-1', quota: 5, used: 0, available: 5 },
      ],
    };
    const nodePools = vi.spyOn(resourcesApi, 'nodePools')
      .mockResolvedValueOnce(page)
      .mockResolvedValue({ ...page, items: [latest] });
    const update = vi.spyOn(resourcesApi, 'updateNodePool').mockResolvedValue(pool);
    const wrapper = mount(NodePools, { attachTo: document.body });
    try {
      await flushPromises();
      await wrapper.get('[aria-label="设置台数"]').trigger('click');
      await flushPromises();
      const dialog = quantityDialog();
      await dialog.get('input[aria-label="ap-southeast-1目标台数"]').setValue('0');
      expect(update).not.toHaveBeenCalled();
      await dialog.get('.ant-modal-footer button.ant-btn-primary').trigger('click');
      await vi.waitFor(() => expect(update).toHaveBeenCalledExactlyOnceWith('pool-1', {
        expected_allocations: [
          { region: 'ap-southeast-1', quota: 2, used: 0 },
          { region: 'us-east-1', quota: 5, used: 0 },
        ],
        allocations: [
          { region: 'ap-southeast-1', quota: 0 },
          { region: 'us-east-1', quota: 5 },
        ],
      }));
      expect(nodePools).toHaveBeenCalledTimes(2);
    } finally {
      wrapper.unmount();
    }
  });

  it.each([
    { quota: 3, used: 0 },
    { quota: 2, used: 1 },
  ])('does not overwrite a selected region changed to quota $quota and used $used', async ({ quota, used }) => {
    const pool: NodePool = {
      id: 'pool-1', name: 'IP', region: 'ap-southeast-1', quota: 2,
      allow_create: true, used: 0, available: 2,
      allocations: [{ region: 'ap-southeast-1', quota: 2, used: 0, available: 2 }],
    };
    const latest: NodePool = {
      ...pool, quota, used, available: quota - used,
      allocations: [{ region: 'ap-southeast-1', quota, used, available: quota - used }],
    };
    const page = { items: [pool], total: 1, page: 1, page_size: 20 };
    const nodePools = vi.spyOn(resourcesApi, 'nodePools')
      .mockResolvedValueOnce(page)
      .mockResolvedValue({ ...page, items: [latest] });
    const update = vi.spyOn(resourcesApi, 'updateNodePool').mockResolvedValue(pool);
    const wrapper = mount(NodePools, { attachTo: document.body });
    try {
      await flushPromises();
      await wrapper.get('[aria-label="设置台数"]').trigger('click');
      await flushPromises();
      const dialog = quantityDialog();
      await dialog.get('input[aria-label="ap-southeast-1目标台数"]').setValue('4');
      nodePools.mockClear();
      await dialog.get('.ant-modal-footer button.ant-btn-primary').trigger('click');
      await vi.waitFor(() => expect(dialog.text()).toContain('配置或占用台数已变化'));
      expect(nodePools).toHaveBeenCalledTimes(1);
      expect(update).not.toHaveBeenCalled();
    } finally {
      wrapper.unmount();
    }
  });

  it('does not send a save when the current pool was replaced', async () => {
    const pool: NodePool = {
      id: 'pool-1', name: 'IP', region: 'ap-southeast-1', quota: 2,
      allow_create: true, used: 0, available: 2,
      allocations: [{ region: 'ap-southeast-1', quota: 2, used: 0 }],
    };
    const page = { items: [pool], total: 1, page: 1, page_size: 20 };
    vi.spyOn(resourcesApi, 'nodePools')
      .mockResolvedValueOnce(page)
      .mockResolvedValue({ ...page, items: [{ ...pool, id: 'pool-2' }] });
    const update = vi.spyOn(resourcesApi, 'updateNodePool');
    const create = vi.spyOn(resourcesApi, 'createNodePool');
    const wrapper = mount(NodePools, { attachTo: document.body });
    try {
      await flushPromises();
      await wrapper.get('[aria-label="设置台数"]').trigger('click');
      await flushPromises();
      const dialog = quantityDialog();
      const target = dialog.get<HTMLInputElement>('input[aria-label="ap-southeast-1目标台数"]');
      await target.setValue('4');
      await dialog.get('.ant-modal-footer button.ant-btn-primary').trigger('click');
      await vi.waitFor(() => expect(dialog.text()).toContain('配置或占用台数已变化'));
      expect(target.element.value).toBe('4');
      expect(update).not.toHaveBeenCalled();
      expect(create).not.toHaveBeenCalled();
    } finally {
      wrapper.unmount();
    }
  });

  it('keeps the draft when the server detects a change after the latest read', async () => {
    const pool: NodePool = {
      id: 'pool-1', name: 'IP', region: 'ap-southeast-1', quota: 2,
      allow_create: true, used: 0, available: 2,
      allocations: [{ region: 'ap-southeast-1', quota: 2, used: 0 }],
    };
    vi.spyOn(resourcesApi, 'nodePools').mockResolvedValue({
      items: [pool], total: 1, page: 1, page_size: 20, allocation_write_guard: true,
    });
    const update = vi.spyOn(resourcesApi, 'updateNodePool').mockRejectedValue(
      new ApiError(409, { code: 'NODE_POOL_CHANGED', message: '地区配置或占用台数已变化。' }),
    );
    const wrapper = mount(NodePools, { attachTo: document.body });
    try {
      await flushPromises();
      await wrapper.get('[aria-label="设置台数"]').trigger('click');
      await flushPromises();
      const dialog = quantityDialog();
      const target = dialog.get<HTMLInputElement>('input[aria-label="ap-southeast-1目标台数"]');
      await target.setValue('4');
      await dialog.get('.ant-modal-footer button.ant-btn-primary').trigger('click');
      await vi.waitFor(() => expect(dialog.text()).toContain('地区配置或占用台数已变化'));
      expect(target.element.value).toBe('4');
      expect(update).toHaveBeenCalledExactlyOnceWith('pool-1', {
        allocations: [{ region: 'ap-southeast-1', quota: 4 }],
        expected_allocations: [{ region: 'ap-southeast-1', quota: 2, used: 0 }],
      });
    } finally {
      wrapper.unmount();
    }
  });
});
