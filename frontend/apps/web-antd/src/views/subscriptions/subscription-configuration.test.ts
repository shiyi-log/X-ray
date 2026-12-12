import { DOMWrapper, flushPromises, mount } from '@vue/test-utils';
import { Select } from 'ant-design-vue';
import { createPinia } from 'pinia';
import { createMemoryHistory, createRouter } from 'vue-router';

import { getTabKey } from '@vben/stores';

import { authApi, type AdminSession } from '@/api/auth';
import { ApiError } from '@/api/request';
import { resourcesApi, type CloudAccount, type SystemInfo } from '@/api/resources';
import StepUpDialog from '@/components/StepUpDialog.vue';
import { businessRoutes } from '@/router';
import { useSessionStore } from '@/stores/session';

import SubscriptionList from './index.vue';

type CreationTemplates = SystemInfo['node_pool_sync']['creation_templates'];

const singapore: CreationTemplates[number] = {
  region: 'ap-southeast-1',
  cloud_account_id: 'fixture-account',
  plan_id: 'nano_3_0',
  image_id: 'ubuntu_24_04',
};

const lightsail: CloudAccount = {
  id: singapore.cloud_account_id, name: 'Lightsail 测试账号', provider: 'aws_lightsail',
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
  recent_auth_until: null, expires_at: null,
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
  await choose(wrapper, '创建模板地区', singapore.region);
  await choose(wrapper, '创建模板云账号', singapore.cloud_account_id);
  await choose(wrapper, '创建模板预设', 'lightsail-nano');
}

