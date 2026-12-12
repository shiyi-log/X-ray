import { flushPromises, mount, RouterLinkStub } from '@vue/test-utils';

import { ApiError } from '@/api/request';
import { resourcesApi, type SystemInfo } from '@/api/resources';
import StepUpDialog from '@/components/StepUpDialog.vue';

import NodePoolAutomation from './NodePoolAutomation.vue';

const settings: SystemInfo = {
  version: '0.14.12',
  environment: 'test',
  debug: false,
  allowed_hosts: [],
  csrf_trusted_origins: [],
  provider_identity_network: { enabled: false, source: 'ENVIRONMENT' },
  node_status_sync: {
    enabled: false,
    interval_minutes: 60,
    last_scheduled_at: null,
    source: 'DEFAULT',
  },
  node_pool_sync: {
    enabled: false,
    interval_minutes: 15,
    creation_templates: [],
    last_scheduled_at: null,
    source: 'DEFAULT',
  },
  node_daily_restart: {
    enabled: false,
    time: '04:00',
    timezone: 'Asia/Shanghai',
    last_scheduled_at: null,
    source: 'DEFAULT',
  },
  usage_sync: {
    enabled: true,
    interval_minutes: 1,
    last_scheduled_at: null,
    source: 'DEFAULT',
  },
};

function mountSchedule(missingTemplateRegions: string[] = []) {
  return mount(NodePoolAutomation, {
    props: { settings, loading: false, missingTemplateRegions },
    global: { stubs: { RouterLink: RouterLinkStub, StepUpDialog: true } },
  });
}

