import { DOMWrapper, flushPromises, mount } from '@vue/test-utils';
import { Select } from 'ant-design-vue';
import { createPinia } from 'pinia';
import { createMemoryHistory, createRouter } from 'vue-router';

import { getTabKey } from '@vben/stores';

import { authApi, type AdminSession } from '@/api/auth';
import { ApiError } from '@/api/request';
import { resourcesApi, type CloudAccount, type SystemInfo } from '@/api/resources';
import { businessRoutes } from '@/router';
import { useSessionStore } from '@/stores/session';

import SubscriptionList from './index.vue';

type CreationTemplates = SystemInfo['node_pool_sync']['creation_templates'];

const shared: CreationTemplates[number] = {
  cloud_account_id: 'fixture-account',
  plan_id: 'nano_3_0',
  image_id: 'ubuntu_24_04',
};

const lightsail: CloudAccount = {
  id: shared.cloud_account_id, name: 'Lightsail 测试账号', provider: 'aws_lightsail',
  external_account_id: '111111111111', credential_version: 1, enabled: true,
  validated_at: null, last_validation_code: 'OK',
};
const aliyun: CloudAccount = { ...lightsail, id: 'fixture-aliyun', name: '阿里云测试账号', provider: 'aliyun_swas' };
const pending: CloudAccount = {
  ...lightsail, id: 'fixture-pending', name: '待验证测试账号', enabled: false,
  external_account_id: '', credential_version: 0, last_validation_code: 'CLOUD_ACCOUNT_UNVERIFIED',
};

const activeSession: AdminSession = {
  authenticated: true, mfa_enabled: false, mfa_required: false, admin: { username: 'admin' },
  expires_at: null,
};

function systemInfo(templates: CreationTemplates): SystemInfo {
  return {
    version: '0.0.2', environment: 'test', debug: false, allowed_hosts: [], csrf_trusted_origins: [],
    provider_identity_network: { enabled: false, source: 'ENVIRONMENT' },
    node_status_sync: { enabled: false, interval_minutes: 60, source: 'DEFAULT', last_scheduled_at: null },
    node_pool_sync: { enabled: false, interval_minutes: 15, source: 'DEFAULT', last_scheduled_at: null, creation_templates: templates },
    node_daily_restart: { enabled: false, time: '04:00', timezone: 'Asia/Shanghai', source: 'DEFAULT', last_scheduled_at: null },
    usage_sync: { enabled: true, interval_minutes: 1, source: 'DEFAULT', last_scheduled_at: null },
  };
}

async function mountSubscriptions(path: string) {
  const pinia = createPinia();
  useSessionStore(pinia).applySession(activeSession);
  const route = businessRoutes.find((item) => item.name === 'Root')?.children
    ?.find((item) => item.name === 'subscriptions');
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/subscriptions', name: 'subscriptions', meta: route?.meta, component: { template: '<div />' } }],
  });
  await router.push(path);
  const wrapper = mount(SubscriptionList, {
    attachTo: document.body,
    global: { plugins: [pinia, router], stubs: { transition: false, 'transition-group': false } },
  });
  await flushPromises();
  return { wrapper, router };
}

function configuration() {
  return new DOMWrapper(document.querySelector('.subscription-configuration[role="dialog"]')!);
}

type SubscriptionWrapper = Awaited<ReturnType<typeof mountSubscriptions>>['wrapper'];

function selectField(wrapper: SubscriptionWrapper, label: string) {
  const field = wrapper.findAllComponents(Select).find((control) => control.attributes('aria-label') === label);
  expect(field, `missing dropdown: ${label}`).toBeDefined();
  return field!;
}

async function choose(wrapper: SubscriptionWrapper, label: string, value: string) {
  const field = selectField(wrapper, label);
  expect(field.props('options')).toContainEqual(expect.objectContaining({ value }));
  field.vm.$emit('change', value);
  await flushPromises();
}

async function clickOption(label: string, optionLabel: string) {
  await configuration().get(`[aria-label="${label}"] .ant-select-selector`).trigger('mousedown');
  await flushPromises();
  const option = [...document.querySelectorAll<HTMLElement>('.ant-select-dropdown:not(.ant-select-dropdown-hidden) .ant-select-item-option')]
    .find((element) => element.textContent?.trim() === optionLabel);
  expect(option, `missing visible option: ${optionLabel}`).toBeDefined();
  option!.click();
  await flushPromises();
}

