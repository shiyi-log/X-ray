import { flushPromises, mount } from '@vue/test-utils';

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

function mountSchedule() {
  return mount(NodePoolAutomation, {
    props: { settings, loading: false },
    global: { stubs: { StepUpDialog: true } },
  });
}

describe('node pool automation settings', () => {
  it('warns about quantity alignment and saves only explicit draft changes', async () => {
    const saved: SystemInfo = {
      ...settings,
      node_pool_sync: { ...settings.node_pool_sync, enabled: true },
      node_daily_restart: { ...settings.node_daily_restart, time: '05:30' },
    };
    const update = vi.spyOn(resourcesApi, 'updateSystem').mockResolvedValue(saved);
    const wrapper = mountSchedule();

    try {
      await wrapper.get('[aria-label="地址池数量对齐"]').trigger('click');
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

  it('keeps a draft when step-up is required and saves only after a second submission', async () => {
    const update = vi.spyOn(resourcesApi, 'updateSystem')
      .mockRejectedValueOnce(new ApiError(403, { code: 'STEP_UP_REQUIRED', message: '请重新验证身份' }))
      .mockResolvedValue({
        ...settings,
        node_daily_restart: { ...settings.node_daily_restart, enabled: true },
      });
    const wrapper = mountSchedule();

    try {
      await wrapper.get('[aria-label="每日重启节点"]').trigger('click');
      await wrapper.get('form').trigger('submit');
      await flushPromises();
      wrapper.getComponent(StepUpDialog).vm.$emit('verified');
      await flushPromises();

      expect(update).toHaveBeenCalledTimes(1);
      expect(wrapper.get('[aria-label="每日重启节点"]').attributes('aria-checked')).toBe('true');
      await wrapper.get('form').trigger('submit');
      await flushPromises();
      expect(update).toHaveBeenCalledTimes(2);
      expect(update).toHaveBeenLastCalledWith({ node_daily_restart_enabled: true });
    } finally {
      wrapper.unmount();
    }
  });
});
