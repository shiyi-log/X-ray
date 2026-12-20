import { Select } from 'ant-design-vue';
import { h, KeepAlive, nextTick, ref } from 'vue';
import { createMemoryHistory, createRouter } from 'vue-router';
import { DOMWrapper, flushPromises, mount } from '@vue/test-utils';

import {
  resourcesApi,
  regionLabel,
  type ActionPreview,
  type Capability,
  type CloudAccount,
  type ManagedNode,
} from '@/api/resources';
import { ApiError } from '@/api/request';

import Nodes from './index.vue';

const node = {
  id: 'node-1',
  name: '新加坡服务器',
  external_id: 'instance-1',
  provider: 'aws_lightsail',
  region: 'ap-southeast-1',
  addresses: [
    { value: '203.0.113.10', family: 4, kind: 'dynamic', resource_id: 'instance-1' },
    { value: '2001:db8::10', family: 6, kind: 'dynamic', resource_id: 'instance-1' },
  ],
  raw_cloud_state: 'RUNNING',
  desired_state: 'PRESENT',
  provisioning_state: 'READY',
  health_state: 'READY',
  security_state: 'OPEN',
  metering_coverage: 'SUPPORTED',
  traffic_state: 'COLLECTED',
  traffic_upload_bytes: 1024 ** 3,
  traffic_download_bytes: 2 * 1024 ** 3,
  traffic_total_bytes: 3 * 1024 ** 3,
  traffic_sampled_at: '2026-10-30T10:00:00Z',
} as ManagedNode;

const checkedNode = {
  ...node,
  google_checks: [
    {
      address: '2001:db8::10', family: 6, checked_at: '2026-12-14T01:02:03.123456Z',
      status: 'UNAVAILABLE', latency_ms: null, failures: 0, withdrawn: false,
    },
    {
      address: '203.0.113.10', family: 4, checked_at: '2026-12-14T09:01:03+08:00',
      status: 'PASSED', latency_ms: 215, failures: 0, withdrawn: false,
    },
  ],
} as const satisfies ManagedNode;

const account = {
  id: 'account-1',
  name: '测试账号',
  enabled: true,
  provider: 'aws_lightsail',
} as CloudAccount;

function mockNodes(items: ManagedNode[] = [node]) {
  return vi.spyOn(resourcesApi, 'nodes').mockImplementation(async (page = 1, pageSize = 25, includeMissing = true) => {
    const present = items.filter((item) => item.observation_error !== 'RESOURCE_NOT_FOUND');
    const rows = includeMissing ? items : present;
    return {
      items: rows.slice((page - 1) * pageSize, page * pageSize),
      missing_count: items.length - present.length,
      total: rows.length,
      page,
      page_size: pageSize,
    };
  });
}

function regionalCapabilities(region: string, status: Capability['status'] = 'SUPPORTED') {
  const supported = {
    name: 'validate_credentials', status: 'SUPPORTED' as const, regions: [region],
    plans: [], reason: '测试', checked_at: '2026-10-30', live_verified: false,
    document_verified: true, stub_verified: true, evidence_url: '',
  };
  return { items: [supported, { ...supported, name: 'create_instance', status }] };
}

function mountNodes() {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', component: { template: '<div />' } },
      { path: '/operations/:id', component: { template: '<div />' } },
    ],
  });
  const wrapper = mount(Nodes, {
    attachTo: document.body,
    global: { plugins: [router], stubs: { transition: false, 'transition-group': false } },
  });
  return { wrapper, router };
}

type NodesWrapper = ReturnType<typeof mountNodes>['wrapper'];

function detailText() {
  return [...document.body.querySelectorAll<HTMLElement>('[role="dialog"]')]
    .find((item) => item.style.display !== 'none' && item.textContent?.includes('服务器详情'))?.textContent;
}

function selectField(wrapper: NodesWrapper, label: string) {
  const field = wrapper.findAllComponents(Select).find((entry) => entry.attributes('aria-label') === label);
  expect(field).toBeDefined();
  return field!;
}

async function choose(wrapper: NodesWrapper, label: string, value: string) {
  const field = selectField(wrapper, label);
  field.vm.$emit('update:value', value);
  field.vm.$emit('change', value);
  await flushPromises();
}

async function openRegionalForm(wrapper: NodesWrapper, regions: string[]) {
  vi.spyOn(resourcesApi, 'cloudAccounts').mockResolvedValue({
    items: [account, { ...account, id: 'account-2' }], total: 2, page: 1, page_size: 25,
  });
  vi.spyOn(resourcesApi, 'nodePools').mockResolvedValue({
    items: [{
      id: 'pool-1', name: 'IP', region: regions[0]!, quota: regions.length,
      allow_create: true, used: 0, available: regions.length,
      allocations: regions.map((region) => ({ region, quota: 1, used: 0, available: 1 })),
    }],
    total: 1, page: 1, page_size: 25,
  });
  await flushPromises();
  await wrapper.findAll('button').find((button) => button.text().includes('创建服务器'))!.trigger('click');
  await flushPromises();
  await choose(wrapper, '云账号', account.id);
}