describe('node pool automation settings', () => {
  it('已有模板失效时仍能保存重启设置并单独关闭数量对齐', async () => {
    const enabled = {
      ...settings,
      node_pool_sync: { ...settings.node_pool_sync, enabled: true },
    };
    const update = vi.spyOn(resourcesApi, 'updateSystem').mockResolvedValue(enabled);
    const wrapper = mountSchedule(['ap-southeast-1']);
    try {
      await wrapper.setProps({ settings: enabled });
      await wrapper.get('[aria-label="每日重启节点"]').trigger('click');
      expect(wrapper.get('button[type="submit"]').attributes('disabled')).toBeUndefined();
      await wrapper.get('form').trigger('submit');
      await flushPromises();
      expect(update).toHaveBeenCalledExactlyOnceWith({ node_daily_restart_enabled: true });
      await wrapper.setProps({
        settings: { ...enabled, node_daily_restart: { ...enabled.node_daily_restart, enabled: true } },
      });
      await wrapper.get('[aria-label="服务器数量对齐"]').trigger('click');
      await wrapper.get('form').trigger('submit');
      await flushPromises();
      expect(update).toHaveBeenLastCalledWith({ node_pool_sync_enabled: false });
    } finally {
      wrapper.unmount();
    }
  });

  it('warns about quantity alignment and saves only explicit draft changes', async () => {
    const saved: SystemInfo = {
      ...settings,
      node_pool_sync: { ...settings.node_pool_sync, enabled: true },
      node_daily_restart: { ...settings.node_daily_restart, time: '05:30' },
    };
    const update = vi.spyOn(resourcesApi, 'updateSystem').mockResolvedValue(saved);
    const wrapper = mountSchedule();

    try {
      await wrapper.get('[aria-label="服务器数量对齐"]').trigger('click');
      await wrapper.get('input[aria-label="每日重启时间"]').setValue('05:30');
      expect(wrapper.text()).toContain('可能被自动删除');
      expect(update).not.toHaveBeenCalled();

      await wrapper.get('form').trigger('submit');
      await flushPromises();
      expect(update).toHaveBeenCalledExactlyOnceWith({
        node_pool_sync_enabled: true,
        node_daily_restart_time: '05:30',
      });
      expect(wrapper.emitted('saved')).toEqual([[saved]]);
    } finally {
      wrapper.unmount();
    }
  });

  it('directs the user to configure missing templates and keeps both drafts for one save', async () => {
    const saved: SystemInfo = {
      ...settings,
      node_pool_sync: { ...settings.node_pool_sync, enabled: true },
      node_daily_restart: { ...settings.node_daily_restart, enabled: true },
    };
    const update = vi.spyOn(resourcesApi, 'updateSystem').mockResolvedValue(saved);
    const wrapper = mountSchedule(['ap-southeast-1']);

    try {
      await wrapper.get('[aria-label="服务器数量对齐"]').trigger('click');
      await wrapper.get('[aria-label="每日重启节点"]').trigger('click');
      expect(wrapper.text()).toContain('缺少创建模板的地区');
      expect(wrapper.text()).toContain('新加坡（ap-southeast-1）');
      expect(wrapper.getComponent(RouterLinkStub).props('to')).toEqual({
        name: 'subscriptions', query: { config: 'templates' },
      });
      expect(wrapper.getComponent(RouterLinkStub).text()).toBe('前往订阅管理配置模板');
      expect(wrapper.get('button[type="submit"]').attributes('disabled')).toBeDefined();
      await wrapper.get('form').trigger('submit');
      expect(update).not.toHaveBeenCalled();

      await wrapper.setProps({ missingTemplateRegions: [] });
      expect(wrapper.get('[aria-label="服务器数量对齐"]').attributes('aria-checked')).toBe('true');
      expect(wrapper.get('[aria-label="每日重启节点"]').attributes('aria-checked')).toBe('true');
      await wrapper.get('form').trigger('submit');
      await flushPromises();
      expect(update).toHaveBeenCalledExactlyOnceWith({
        node_pool_sync_enabled: true,
        node_daily_restart_enabled: true,
      });
      expect(wrapper.emitted('saved')).toEqual([[saved]]);
    } finally {
      wrapper.unmount();
    }
  });

  it('reports a missing template detected by the server after the page was loaded', async () => {
    const update = vi.spyOn(resourcesApi, 'updateSystem').mockRejectedValue(new ApiError(400, {
      code: 'INVALID_REQUEST',
      message: 'a creation template is required for each allocated region',
    }));
    const wrapper = mountSchedule();

    try {
      await wrapper.get('[aria-label="服务器数量对齐"]').trigger('click');
      await wrapper.get('form').trigger('submit');
      await flushPromises();
      expect(update).toHaveBeenCalledOnce();
      expect(wrapper.text()).toContain('请为有目标台数的地区添加创建模板');
      expect(wrapper.getComponent(RouterLinkStub).props('to')).toEqual({
        name: 'subscriptions', query: { config: 'templates' },
      });
      expect(wrapper.emitted('saved')).toBeUndefined();
    } finally {
      wrapper.unmount();
    }
  });

  it('keeps the pending settings and allows a retry when saving is rejected', async () => {
    const update = vi.spyOn(resourcesApi, 'updateSystem')
      .mockRejectedValueOnce(new ApiError(403, { code: 'STEP_UP_REQUIRED', message: '请重新验证身份' }))
      .mockResolvedValue({
        ...settings,
        node_daily_restart: { ...settings.node_daily_restart, enabled: true },
      });
    const wrapper = mountSchedule(['ap-southeast-1']);

    try {
      await wrapper.get('[aria-label="每日重启节点"]').trigger('click');
      await wrapper.get('form').trigger('submit');
      await flushPromises();
      expect(wrapper.findComponent(StepUpDialog).exists()).toBe(false);

      expect(update).toHaveBeenCalledTimes(1);
      expect(wrapper.text()).toContain('调度设置保存失败，请重试。');
      expect(wrapper.get('[aria-label="每日重启节点"]').attributes('aria-checked')).toBe('true');
      await wrapper.get('form').trigger('submit');
      await flushPromises();
      expect(update).toHaveBeenCalledTimes(2);
      expect(update).toHaveBeenLastCalledWith({ node_daily_restart_enabled: true });
      expect(wrapper.emitted('saved')).toHaveLength(1);
    } finally {
      wrapper.unmount();
    }
  });
});
