import { DOMWrapper, flushPromises, mount } from '@vue/test-utils';

import {
  resourcesApi,
  SUPPORTED_REGIONS,
  type ManagedNode,
  type NodePool,
  type Page,
} from '@/api/resources';

import NodePools from './index.vue';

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

  it('loads and preserves existing per-region allocations when saving', async () => {
    expect(SUPPORTED_REGIONS).toContain('eu-west-1');

    const page: Page<NodePool> = {
      items: [{
        id: 'pool-1', name: 'IP', region: 'ap-southeast-1', quota: 3,
        allow_create: false,
        used: 1, available: 2,
        regions: ['ap-southeast-1', 'af-south-1'],
        allocations: [
          { region: 'ap-southeast-1', quota: 2, used: 1, available: 1 },
          { region: 'af-south-1', quota: 2, used: 1, available: 1 },
        ],
      }],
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
      await wrapper.findAll('button').find((item) => item.text() === '地区分配')!.trigger('click');
      await flushPromises();
      const dialog = new DOMWrapper(document.querySelector('[role="dialog"]')!);
      expect(dialog.text()).toContain('地区分配');
      expect(dialog.text()).toContain('非洲（南非）（af-south-1）（历史地区）');
      expect(SUPPORTED_REGIONS.every((region) => dialog.text().includes(region))).toBe(true);
      expect(dialog.text()).not.toContain('名称');
      expect((dialog.get('[aria-label="允许创建服务器"]').element as HTMLButtonElement).getAttribute('aria-checked')).toBe('false');
      await dialog.get('.ant-modal-footer button.ant-btn-primary').trigger('click');
      await vi.waitFor(() => expect(updatePool).toHaveBeenCalledTimes(1));
      expect(updatePool).toHaveBeenCalledWith('pool-1', {
        allocations: [
          ...SUPPORTED_REGIONS.map((region) => ({
            region,
            quota: region === 'ap-southeast-1' ? 2 : 0,
          })),
          { region: 'af-south-1', quota: 2 },
        ],
        allow_create: false,
      });
      expect(createPool).not.toHaveBeenCalled();
    } finally {
      wrapper.unmount();
    }
  });

  it('creates the single pool only when no configuration exists', async () => {
    const emptyPage: Page<NodePool> = { items: [], total: 0, page: 1, page_size: 20 };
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
      await wrapper.findAll('button').find((item) => item.text() === '地区分配')!.trigger('click');
      await flushPromises();
      const dialog = new DOMWrapper(document.querySelector('[role="dialog"]')!);
      expect(SUPPORTED_REGIONS.every((region) => dialog.text().includes(region))).toBe(true);
      const inputs = dialog.findAll('input[aria-label$="额度"]');
      expect(inputs.map((input) => (input.element as HTMLInputElement).value)).toEqual(
        Array.from({ length: SUPPORTED_REGIONS.length }, () => '0'),
      );
      await dialog.get('[aria-label="ap-southeast-1额度"]').setValue('3');
      await dialog.get('[aria-label="允许创建服务器"]').trigger('click');
      await dialog.get('.ant-modal-footer button.ant-btn-primary').trigger('click');
      await vi.waitFor(() => expect(createPool).toHaveBeenCalledTimes(1));
      expect(createPool).toHaveBeenCalledWith({
        allocations: [
          ...SUPPORTED_REGIONS.map((region) => ({
            region,
            quota: region === 'ap-southeast-1' ? 3 : 0,
          })),
        ],
        allow_create: false,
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
      .mockResolvedValueOnce({ items: [initialPool], total: 1, page: 1, page_size: 20 })
      .mockResolvedValue({ items: [savedPool], total: 1, page: 1, page_size: 20 });
    const updatePool = vi.spyOn(resourcesApi, 'updateNodePool')
      .mockRejectedValueOnce(new Error('暂时无法保存'))
      .mockResolvedValue(savedPool);
    const wrapper = mount(NodePools, {
      attachTo: document.body,
      global: { stubs: { transition: false, 'transition-group': false } },
    });

    try {
      await flushPromises();
      await wrapper.findAll('button').find((item) => item.text() === '地区分配')!.trigger('click');
      await flushPromises();
      let dialog = new DOMWrapper(document.querySelector('[role="dialog"]')!);
      await dialog.get('[aria-label="us-east-1额度"]').setValue('2');
      await dialog.get('.ant-modal-footer button.ant-btn-primary').trigger('click');
      await vi.waitFor(() => expect(dialog.text()).toContain('暂时无法保存'));
      expect((dialog.get('[aria-label="us-east-1额度"]').element as HTMLInputElement).value).toBe('2');
      expect(pools).toHaveBeenCalledTimes(1);
      await dialog.get('.ant-modal-footer button.ant-btn-primary').trigger('click');
      await vi.waitFor(() => expect(pools).toHaveBeenCalledTimes(2));
      expect(updatePool).toHaveBeenCalledTimes(2);
      await wrapper.findAll('button').find((item) => item.text() === '地区分配')!.trigger('click');
      await flushPromises();
      dialog = new DOMWrapper(document.querySelector('[role="dialog"]')!);
      expect(dialog.text()).not.toContain('暂时无法保存');
      expect((dialog.get('[aria-label="us-east-1额度"]').element as HTMLInputElement).value).toBe('2');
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
      expect(wrapper.get('h1').text()).toBe('地址池');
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
      items: [pool], total: 1, page: 1, page_size: 20,
    });
    const update = vi.spyOn(resourcesApi, 'updateNodePool').mockResolvedValue({
      ...pool, allocations: [pool.allocations![0]!],
    });
    const wrapper = mount(NodePools, { attachTo: document.body });
    try {
      await flushPromises();
      expect(wrapper.get('button[aria-label="移除地区 新加坡（ap-southeast-1）"]').attributes('disabled')).toBeDefined();
      await wrapper.get('button[aria-label="移除地区 北弗吉尼亚（us-east-1）"]').trigger('click');
      await flushPromises();
      expect(update).not.toHaveBeenCalled();
      const dialog = new DOMWrapper(document.querySelector('[role="dialog"]')!);
      await dialog.get('.ant-modal-footer button.ant-btn-primary').trigger('click');
      await vi.waitFor(() => expect(update).toHaveBeenCalledWith('pool-1', {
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
    const page = { items: [pool], total: 1, page: 1, page_size: 20 };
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
      await wrapper.get('button[aria-label="编辑地区 新加坡（ap-southeast-1）"]').trigger('click');
      await flushPromises();
      const dialog = new DOMWrapper(document.querySelector('[role="dialog"]')!);
      await dialog.get('input[aria-label="地区目标台数"]').setValue('4');
      expect(update).not.toHaveBeenCalled();
      await dialog.get('.ant-modal-footer button.ant-btn-primary').trigger('click');
      await vi.waitFor(() => expect(update).toHaveBeenCalledExactlyOnceWith('pool-1', {
        allocations: [
          { region: 'ap-southeast-1', quota: 4 },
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
      await wrapper.get('button[aria-label="编辑地区 新加坡（ap-southeast-1）"]').trigger('click');
      await flushPromises();
      const dialog = new DOMWrapper(document.querySelector('[role="dialog"]')!);
      await dialog.get('input[aria-label="地区目标台数"]').setValue('4');
      await dialog.get('.ant-modal-footer button.ant-btn-primary').trigger('click');
      await flushPromises();
      expect(nodePools).toHaveBeenCalledTimes(2);
      expect(update).not.toHaveBeenCalled();
    } finally {
      wrapper.unmount();
    }
  });
});