describe('server management', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.useRealTimers();
  });

  it('按地址匹配 Google 检查，区分成功、无法验证和过期地址', async () => {
    const current = {
      ...checkedNode,
      google_checks: [
        { ...checkedNode.google_checks[1], address: '203.0.113.80', latency_ms: 960 },
        { ...checkedNode.google_checks[0], family: 4, status: 'FAILED', failures: 5 },
        ...checkedNode.google_checks,
      ],
    } as const;
    mockNodes([current]);
    vi.spyOn(resourcesApi, 'nodeDetail').mockResolvedValue(current);
    const { wrapper } = mountNodes();
    try {
      await flushPromises();
      const ipv4 = wrapper.get('[aria-label="IPv4 203.0.113.10"]');
      const ipv6 = wrapper.get('[aria-label="IPv6 2001:db8::10"]');
      expect(ipv4.text()).toContain('Google 通过');
      expect(ipv4.text()).toContain('215 ms');
      expect(ipv4.text()).toContain('2026-12-14 09:01');
      expect(ipv6.text()).toContain('Google 未验证');
      expect(ipv6.text()).toContain('2026-12-14 09:02');
      expect(ipv6.text()).not.toContain('ms');
      expect(wrapper.text()).not.toMatch(/960 ms|203\.0\.113\.80|连续失败|已从订阅撤下/);
      await wrapper.findAll('button').find((button) => button.text().includes('详情'))!.trigger('click');
      await flushPromises();
      expect(detailText()).toContain('215 ms');
      expect(detailText()).toContain('Google 未验证');
      expect(detailText()).toContain('服务器状态同步');
      expect(detailText()).toContain('每次故障只自动尝试一次停机再启动');
      expect(detailText()).not.toContain('备用节点');
      expect(detailText()).toContain('不触发重启');
    } finally { wrapper.unmount(); }
  });

  it('列表和详情按地址匹配宝塔 TCP 拨测，区分部分可达、不可达与未验证', async () => {
    const ipv4Check = {
      address: '203.0.113.10', family: 4, port: 8388, checked_at: '2026-12-16T16:06:00Z',
      status: 'PARTIAL', sites: [
        { node_id: 7, status: 'PASSED', latency_ms: 0 },
        { node_id: 8, status: 'FAILED', latency_ms: null },
        { node_id: -5, status: 'UNAVAILABLE', latency_ms: null },
      ],
    } as const;
    const current = {
      ...checkedNode,
      bt_checks: [
        { ...ipv4Check, family: 6, port: 9999 },
        { ...ipv4Check, address: '203.0.113.11', port: 9998 },
        { ...ipv4Check, address: '2001:db8::10', family: 6, status: 'UNAVAILABLE', sites: [] },
        ipv4Check,
      ],
    } as const satisfies ManagedNode;
    mockNodes([current]);
    vi.spyOn(resourcesApi, 'nodeDetail').mockResolvedValue(current);
    const { wrapper } = mountNodes();
    try {
      await flushPromises();
      const ipv4 = wrapper.get('[aria-label="IPv4 203.0.113.10"]');
      const ipv6 = wrapper.get('[aria-label="IPv6 2001:db8::10"]');
      expect(ipv4.text()).toContain('Google 通过');
      expect(ipv4.text()).toContain('宝塔 部分可达');
      expect(ipv4.text()).toContain('TCP 8388');
      expect(ipv4.text()).toContain('1/3 个测点可达');
      expect(ipv4.text()).toContain('2026-12-17 00:06');
      await ipv4.get('summary').trigger('click');
      expect(ipv4.text()).toMatch(/测点 7\s*可达\s*0 ms/);
      expect(ipv4.text()).toMatch(/测点 8\s*不可达/);
      expect(ipv4.text()).toMatch(/测点 -5\s*未验证/);
      expect(ipv6.text()).toContain('宝塔 未验证');
      expect(ipv6.text()).not.toMatch(/不可达|0\/0|部分可达/);
      expect(wrapper.text()).not.toMatch(/TCP 999[89]|连续失败|已从订阅撤下/);
      await wrapper.findAll('button').find((button) => button.text().includes('详情'))!.trigger('click');
      await flushPromises();
      expect(detailText()).toContain('宝塔 部分可达');
      expect(detailText()).toContain('每轮使用一个测点');
      expect(detailText()).toContain('启用自动换址后');
      expect(detailText()).toContain('IPv4 明确不可达');
      expect(detailText()).toContain('立即停机再开机');
      expect(detailText()).toContain('每 9 分钟');
      expect(detailText()).toContain('后续定时拨测确认新 IPv4 仍不可达');
      expect(detailText()).toContain('再次换址');
      expect(detailText()).not.toContain('同一次故障只尝试一次');
      expect(detailText()).toContain('Google 检查中，IPv4 连续 3 轮失败');
      expect(detailText()).toContain('每次故障只自动尝试一次停机再启动');
      expect(detailText()).toContain('IPv6 不可达或结果未验证时，不触发换址');
    } finally { wrapper.unmount(); }
  });

  it.each([
    ['PENDING', '拨测中', 0, ''],
    ['PASSED', '可达', 11, '山西移动'],
    ['FAILED', '不可达', 12, '山西联通'],
  ] as const)('展示宝塔拨测 %s 和本轮测点，不推断 Google 故障或撤下状态', async (status, label, id, carrier) => {
    mockNodes([{
      ...checkedNode,
      bt_checks: [{
        address: '203.0.113.10', family: 4, port: 8388, checked_at: '2026-12-16T12:06:00Z',
        status, sites: status === 'PENDING' ? [] : [{ node_id: id, status, latency_ms: null }],
      }],
    }]);
    const { wrapper } = mountNodes();
    try {
      await flushPromises();
      const ipv4 = wrapper.get('[aria-label="IPv4 203.0.113.10"]');
      expect(ipv4.text()).toContain(`宝塔 ${label}`);
      const summary = ipv4.get('summary').text();
      if (carrier) expect(summary).toContain(`${carrier}（测点 ${id}）`);
      else expect(summary).not.toMatch(/山西移动|山西联通/);
      expect(ipv4.text()).toContain('Google 通过');
      expect(ipv4.text()).not.toMatch(/0\/0|连续失败|已从订阅撤下/);
      expect(wrapper.text()).not.toMatch(/待国内复验|整台服务器暂不发布/);
      expect(wrapper.get('[aria-label="IPv6 2001:db8::10"]').text()).not.toContain('宝塔');
    } finally { wrapper.unmount(); }
  });

  it('换址后新 IPv4 待国内复验，列表和详情均提示整机暂不发布，忽略旧地址拨测', async () => {
    const current = {
      ...checkedNode,
      bt_republish_pending: true,
      bt_checks: [{
        address: '203.0.113.11', family: 4, port: 8388, checked_at: '2026-12-16T12:06:00Z',
        status: 'PASSED', sites: [{ node_id: 11, status: 'PASSED', latency_ms: 28 }],
      }],
    } as const satisfies ManagedNode;
    mockNodes([current]);
    vi.spyOn(resourcesApi, 'nodeDetail').mockResolvedValue(current);
    const { wrapper } = mountNodes();
    try {
      await flushPromises();
      expect(wrapper.text()).toContain('新 IPv4 待国内复验');
      expect(wrapper.text()).toContain('整台服务器暂不发布到订阅');
      const ipv4 = wrapper.get('[aria-label="IPv4 203.0.113.10"]');
      expect(ipv4.text()).toContain('Google 通过');
      expect(ipv4.text()).toContain('宝塔 未拨测');
      expect(ipv4.text()).not.toMatch(/宝塔 可达|宝塔 不可达/);
      expect(wrapper.get('[aria-label="IPv6 2001:db8::10"]').text()).not.toContain('宝塔 未拨测');
      await wrapper.findAll('button').find((button) => button.text().includes('详情'))!.trigger('click');
      await flushPromises();
      expect(detailText()).toContain('整台服务器暂不发布到订阅');
      expect(detailText()).toContain('新 IPv4 通过宝塔国内复验');
    } finally { wrapper.unmount(); }
  });

  it('国内复验未通过仍暂缓整机发布，服务端解除后自动移除提示', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    const probe = {
      address: '203.0.113.10', family: 4, port: 8388, checked_at: '2026-12-16T12:06:00Z',
      status: 'FAILED', sites: [{ node_id: 12, status: 'FAILED', latency_ms: null }],
    } as const;
    const items: ManagedNode[] = [{ ...checkedNode, bt_republish_pending: true, bt_checks: [probe] }];
    mockNodes(items);
    const { wrapper } = mountNodes();
    try {
      await flushPromises();
      expect(wrapper.text()).toContain('整台服务器暂不发布到订阅');
      expect(wrapper.text()).toContain('宝塔 不可达');
      expect(wrapper.text()).toContain('Google 通过');
      items[0] = {
        ...checkedNode, bt_republish_pending: false,
        bt_checks: [{ ...probe, status: 'PASSED', sites: [{ node_id: 11, status: 'PASSED', latency_ms: 32 }] }],
      };
      await vi.advanceTimersByTimeAsync(30_000);
      expect(wrapper.text()).toContain('宝塔 可达');
      expect(wrapper.text()).not.toMatch(/待国内复验|整台服务器暂不发布/);
    } finally { wrapper.unmount(); }
  });

  it('只有服务端确认撤下才标记撤下，未验证仍保留撤下状态', async () => {
    mockNodes([{
      ...node,
      google_checks: [
        { ...checkedNode.google_checks[0], failures: 3, withdrawn: true },
        { ...checkedNode.google_checks[1], status: 'FAILED', failures: 2, latency_ms: null },
      ],
    }]);
    const { wrapper } = mountNodes();
    try {
      await flushPromises();
      const ipv4 = wrapper.get('[aria-label="IPv4 203.0.113.10"]');
      const ipv6 = wrapper.get('[aria-label="IPv6 2001:db8::10"]');
      expect(ipv4.text()).toContain('Google 失败');
      expect(ipv4.text()).toContain('连续失败 2 次');
      expect(ipv4.text()).not.toContain('已从订阅撤下');
      expect(ipv6.text()).toContain('Google 未验证');
      expect(ipv6.text()).toContain('已从订阅撤下');
    } finally { wrapper.unmount(); }
  });

  it('IPv4 异常导致整台撤下时，仍保留 IPv6 的检查结果并显示撤下原因', async () => {
    mockNodes([{
      ...node, health_state: 'UNHEALTHY',
      google_checks: [
        { ...checkedNode.google_checks[0], status: 'PASSED', latency_ms: 136, withdrawn: true },
        { ...checkedNode.google_checks[1], status: 'FAILED', failures: 3, latency_ms: null, withdrawn: true },
      ],
    }]);
    const { wrapper } = mountNodes();
    try {
      await flushPromises();
      const ipv4 = wrapper.get('[aria-label="IPv4 203.0.113.10"]');
      const ipv6 = wrapper.get('[aria-label="IPv6 2001:db8::10"]');
      expect(wrapper.text()).toContain('服务异常');
      expect(ipv4.text()).toContain('连续失败 3 次');
      expect(ipv4.text()).toContain('已从订阅撤下');
      expect(ipv6.text()).toContain('Google 通过');
      expect(ipv6.text()).toContain('136 ms');
      expect(ipv6.text()).toContain('IPv4 异常，整台服务器已撤下');
      expect(ipv6.text()).not.toContain('失败');
    } finally { wrapper.unmount(); }
  });

  it('每 30 秒自动更新列表和已打开的详情，保留旧接口且不发起云端操作', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    const items = [node];
    const load = mockNodes(items);
    const detail = vi.spyOn(resourcesApi, 'nodeDetail').mockResolvedValue(node);
    const refreshCloud = vi.spyOn(resourcesApi, 'refreshNodeStatus');
    const { wrapper } = mountNodes();
    try {
      await flushPromises();
      expect(wrapper.text()).toContain('Google 未检测');
      await wrapper.findAll('button').find((button) => button.text().includes('详情'))!.trigger('click');
      await flushPromises();
      items[0] = checkedNode;
      await vi.advanceTimersByTimeAsync(30_000);
      expect(load).toHaveBeenCalledTimes(2);
      expect(wrapper.text()).toContain('215 ms');
      expect(detailText()).toContain('215 ms');
      expect(detail).toHaveBeenCalledTimes(1);
      expect(refreshCloud).not.toHaveBeenCalled();
    } finally { wrapper.unmount(); }
    await vi.advanceTimersByTimeAsync(30_000);
    expect(load).toHaveBeenCalledTimes(2);
  });

  it('隐藏页不轮询，前台手动刷新覆盖晚到的探测快照', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    const visibility = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden');
    const items = [node];
    const load = mockNodes(items);
    const pending = Promise.withResolvers<Awaited<ReturnType<typeof resourcesApi.nodes>>>();
    const { wrapper } = mountNodes();
    try {
      await flushPromises();
      await vi.advanceTimersByTimeAsync(30_000);
      expect(load).toHaveBeenCalledTimes(1);
      load.mockReturnValueOnce(pending.promise);
      visibility.mockReturnValue('visible');
      document.dispatchEvent(new Event('visibilitychange'));
      await flushPromises();
      expect(load).toHaveBeenCalledTimes(2);
      items[0] = checkedNode;
      await wrapper.get('[aria-label="刷新列表"]').trigger('click');
      await flushPromises();
      pending.resolve({ items: [node], total: 1, page: 1, page_size: 25 });
      await flushPromises();
      expect(wrapper.text()).toContain('215 ms');
      expect(load.mock.calls[1]?.[3]?.aborted).toBe(true);
    } finally { visibility.mockRestore(); wrapper.unmount(); }
  });

  it('加载中切回服务器管理时等待旧请求结束后补一次刷新', async () => {
    const active = ref(true);
    let finish!: () => void;
    const wait = new Promise<void>((resolve) => { finish = resolve; });
    const load = mockNodes([]).mockImplementationOnce(async () => {
      await wait;
      return { items: [node], total: 1, page: 1, page_size: 25 };
    });
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [{ path: '/', component: { template: '<div />' } }],
    });
    const wrapper = mount({
      render: () => h(KeepAlive, null, () => active.value ? h(Nodes) : null),
    }, { global: { plugins: [router] } });
    try {
      active.value = false;
      await nextTick();
      active.value = true;
      await nextTick();
      expect(load).toHaveBeenCalledTimes(1);
      finish();
      await flushPromises();
      expect(load).toHaveBeenCalledTimes(2);
      expect(wrapper.text()).toContain('暂无服务器');
    } finally { finish(); wrapper.unmount(); }
  });

  it('返回缓存的服务器管理页时重新读取列表并移除已删除的行', async () => {
    const active = ref(true);
    const items = [node];
    const load = mockNodes(items);
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [{ path: '/', component: { template: '<div />' } }],
    });
    const wrapper = mount({
      render: () => h(KeepAlive, null, () => active.value ? h(Nodes) : null),
    }, { global: { plugins: [router] } });
    try {
      await flushPromises();
      expect(load).toHaveBeenCalledExactlyOnceWith(1, 25, false);
      expect(wrapper.text()).toContain(node.name);
      active.value = false;
      await nextTick();
      items.length = 0;
      active.value = true;
      await flushPromises();
      expect(load).toHaveBeenCalledTimes(2);
      expect(wrapper.text()).not.toContain(node.name);
      expect(wrapper.text()).toContain('暂无服务器');
    } finally { wrapper.unmount(); }
  });

  it('shows IP, running status, traffic totals and detail/action controls', async () => {
    mockNodes();
    vi.spyOn(resourcesApi, 'nodeDetail').mockResolvedValue(node);
    const { wrapper } = mountNodes();

    try {
      await flushPromises();
      const text = wrapper.text();
      expect(text).toContain('服务器管理');
      expect(text).toContain('203.0.113.10');
      expect(text).toContain('2001:db8::10');
      expect(text).toContain('运行中');
      expect(text).toContain('3.00 GiB');
      expect(text).toContain('上行 1.00 GiB · 下行 2.00 GiB');
      for (const action of ['启动', '停止', '重启', '详情', '删除']) {
        expect(wrapper.findAll('button').some((button) => button.text().includes(action))).toBe(true);
      }
      expect(text).not.toContain('暂停创建');
      expect(text).not.toContain('恢复创建');
      expect(text).not.toContain('节点池');

      await wrapper.findAll('button').find((button) => button.text().includes('详情'))!.trigger('click');
      await flushPromises();
      expect(resourcesApi.nodeDetail).toHaveBeenCalledWith('node-1');
      expect(document.body.textContent).toContain('服务器详情');
      expect(document.body.textContent).toContain('203.0.113.10');
      expect(document.body.textContent).toContain('2001:db8::10');
    } finally {
      wrapper.unmount();
    }
  });

  it('shows legacy and current IP addresses while hiding invalid or mismatched values', async () => {
    mockNodes([{
      ...node,
      addresses: [
        '198.51.100.4',
        '2001:db8::20',
        { value: '2001:db8::20', family: 6 },
        '999.0.0.1',
        '2001:db8:::30',
        'proxy.example.test',
        { value: '192.0.2.5', family: 6 },
        { value: '192.0.2.6', family: 4 },
        { value: '2001:db8::40', family: 4 },
        { address: '2001:db8::50', family: 6 },
        { ip_address: '2001:db8::60' },
        { ip: '2001:db8::70', family: 6 },
      ],
    } as ManagedNode]);
    const { wrapper } = mountNodes();

    try {
      await flushPromises();
      const text = wrapper.text();
      expect(text).toContain('198.51.100.4');
      expect(text).toContain('192.0.2.6');
      for (const address of ['2001:db8::20', '2001:db8::50', '2001:db8::60', '2001:db8::70']) {
        expect(text).toContain(address);
      }
      expect(text.match(/2001:db8::20/g)).toHaveLength(1);
      expect(text).not.toContain('999.0.0.1');
      expect(text).not.toContain('2001:db8:::30');
      expect(text).not.toContain('proxy.example.test');
      expect(text).not.toContain('192.0.2.5');
      expect(text).not.toContain('2001:db8::40');
    } finally {
      wrapper.unmount();
    }
  });

  it('shows an IPv6-only server address in the list and details', async () => {
    const ipv6OnlyNode = {
      ...node,
      addresses: [{ value: '2001:db8::80', family: 6 }],
    } as ManagedNode;
    mockNodes([ipv6OnlyNode]);
    vi.spyOn(resourcesApi, 'nodeDetail').mockResolvedValue(ipv6OnlyNode);
    const { wrapper } = mountNodes();

    try {
      await flushPromises();
      expect(wrapper.text()).toContain('2001:db8::80');
      await wrapper.findAll('button').find((button) => button.text().includes('详情'))!.trigger('click');
      await flushPromises();
      const dialog = new DOMWrapper([...document.body.querySelectorAll<HTMLElement>('[role="dialog"]')]
        .find((item) => item.style.display !== 'none')!);
      expect(dialog.text()).toContain('2001:db8::80');
    } finally {
      wrapper.unmount();
    }
  });

  it('opens the same quantity editor without preallocating other regions', async () => {
    mockNodes();
    const emptyPools = { items: [], total: 0, page: 1, page_size: 20, allocation_write_guard: true };
    vi.spyOn(resourcesApi, 'nodePools').mockResolvedValue(emptyPools);
    const createPool = vi.spyOn(resourcesApi, 'createNodePool').mockResolvedValue({
      id: 'pool-1', name: 'IP', region: 'ap-southeast-1', quota: 2,
      allow_create: true,
      used: 0, available: 2,
      regions: ['ap-southeast-1'],
      allocations: [{ region: 'ap-southeast-1', quota: 2, used: 0, available: 2 }],
    });
    const { wrapper } = mountNodes();

    try {
      await flushPromises();
      await wrapper.findAll('button').find((button) => button.text() === '设置台数')!.trigger('click');
      await flushPromises();
      const dialog = new DOMWrapper([...document.body.querySelectorAll<HTMLElement>('[role="dialog"]')]
        .find((item) => item.style.display !== 'none')!);
      expect(dialog.text()).toContain('设置台数');
      expect(dialog.findAll('input[aria-label$="目标台数"]')).toHaveLength(0);
      await dialog.get('.ant-select-selector').trigger('mousedown');
      await dialog.get('[aria-label="添加地区"] input[role="combobox"]').setValue('ap-southeast-1');
      await flushPromises();
      const option = [...document.querySelectorAll<HTMLElement>('.ant-select-item-option')]
        .find((element) => element.textContent?.includes('ap-southeast-1'));
      expect(option).toBeDefined();
      option!.click();
      await flushPromises();
      await dialog.get('[aria-label="ap-southeast-1目标台数"]').setValue('2');
      await dialog.get('form').trigger('submit');
      await vi.waitFor(() => expect(createPool).toHaveBeenCalledTimes(1));
      expect(createPool).toHaveBeenCalledWith({
        create_only: true,
        allocations: [{ region: 'ap-southeast-1', quota: 2 }],
      });
    } finally {
      wrapper.unmount();
    }
  });

  it('submits cloud status updates and can show confirmed missing servers', async () => {
    const missingNode = {
      ...node,
      id: 'node-gone',
      name: '历史服务器',
      observation_error: 'RESOURCE_NOT_FOUND',
    } as ManagedNode;
    mockNodes([node, missingNode]);
    const refreshNodeStatus = vi.spyOn(resourcesApi, 'refreshNodeStatus').mockResolvedValue({
      operation_id: 'refresh-operation', status: 'PENDING', target_type: 'node', target_id: 'node-1',
    });
    const { wrapper } = mountNodes();

    try {
      await flushPromises();
      expect(wrapper.text()).not.toContain('历史服务器');
      await wrapper.find('[aria-label="显示已不存在服务器"]').trigger('click');
      await flushPromises();
      expect(wrapper.text()).toContain('历史服务器');
      await wrapper.findAll('button').find((button) => button.text().includes('更新状态'))!.trigger('click');
      await flushPromises();
      expect(refreshNodeStatus).toHaveBeenCalledTimes(2);
      expect(refreshNodeStatus).toHaveBeenCalledWith('node-1');
      expect(refreshNodeStatus).toHaveBeenCalledWith('node-gone');
      expect(wrapper.text()).toContain('已提交 2 台服务器的云端状态更新');
      expect(wrapper.text()).toContain('每 30 秒自动刷新');
    } finally {
      wrapper.unmount();
    }
  });

  it('先在服务端隐藏缺失实例，切换筛选后回到第一页', async () => {
    const missing = Array.from({ length: 25 }, (_, index) => ({
      ...node, id: `missing-${index}`, name: `已缺失服务器${index}`, observation_error: 'RESOURCE_NOT_FOUND',
    }));
    const pages = mockNodes([...missing, node]);
    const { wrapper } = mountNodes();
    try {
      await flushPromises();
      expect(pages).toHaveBeenCalledWith(1, 25, false);
      expect(wrapper.text()).toContain(node.name);
      expect(wrapper.text()).toContain('显示已不存在（25）');
      await wrapper.get('[aria-label="显示已不存在服务器"]').trigger('click');
      await flushPromises();
      expect(pages).toHaveBeenLastCalledWith(1, 25, true);
      expect(wrapper.text()).toContain('已缺失服务器0');
      await wrapper.get('.ant-pagination-next').trigger('click');
      await flushPromises();
      expect(pages).toHaveBeenLastCalledWith(2, 25, true);
      expect(wrapper.text()).toContain(node.name);
      await wrapper.get('[aria-label="刷新列表"]').trigger('click');
      await flushPromises();
      expect(pages).toHaveBeenLastCalledWith(2, 25, true);
      await wrapper.get('[aria-label="显示已不存在服务器"]').trigger('click');
      await flushPromises();
      expect(pages).toHaveBeenLastCalledWith(1, 25, false);
      expect(wrapper.text()).toContain(node.name);
    } finally {
      wrapper.unmount();
    }
  }, 15_000);

  it('checks every server across list pages', async () => {
    const allNodes = Array.from({ length: 101 }, (_, index) => ({
      ...node,
      id: `node-${index + 1}`,
      external_id: `instance-${index + 1}`,
    })) as ManagedNode[];
    vi.spyOn(resourcesApi, 'nodes').mockImplementation(async (page = 1, pageSize = 25) => ({
      items: allNodes.slice((page - 1) * pageSize, page * pageSize),
      total: allNodes.length,
      page,
      page_size: pageSize,
    }));
    const refreshNodeStatus = vi.spyOn(resourcesApi, 'refreshNodeStatus').mockResolvedValue({
      operation_id: 'refresh-operation', status: 'PENDING', target_type: 'node', target_id: 'node-1',
    });
    const { wrapper } = mountNodes();

    try {
      await flushPromises();
      await wrapper.findAll('button').find((button) => button.text().includes('更新状态'))!.trigger('click');
      await flushPromises();
      expect(resourcesApi.nodes).toHaveBeenCalledWith(1, 100);
      expect(resourcesApi.nodes).toHaveBeenCalledWith(2, 100);
      expect(refreshNodeStatus).toHaveBeenCalledTimes(101);
    } finally {
      wrapper.unmount();
    }
  }, 15_000);

  it.each([
    ['starting', '启动中'],
    ['stopping', '停止中'],
    ['rebooting', '重启中'],
    ['shutting-down', '关机中'],
    ['terminated', '已终止'],
    ['provider-specific-state', '未知'],
  ])('shows %s as a Chinese runtime status', async (rawState, expected) => {
    mockNodes([{ ...node, raw_cloud_state: rawState } as ManagedNode]);
    const { wrapper } = mountNodes();

    try {
      await flushPromises();
      expect(wrapper.text()).toContain(expected);
      if (expected === '未知') expect(wrapper.text()).not.toContain('PROVIDER-SPECIFIC-STATE');
    } finally {
      wrapper.unmount();
    }
  });

  it('disables cloud actions until an instance exists while keeping details available', async () => {
    mockNodes([{ ...node, id: 'reserved-node', external_id: '' } as ManagedNode]);
    const { wrapper } = mountNodes();

    try {
      await flushPromises();
      const button = (label: string) => wrapper.findAll('button').find((item) => item.text().includes(label))!;
      expect(button('启动').element.hasAttribute('disabled')).toBe(true);
      expect(button('停止').element.hasAttribute('disabled')).toBe(true);
      expect(button('重启').element.hasAttribute('disabled')).toBe(true);
      expect(button('删除').element.hasAttribute('disabled')).toBe(true);
      expect(button('详情').element.hasAttribute('disabled')).toBe(false);
    } finally {
      wrapper.unmount();
    }
  });

  it('disables cloud actions for deleted instances while keeping details available', async () => {
    mockNodes([{ ...node, id: 'deleted-node', desired_state: 'DELETED' } as ManagedNode]);
    const { wrapper } = mountNodes();

    try {
      await flushPromises();
      const button = (label: string) => wrapper.findAll('button').find((item) => item.text().includes(label))!;
      expect(button('启动').element.hasAttribute('disabled')).toBe(true);
      expect(button('停止').element.hasAttribute('disabled')).toBe(true);
      expect(button('重启').element.hasAttribute('disabled')).toBe(true);
      expect(button('删除').element.hasAttribute('disabled')).toBe(true);
      expect(button('详情').element.hasAttribute('disabled')).toBe(false);
    } finally {
      wrapper.unmount();
    }
  });

  it('creates a server from account and region without a pool field', async () => {
    mockNodes([]);
    const disabledAccount = { ...account, id: 'account-disabled', name: '停用账号', enabled: false };
    vi.spyOn(resourcesApi, 'cloudAccounts').mockResolvedValue({
      items: [account, disabledAccount], total: 2, page: 1, page_size: 20,
    });
    const capabilities = vi.spyOn(resourcesApi, 'capabilities').mockImplementation(async (_id, region) =>
      regionalCapabilities(region ?? 'ap-southeast-1', region === 'us-east-1' ? 'UNVERIFIED' : 'SUPPORTED'));
    vi.spyOn(resourcesApi, 'nodePools').mockResolvedValue({
      items: [{
        id: 'pool-1', name: 'IP', region: 'ap-southeast-1', quota: 5,
        allow_create: true,
        used: 2, available: 3,
        regions: ['ap-southeast-1', 'ap-northeast-1', 'us-east-1'],
        allocations: [
          { region: 'ap-southeast-1', quota: 2, used: 2, available: 0 },
          { region: 'ap-northeast-1', quota: 1, used: 0, available: 1 },
          { region: 'us-east-1', quota: 2, used: 0, available: 2 },
        ],
      }],
      total: 1, page: 1, page_size: 20,
    });
    const createNode = vi.spyOn(resourcesApi, 'createNode').mockResolvedValue({
      operation_id: 'create-operation', status: 'PENDING', target_type: 'node', target_id: 'node-1',
    });
    vi.stubGlobal('crypto', { randomUUID: () => '00000000-0000-4000-8000-000000000001' });
    const { wrapper, router } = mountNodes();

    try {
      await flushPromises();
      await wrapper.findAll('button').find((button) => button.text().includes('创建服务器'))!.trigger('click');
      await flushPromises();
      const dialogElement = [...document.body.querySelectorAll<HTMLElement>('[role="dialog"]')]
        .find((item) => item.style.display !== 'none')!;
      const dialog = new DOMWrapper(dialogElement);
      expect(dialog.text()).not.toContain('节点池');
      expect(selectField(wrapper, '云账号').props('options')).toContainEqual({
        label: '停用账号（已停用）', value: 'account-disabled', disabled: true,
      });
      await choose(wrapper, '云账号', account.id);
      expect(capabilities.mock.calls.map(([, region]) => region)).toEqual(['ap-southeast-1', 'ap-northeast-1', 'us-east-1']);
      expect(selectField(wrapper, '地区').props('options')).toEqual([
        { label: `${regionLabel('ap-southeast-1')}（额度已用完）`, value: 'ap-southeast-1', disabled: true, reason: '额度已用完' },
        { label: `${regionLabel('ap-northeast-1')}（可用 1）`, value: 'ap-northeast-1', disabled: false, reason: '' },
        { label: `${regionLabel('us-east-1')}（能力未验证）`, value: 'us-east-1', disabled: true, reason: '能力未验证' },
      ]);
      await dialog.get('[aria-label="套餐 ID"]').setValue('nano_3_0');
      await dialog.get('[aria-label="镜像 ID"]').setValue('ubuntu_24_04');

      await choose(wrapper, '地区', 'ap-southeast-1');
      await dialog.findAll('button').find((button) => button.text().includes('提交创建操作'))!.trigger('click');
      await flushPromises();
      expect(createNode).not.toHaveBeenCalled();
      expect(dialog.text()).toContain('ap-southeast-1 暂不可创建：额度已用完');

      await choose(wrapper, '地区', 'us-east-1');
      await dialog.findAll('button').find((button) => button.text().includes('提交创建操作'))!.trigger('click');
      await flushPromises();
      expect(createNode).not.toHaveBeenCalled();

      await choose(wrapper, '地区', 'ap-northeast-1');
      await dialog.findAll('button').find((button) => button.text().includes('提交创建操作'))!.trigger('click');
      await flushPromises();

      expect(createNode).toHaveBeenCalledWith({
        account_id: 'account-1',
        region: 'ap-northeast-1',
        plan_id: 'nano_3_0',
        image_id: 'ubuntu_24_04',
      }, '00000000-0000-4000-8000-000000000001');
      expect(router.currentRoute.value.fullPath).toBe('/operations/create-operation');
    } finally {
      wrapper.unmount();
    }
  });

  it('单区查询失败不影响其他地区，重试仅查询失败的地区', async () => {
    mockNodes([]);
    const capabilities = vi.spyOn(resourcesApi, 'capabilities')
      .mockRejectedValueOnce(new Error('查询失败'))
      .mockImplementation(async (_id, region) => regionalCapabilities(region!));
    const { wrapper } = mountNodes();
    try {
      await openRegionalForm(wrapper, ['ap-south-1', 'ap-northeast-2']);
      expect(selectField(wrapper, '地区').props('options')).toEqual([
        expect.objectContaining({ value: 'ap-south-1', disabled: true, reason: '暂时无法确认' }),
        expect.objectContaining({ value: 'ap-northeast-2', disabled: false }),
      ]);
      const dialog = new DOMWrapper([...document.querySelectorAll<HTMLElement>('[role="dialog"]')]
        .find((item) => item.style.display !== 'none')!);
      await dialog.get('[aria-label="重试失败地区"]').trigger('click');
      await flushPromises();
      expect(capabilities.mock.calls.map(([, region]) => region)).toEqual(['ap-south-1', 'ap-northeast-2', 'ap-south-1']);
      expect(selectField(wrapper, '地区').props('options')).toContainEqual(
        expect.objectContaining({ value: 'ap-south-1', disabled: false }),
      );
    } finally {
      wrapper.unmount();
    }
  });

  it('地区查询最多并发四个，切换账号后丢弃旧结果和待发请求', async () => {
    mockNodes([]);
    let release!: () => void;
    const pending = new Promise<void>((resolve) => { release = resolve; });
    const capabilities = vi.spyOn(resourcesApi, 'capabilities').mockImplementation(async (id, region) => {
      if (id === account.id) await pending;
      return regionalCapabilities(region!, id === account.id ? 'UNSUPPORTED' : 'SUPPORTED');
    });
    const regions = ['ap-south-1', 'ap-northeast-1', 'ap-northeast-2', 'us-east-1', 'eu-west-1'];
    const { wrapper } = mountNodes();
    try {
      await openRegionalForm(wrapper, regions);
      expect(capabilities).toHaveBeenCalledTimes(4);
      await choose(wrapper, '云账号', 'account-2');
      release();
      await flushPromises();
      expect(capabilities.mock.calls.filter(([id]) => id === account.id)).toHaveLength(4);
      expect(capabilities.mock.calls.filter(([id]) => id === 'account-2')).toHaveLength(5);
      expect(selectField(wrapper, '地区').props('options')).toEqual(
        regions.map((value) => expect.objectContaining({ value, disabled: false })),
      );
    } finally {
      release();
      wrapper.unmount();
    }
  });

  it('资源请求正确携带地区、分页及节点缺失筛选，兼容不带筛选的查询', async () => {
    const paths: string[] = [];
    vi.stubGlobal('fetch', async (path: string) => {
      paths.push(path);
      return Response.json({});
    });
    await resourcesApi.capabilities(account.id, 'ap-northeast-1');
    await resourcesApi.capabilities(account.id);
    await resourcesApi.nodes(2, 10, false);
    await resourcesApi.nodes(1, 100);
    await resourcesApi.operations(2, 50);
    await resourcesApi.auditEvents(3, 25);
    expect(paths).toEqual([
      '/api/v1/cloud-accounts/account-1/capabilities/?region=ap-northeast-1',
      '/api/v1/cloud-accounts/account-1/capabilities/',
      '/api/v1/nodes/?page=2&page_size=10&include_missing=false',
      '/api/v1/nodes/?page=1&page_size=100',
      '/api/v1/operations/?page=2&page_size=50',
      '/api/v1/audit-events/?page=3&page_size=25',
    ]);
  });

  it('explains and blocks creation when the region configuration disables it', async () => {
    mockNodes([]);
    vi.spyOn(resourcesApi, 'cloudAccounts').mockResolvedValue({
      items: [account], total: 1, page: 1, page_size: 20,
    });
    vi.spyOn(resourcesApi, 'nodePools').mockResolvedValue({
      items: [{
        id: 'pool-1', name: 'IP', region: 'ap-southeast-1', quota: 1,
        allow_create: false, used: 0, available: 1,
        allocations: [{ region: 'ap-southeast-1', quota: 1, used: 0, available: 1 }],
      }], total: 1, page: 1, page_size: 20,
    });
    const createNode = vi.spyOn(resourcesApi, 'createNode');
    const { wrapper } = mountNodes();

    try {
      await flushPromises();
      await wrapper.findAll('button').find((button) => button.text().includes('创建服务器'))!.trigger('click');
      await flushPromises();
      const dialog = new DOMWrapper([...document.body.querySelectorAll<HTMLElement>('[role="dialog"]')]
        .find((item) => item.style.display !== 'none')!);
      expect(dialog.text()).toContain('已禁止创建新服务器');
      expect(dialog.text()).toContain('设置台数');
      expect(dialog.findAll('button').find((button) => button.text().includes('提交创建操作'))!.element.hasAttribute('disabled')).toBe(true);
      expect(createNode).not.toHaveBeenCalled();
    } finally {
      wrapper.unmount();
    }
  });

  it('submits start, stop, and restart through the existing node-action route', async () => {
    mockNodes();
    const nodeAction = vi.spyOn(resourcesApi, 'nodeAction').mockResolvedValue({
      operation_id: 'node-operation', status: 'PENDING', target_type: 'node', target_id: 'node-1',
    });
    const { wrapper } = mountNodes();

    try {
      await flushPromises();
      await wrapper.findAll('button').find((button) => button.text().includes('启动'))!.trigger('click');
      await flushPromises();
      expect(nodeAction).toHaveBeenNthCalledWith(1, 'node-1', 'start');
      await wrapper.findAll('button').find((button) => button.text().includes('停止'))!.trigger('click');
      await flushPromises();
      expect(nodeAction).toHaveBeenNthCalledWith(2, 'node-1', 'stop');
      await wrapper.findAll('button').find((button) => button.text().includes('重启'))!.trigger('click');
      await flushPromises();
      expect(nodeAction).toHaveBeenNthCalledWith(3, 'node-1', 'reboot');
    } finally {
      wrapper.unmount();
    }
  });

  it('启动请求被拒绝时展示服务端错误并停止提交', async () => {
    mockNodes();
    const action = vi.spyOn(resourcesApi, 'nodeAction').mockRejectedValue(new ApiError(403, {
      code: 'FORBIDDEN',
      message: '该服务器不允许启动',
    }));
    const { wrapper } = mountNodes();

    try {
      await flushPromises();
      await wrapper.findAll('button').find((button) => button.text().includes('启动'))!.trigger('click');
      await flushPromises();
      expect(wrapper.text()).toContain('该服务器不允许启动');
      expect(action).toHaveBeenCalledExactlyOnceWith('node-1', 'start');
    } finally {
      wrapper.unmount();
    }
  });

  it('删除操作冲突后只刷新预览，清空旧确认文本且不会自动重试', async () => {
    mockNodes();
    const preview: ActionPreview = {
      id: 'previous', kind: 'node.delete', target_id: 'node-1',
      required_phrase: '确认删除服务器', expires_at: new Date(Date.now() + 300_000).toISOString(),
      snapshot: {},
    };
    const createPreview = vi.spyOn(resourcesApi, 'createPreview')
      .mockResolvedValueOnce(preview)
      .mockResolvedValueOnce({ ...preview, id: 'updated' });
    const action = vi.spyOn(resourcesApi, 'nodeAction').mockRejectedValueOnce(
      new ApiError(409, { code: 'PREVIEW_STALE', message: '原预览已失效' }),
    );
    const { wrapper } = mountNodes();

    try {
      await flushPromises();
      await wrapper.findAll('button').find((button) => button.text().includes('删除'))!.trigger('click');
      await flushPromises();
      const input = wrapper.get<HTMLInputElement>('[aria-label="确认文本"]');
      await input.setValue(preview.required_phrase);
      const submit = wrapper.get('[data-testid="danger-submit"]');
      await submit.trigger('click');
      await flushPromises();

      expect(createPreview).toHaveBeenCalledTimes(2);
      expect(action).toHaveBeenCalledTimes(1);
      expect(wrapper.text()).toContain('请核对新预览后再次确认');
      expect(input.element.value).toBe('');
      expect(submit.attributes('disabled')).toBeDefined();
    } finally {
      wrapper.unmount();
    }
  });

  it('requires a fresh preview, exact confirmation, and a new idempotency key for deletion', async () => {
    mockNodes();
    const preview: ActionPreview = {
      id: 'preview-1',
      kind: 'node.delete',
      target_id: 'node-1',
      required_phrase: '确认删除服务器',
      expires_at: new Date(Date.now() + 300_000).toISOString(),
      snapshot: {},
    };
    const createPreview = vi.spyOn(resourcesApi, 'createPreview').mockResolvedValue(preview);
    const nodeAction = vi.spyOn(resourcesApi, 'nodeAction').mockResolvedValue({
      operation_id: 'delete-operation', status: 'PENDING', target_type: 'node', target_id: 'node-1',
    });
    vi.stubGlobal('crypto', { randomUUID: () => '00000000-0000-4000-8000-000000000002' });
    const { wrapper, router } = mountNodes();

    try {
      await flushPromises();
      await wrapper.findAll('button').find((button) => button.text().includes('删除'))!.trigger('click');
      await flushPromises();
      expect(createPreview).toHaveBeenCalledWith({ kind: 'node.delete', target_id: 'node-1', params: {} });
      expect(document.body.textContent).toContain('确认删除服务器');

      const input = document.body.querySelector<HTMLInputElement>('[aria-label="确认文本"]')!;
      await new DOMWrapper(input).setValue('确认删除服务器');
      await new DOMWrapper(document.body.querySelector('[data-testid="danger-submit"]')!).trigger('click');
      await flushPromises();

      expect(nodeAction).toHaveBeenCalledWith(
        'node-1',
        'delete',
        { preview_id: 'preview-1', confirmation: '确认删除服务器' },
        '00000000-0000-4000-8000-000000000002',
      );
      expect(router.currentRoute.value.fullPath).toBe('/operations/delete-operation');
    } finally {
      wrapper.unmount();
    }
  });
});