describe('订阅管理配置的模板池', () => {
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

  it('opens the template pool from the subscriptions toolbar and uses existing settings', async () => {
    const load = vi.spyOn(resourcesApi, 'system').mockResolvedValue(systemInfo([]));
    const update = vi.spyOn(resourcesApi, 'updateSystem')
      .mockResolvedValueOnce(systemInfo([singapore]))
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
      expect(configuration().text()).toContain('模板池');

      await clickOption('创建模板地区', '新加坡（ap-southeast-1）');
      await clickOption('创建模板云账号', 'Lightsail 测试账号（AWS Lightsail）');
      await clickOption('创建模板预设', 'Nano / Ubuntu 24.04 LTS');
      expect(selectField(wrapper, '创建模板云账号').props('options')).not.toContainEqual(expect.objectContaining({ value: pending.id }));
      expect(selectField(wrapper, '创建模板套餐').props('value')).toBe('nano_3_0');
      expect(selectField(wrapper, '创建模板镜像').props('value')).toBe('ubuntu_24_04');
      expect(update).not.toHaveBeenCalled();
      await configuration().get('button[aria-label="添加创建模板"]').trigger('click');
      await flushPromises();
      expect(update).toHaveBeenLastCalledWith({ node_pool_sync_creation_templates: [singapore] });
      expect(configuration().text()).toContain('新加坡');
      await configuration().get('button[aria-label="删除 ap-southeast-1 创建模板"]').trigger('click');
      await flushPromises();
      expect(update).toHaveBeenLastCalledWith({ node_pool_sync_creation_templates: [] });
      expect(configuration().text()).not.toContain('新加坡');
      await configuration().get('.ant-modal-close').trigger('click');
      await flushPromises();
      expect(router.currentRoute.value.query.config).toBeUndefined();
    } finally {
      wrapper.unmount();
    }
  });

  it('retains a failed template draft and lets the administrator retry without a password prompt', async () => {
    vi.spyOn(resourcesApi, 'system').mockResolvedValue(systemInfo([]));
    const update = vi.spyOn(resourcesApi, 'updateSystem')
      .mockRejectedValueOnce(new ApiError(403, { code: 'STEP_UP_REQUIRED', message: '模板保存失败' }))
      .mockResolvedValueOnce(systemInfo([singapore]));
    const { wrapper } = await mountSubscriptions('/subscriptions?config=templates');

    try {
      await fillTemplate(wrapper);
      await configuration().get('button[aria-label="添加创建模板"]').trigger('click');
      await flushPromises();
      expect(wrapper.findComponent(StepUpDialog).exists()).toBe(false);
      expect(configuration().text()).toContain('模板保存失败');
      expect(update).toHaveBeenCalledExactlyOnceWith({ node_pool_sync_creation_templates: [singapore] });
      expect(selectField(wrapper, '创建模板地区').props('value')).toBe(singapore.region);
      await configuration().get('button[aria-label="添加创建模板"]').trigger('click');
      await flushPromises();
      expect(update).toHaveBeenCalledTimes(2);
      expect(update).toHaveBeenLastCalledWith({ node_pool_sync_creation_templates: [singapore] });
      expect(configuration().text()).not.toContain('模板保存失败');
      expect(configuration().find('button[aria-label="删除 ap-southeast-1 创建模板"]').exists()).toBe(true);
    } finally {
      wrapper.unmount();
    }
  });

  it('标明停用账号并原位替换模板，保存失败后保留草稿和其他地区', async () => {
    const disabled = { ...lightsail, id: 'old-account', name: '旧账号', enabled: false };
    const original = { ...singapore, cloud_account_id: disabled.id };
    const other: CreationTemplates[number] = { ...singapore, region: 'ap-northeast-1' };
    vi.mocked(resourcesApi.cloudAccounts).mockResolvedValue({
      items: [disabled, lightsail], total: 2, page: 1, page_size: 2,
    });
    vi.spyOn(resourcesApi, 'system').mockResolvedValue(systemInfo([original, other]));
    const update = vi.spyOn(resourcesApi, 'updateSystem')
      .mockRejectedValueOnce(new Error('暂时无法保存'))
      .mockResolvedValueOnce(systemInfo([singapore, other]));
    const { wrapper } = await mountSubscriptions('/subscriptions?config=templates');

    try {
      expect(configuration().text()).toContain('云账号已停用');
      await configuration().get('button[aria-label="编辑 ap-southeast-1 创建模板"]').trigger('click');
      expect(selectField(wrapper, '创建模板地区').props('disabled')).toBe(true);
      await choose(wrapper, '创建模板云账号', lightsail.id);
      expect(selectField(wrapper, '创建模板套餐').props('value')).toBe(original.plan_id);
      expect(selectField(wrapper, '创建模板镜像').props('value')).toBe(original.image_id);
      const save = configuration().get('button[aria-label="保存模板修改"]');
      await save.trigger('click');
      await flushPromises();
      expect(update).toHaveBeenCalledExactlyOnceWith({ node_pool_sync_creation_templates: [singapore, other] });
      expect(configuration().text()).toContain('暂时无法保存');
      expect(configuration().text()).toContain('云账号已停用');
      expect(selectField(wrapper, '创建模板云账号').props('value')).toBe(lightsail.id);
      await save.trigger('click');
      await flushPromises();
      expect(update).toHaveBeenCalledTimes(2);
      expect(update).toHaveBeenLastCalledWith({ node_pool_sync_creation_templates: [singapore, other] });
      expect(configuration().text()).not.toContain('云账号已停用');
      expect(configuration().find('button[aria-label="添加创建模板"]').exists()).toBe(true);
    } finally {
      wrapper.unmount();
    }
  });

  it('显示缺失和未验证账号，取消编辑不提交草稿', async () => {
    vi.spyOn(resourcesApi, 'system').mockResolvedValue(systemInfo([
      { ...singapore, cloud_account_id: 'missing' },
      { ...singapore, region: 'ap-northeast-1', cloud_account_id: pending.id },
    ]));
    const update = vi.spyOn(resourcesApi, 'updateSystem');
    const { wrapper } = await mountSubscriptions('/subscriptions?config=templates');
    try {
      expect(configuration().text()).toContain('云账号不存在');
      expect(configuration().text()).toContain('云账号未验证');
      await configuration().get('button[aria-label="编辑 ap-southeast-1 创建模板"]').trigger('click');
      await choose(wrapper, '创建模板云账号', lightsail.id);
      await choose(wrapper, '创建模板预设', 'lightsail-micro');
      await configuration().get('button[aria-label="取消编辑"]').trigger('click');
      expect(update).not.toHaveBeenCalled();
      expect(selectField(wrapper, '创建模板地区').props('disabled')).toBe(false);
      expect(selectField(wrapper, '创建模板套餐').props('value')).toBeUndefined();
      expect(configuration().text()).toContain('云账号不存在');
    } finally {
      wrapper.unmount();
    }
  });

  it('keeps the template visible when deletion fails', async () => {
    vi.spyOn(resourcesApi, 'system').mockResolvedValue(systemInfo([singapore]));
    vi.spyOn(resourcesApi, 'updateSystem').mockRejectedValue(new Error('模板删除失败'));
    const { wrapper } = await mountSubscriptions('/subscriptions?config=templates');

    try {
      await configuration().get('button[aria-label="删除 ap-southeast-1 创建模板"]').trigger('click');
      await flushPromises();
      expect(configuration().text()).toContain('模板删除失败');
      expect(configuration().text()).toContain('新加坡');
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
      await configuration().get('button[aria-label="添加创建模板"]').trigger('click');
      await flushPromises();
      expect(update).toHaveBeenCalledExactlyOnceWith({ node_pool_sync_creation_templates: [{
        region: singapore.region, cloud_account_id: aliyun.id,
        plan_id: 'fixture-alicloud-plan', image_id: 'fixture-alicloud-image',
      }] });
    } finally {
      wrapper.unmount();
    }
  });

  it('offers saved templates from the selected provider and marks configured regions', async () => {
    const saved: CreationTemplates[number] = {
      region: 'ap-east-1', cloud_account_id: aliyun.id,
      plan_id: 'saved-plan', image_id: 'saved-image',
    };
    vi.spyOn(resourcesApi, 'system').mockResolvedValue(systemInfo([saved]));
    const { wrapper } = await mountSubscriptions('/subscriptions?config=templates');

    try {
      expect(selectField(wrapper, '创建模板地区').props('options')).toContainEqual(
        expect.objectContaining({ value: saved.region, disabled: true }),
      );
      await choose(wrapper, '创建模板云账号', lightsail.id);
      expect(selectField(wrapper, '创建模板预设').props('options')).not.toContainEqual(
        expect.objectContaining({ value: 'template-ap-east-1' }),
      );
      await choose(wrapper, '创建模板云账号', aliyun.id);
      await choose(wrapper, '创建模板预设', 'template-ap-east-1');
      expect(selectField(wrapper, '创建模板套餐').props('value')).toBe(saved.plan_id);
      expect(selectField(wrapper, '创建模板镜像').props('value')).toBe(saved.image_id);
    } finally {
      wrapper.unmount();
    }
  });
});