async function fillTemplate(wrapper: SubscriptionWrapper) {
  await choose(wrapper, '创建模板云账号', shared.cloud_account_id);
  await choose(wrapper, '创建模板预设', 'lightsail-nano');
}

describe('订阅管理配置的通用模板', () => {
  beforeEach(() => {
    const page = { items: [], total: 0, page: 1, page_size: 25 };
    vi.spyOn(resourcesApi, 'subscriptions').mockResolvedValue(page);
    vi.spyOn(resourcesApi, 'accessProfiles').mockResolvedValue(page);
    vi.spyOn(resourcesApi, 'nodePools').mockResolvedValue(page);
    vi.spyOn(resourcesApi, 'cloudAccounts').mockResolvedValue({
      items: [lightsail, aliyun, pending], total: 3, page: 1, page_size: 3,
    });
    vi.spyOn(authApi, 'session').mockResolvedValue(activeSession);
  });

  it('在订阅工具栏内配置唯一一套通用模板，无需加载地区', async () => {
    const load = vi.spyOn(resourcesApi, 'system').mockResolvedValue(systemInfo([]));
    const update = vi.spyOn(resourcesApi, 'updateSystem')
      .mockResolvedValueOnce(systemInfo([shared]))
      .mockResolvedValueOnce(systemInfo([]));
    const { wrapper, router } = await mountSubscriptions('/subscriptions');

    try {
      const tabKey = getTabKey(router.currentRoute.value);
      expect(load).not.toHaveBeenCalled();
      await wrapper.get('button[aria-label="订阅管理配置"]').trigger('click');
      await flushPromises();
      expect(router.currentRoute.value.query.config).toBe('templates');
      expect(getTabKey(router.currentRoute.value)).toBe(tabKey);
      expect(load).toHaveBeenCalledOnce();
      expect(configuration().text()).toContain('通用模板');
      expect(configuration().text()).toContain('所有地区');
      expect(configuration().text()).toContain('费用');
      expect(configuration().find('[aria-label="创建模板地区"]').exists()).toBe(false);
      expect(resourcesApi.nodePools).not.toHaveBeenCalled();

      await clickOption('创建模板云账号', 'Lightsail 测试账号（AWS Lightsail）');
      await clickOption('创建模板预设', 'Nano / Ubuntu 24.04 LTS');
      expect(selectField(wrapper, '创建模板云账号').props('options')).not.toContainEqual(expect.objectContaining({ value: pending.id }));
      expect(selectField(wrapper, '创建模板套餐').props('value')).toBe('nano_3_0');
      expect(selectField(wrapper, '创建模板镜像').props('value')).toBe('ubuntu_24_04');
      expect(update).not.toHaveBeenCalled();
      await configuration().get('button[aria-label="保存通用模板"]').trigger('click');
      await flushPromises();
      expect(update).toHaveBeenLastCalledWith({ node_pool_sync_creation_templates: [shared] });
      expect(configuration().text()).toContain(shared.plan_id);
      await configuration().get('button[aria-label="删除通用模板"]').trigger('click');
      await flushPromises();
      expect(update).toHaveBeenLastCalledWith({ node_pool_sync_creation_templates: [] });
      expect(configuration().text()).toContain('暂无通用模板');
      await configuration().get('.ant-modal-close').trigger('click');
      await flushPromises();
      expect(router.currentRoute.value.query.config).toBeUndefined();
    } finally {
      wrapper.unmount();
    }
  });

  it('只为当前 Lightsail 模板说明跨地区套餐匹配和价格限制', async () => {
    vi.spyOn(resourcesApi, 'system').mockResolvedValue(systemInfo([shared]));
    const { wrapper } = await mountSubscriptions('/subscriptions?config=templates');

    try {
      const note = 'Lightsail 的套餐编号和所含流量因地区而异';
      expect(configuration().text()).toContain(note);
      expect(configuration().text()).toContain('规格和公网 IP 类型与模板一致');
      expect(configuration().text()).toContain('价格不高于模板');
      expect(configuration().text()).toContain('无法核实或匹配结果不唯一时，不会自动下单');
      await configuration().get('button[aria-label="编辑通用模板"]').trigger('click');
      expect(configuration().text()).toContain(note);
      await choose(wrapper, '创建模板云账号', aliyun.id);
      expect(configuration().text()).not.toContain(note);
      await configuration().get('button[aria-label="取消编辑"]').trigger('click');
      expect(configuration().text()).toContain(note);
    } finally {
      wrapper.unmount();
    }
  });

  it('retains a failed template draft and lets the administrator retry without a password prompt', async () => {
    vi.spyOn(resourcesApi, 'system').mockResolvedValue(systemInfo([]));
    const update = vi.spyOn(resourcesApi, 'updateSystem')
      .mockRejectedValueOnce(new ApiError(403, { code: 'ACTION_UNAVAILABLE', message: '模板保存失败' }))
      .mockResolvedValueOnce(systemInfo([shared]));
    const { wrapper } = await mountSubscriptions('/subscriptions?config=templates');

    try {
      await fillTemplate(wrapper);
      await configuration().get('button[aria-label="保存通用模板"]').trigger('click');
      await flushPromises();
      expect(document.querySelector('input[type="password"]')).toBeNull();
      expect(configuration().text()).toContain('模板保存失败');
      expect(update).toHaveBeenCalledExactlyOnceWith({ node_pool_sync_creation_templates: [shared] });
      expect(selectField(wrapper, '创建模板套餐').props('value')).toBe(shared.plan_id);
      await configuration().get('button[aria-label="保存通用模板"]').trigger('click');
      await flushPromises();
      expect(update).toHaveBeenCalledTimes(2);
      expect(update).toHaveBeenLastCalledWith({ node_pool_sync_creation_templates: [shared] });
      expect(configuration().text()).not.toContain('模板保存失败');
      expect(configuration().find('button[aria-label="删除通用模板"]').exists()).toBe(true);
    } finally {
      wrapper.unmount();
    }
  });

  it('替换通用模板的停用账号，保存失败时保留草稿和原配置', async () => {
    const disabled = { ...lightsail, id: 'old-account', name: '旧账号', enabled: false };
    const original = { ...shared, cloud_account_id: disabled.id };
    vi.mocked(resourcesApi.cloudAccounts).mockResolvedValue({
      items: [disabled, lightsail], total: 2, page: 1, page_size: 2,
    });
    vi.spyOn(resourcesApi, 'system').mockResolvedValue(systemInfo([original]));
    const update = vi.spyOn(resourcesApi, 'updateSystem')
      .mockRejectedValueOnce(new Error('暂时无法保存'))
      .mockResolvedValueOnce(systemInfo([shared]));
    const { wrapper } = await mountSubscriptions('/subscriptions?config=templates');

    try {
      expect(configuration().text()).toContain('云账号已停用');
      await configuration().get('button[aria-label="编辑通用模板"]').trigger('click');
      await choose(wrapper, '创建模板云账号', lightsail.id);
      expect(selectField(wrapper, '创建模板套餐').props('value')).toBe(original.plan_id);
      expect(selectField(wrapper, '创建模板镜像').props('value')).toBe(original.image_id);
      const save = configuration().get('button[aria-label="保存通用模板"]');
      await save.trigger('click');
      await flushPromises();
      expect(update).toHaveBeenCalledExactlyOnceWith({ node_pool_sync_creation_templates: [shared] });
      expect(configuration().text()).toContain('暂时无法保存');
      expect(configuration().text()).toContain('云账号已停用');
      expect(selectField(wrapper, '创建模板云账号').props('value')).toBe(lightsail.id);
      await save.trigger('click');
      await flushPromises();
      expect(update).toHaveBeenCalledTimes(2);
      expect(update).toHaveBeenLastCalledWith({ node_pool_sync_creation_templates: [shared] });
      expect(configuration().text()).not.toContain('云账号已停用');
      expect(configuration().find('button[aria-label="保存通用模板"]').exists()).toBe(false);
    } finally {
      wrapper.unmount();
    }
  });

  it.each([
    ['missing', '云账号不存在'],
    [pending.id, '云账号未验证'],
  ])('标明账号 %s 的问题，取消编辑不提交草稿', async (account, issue) => {
    vi.spyOn(resourcesApi, 'system').mockResolvedValue(systemInfo([{ ...shared, cloud_account_id: account }]));
    const update = vi.spyOn(resourcesApi, 'updateSystem');
    const { wrapper } = await mountSubscriptions('/subscriptions?config=templates');
    try {
      expect(configuration().text()).toContain(issue);
      await configuration().get('button[aria-label="编辑通用模板"]').trigger('click');
      await choose(wrapper, '创建模板云账号', lightsail.id);
      await choose(wrapper, '创建模板预设', 'lightsail-micro');
      await configuration().get('button[aria-label="取消编辑"]').trigger('click');
      expect(update).not.toHaveBeenCalled();
      expect(configuration().find('button[aria-label="保存通用模板"]').exists()).toBe(false);
      expect(configuration().text()).toContain(issue);
    } finally {
      wrapper.unmount();
    }
  });

  it('keeps the template visible when deletion fails', async () => {
    vi.spyOn(resourcesApi, 'system').mockResolvedValue(systemInfo([shared]));
    vi.spyOn(resourcesApi, 'updateSystem').mockRejectedValue(new Error('模板删除失败'));
    const { wrapper } = await mountSubscriptions('/subscriptions?config=templates');

    try {
      await configuration().get('button[aria-label="删除通用模板"]').trigger('click');
      await flushPromises();
      expect(configuration().text()).toContain('模板删除失败');
      expect(configuration().text()).toContain(shared.plan_id);
    } finally {
      wrapper.unmount();
    }
  });

  it('clears an incompatible preset when changing provider and accepts custom IDs', async () => {
    vi.spyOn(resourcesApi, 'system').mockResolvedValue(systemInfo([]));
    const update = vi.spyOn(resourcesApi, 'updateSystem').mockResolvedValue(systemInfo([]));
    const { wrapper } = await mountSubscriptions('/subscriptions?config=templates');

    try {
      await fillTemplate(wrapper);
      await choose(wrapper, '创建模板云账号', aliyun.id);
      expect(selectField(wrapper, '创建模板预设').props('value')).toBeUndefined();
      expect(selectField(wrapper, '创建模板套餐').props('value')).toBeUndefined();
      expect(selectField(wrapper, '创建模板镜像').props('value')).toBeUndefined();
      expect(selectField(wrapper, '创建模板套餐').props('options')).not.toContainEqual(expect.objectContaining({ value: 'nano_3_0' }));

      await choose(wrapper, '创建模板套餐', '__custom_id__');
      await choose(wrapper, '创建模板镜像', '__custom_id__');
      await configuration().get('input[aria-label="自定义套餐 ID"]').setValue('fixture-alicloud-plan');
      await configuration().get('input[aria-label="自定义镜像 ID"]').setValue('fixture-alicloud-image');
      await configuration().get('button[aria-label="保存通用模板"]').trigger('click');
      await flushPromises();
      expect(update).toHaveBeenCalledExactlyOnceWith({ node_pool_sync_creation_templates: [{
        cloud_account_id: aliyun.id,
        plan_id: 'fixture-alicloud-plan', image_id: 'fixture-alicloud-image',
      }] });
    } finally {
      wrapper.unmount();
    }
  });

  it('旧模板冲突时不默认选取，选择并保存后只剩一套', async () => {
    const other = { cloud_account_id: aliyun.id, plan_id: 'saved-plan', image_id: 'saved-image' };
    const settings = systemInfo([]);
    settings.node_pool_sync.legacy_creation_templates = [shared, other];
    vi.spyOn(resourcesApi, 'system').mockResolvedValue(settings);
    const update = vi.spyOn(resourcesApi, 'updateSystem').mockResolvedValue(systemInfo([other]));
    const { wrapper } = await mountSubscriptions('/subscriptions?config=templates');

    try {
      expect(configuration().text()).toContain('旧模板');
      expect(selectField(wrapper, '创建模板云账号').props('value')).toBeUndefined();
      expect(configuration().text()).toContain(other.plan_id);
      expect(configuration().text()).toContain(shared.plan_id);
      await configuration().get('button[aria-label="使用旧模板 2"]').trigger('click');
      await flushPromises();
      expect(update).not.toHaveBeenCalled();
      expect(selectField(wrapper, '创建模板云账号').props('value')).toBe(aliyun.id);
      expect(selectField(wrapper, '创建模板套餐').props('value')).toBe(other.plan_id);
      expect(selectField(wrapper, '创建模板镜像').props('value')).toBe(other.image_id);
      await configuration().get('button[aria-label="保存通用模板"]').trigger('click');
      await flushPromises();
      expect(update).toHaveBeenCalledExactlyOnceWith({ node_pool_sync_creation_templates: [other] });
      expect(configuration().text()).not.toContain('旧模板');
      expect(configuration().text()).toContain(other.plan_id);
      expect(configuration().text()).not.toContain(shared.plan_id);
    } finally {
      wrapper.unmount();
    }
  });
});
