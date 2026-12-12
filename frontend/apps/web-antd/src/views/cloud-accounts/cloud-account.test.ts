import { Modal } from 'ant-design-vue';
import { DOMWrapper, flushPromises, mount } from '@vue/test-utils';

import { resetCsrfToken } from '@/api/request';
import { resourcesApi } from '@/api/resources';
import StepUpDialog from '@/components/StepUpDialog.vue';

import CloudAccounts from './index.vue';

function inputFor(dialog: DOMWrapper<Element>, labelText: string) {
  const label = [...dialog.element.querySelectorAll('label')].find(
    (item) => item.textContent === labelText,
  );
  expect(label, `missing label ${labelText}`).toBeDefined();
  return dialog.get<HTMLInputElement>(`input[id="${label!.htmlFor}"]`);
}

describe('cloud account form with real Ant components', () => {
  it('lets the administrator enable or disable a cloud account from the list', async () => {
    const account = {
      id: 'account-1', name: '测试账号', provider: 'aws_lightsail',
      external_account_id: 'external-1', credential_version: 1,
      enabled: true, validated_at: null, last_validation_code: 'OK',
    } as const;
    vi.spyOn(resourcesApi, 'cloudAccounts').mockResolvedValue({
      items: [account], total: 1, page: 1, page_size: 20,
    });
    const updateAccount = vi.spyOn(resourcesApi, 'updateCloudAccount').mockResolvedValue({
      ...account, enabled: false,
    });
    const wrapper = mount(CloudAccounts, {
      attachTo: document.body,
      global: { stubs: { transition: false, 'transition-group': false } },
    });

    try {
      await flushPromises();
      const toggle = wrapper.get('[role="switch"][aria-label="停用 测试账号"]');
      await toggle.trigger('click');
      await vi.waitFor(() => expect(updateAccount).toHaveBeenCalledWith('account-1', { enabled: false }));
      await flushPromises();
      expect(wrapper.get('[role="switch"][aria-label="启用 测试账号"]').attributes('aria-checked')).toBe('false');
    } finally {
      wrapper.unmount();
    }
  });

  it('saves an empty form and shows the newly created account as pending', async () => {
    const account = {
      id: 'pending-1', name: '未命名云账号', provider: 'aws_lightsail',
      external_account_id: '', credential_version: 0,
      enabled: false, validated_at: null, last_validation_code: 'CLOUD_ACCOUNT_UNVERIFIED',
    } as const;
    vi.spyOn(resourcesApi, 'cloudAccounts')
      .mockResolvedValueOnce({ items: [], total: 0, page: 1, page_size: 20 })
      .mockResolvedValue({ items: [account], total: 1, page: 1, page_size: 20 });
    const createAccount = vi.spyOn(resourcesApi, 'createCloudAccount').mockResolvedValue(account);
    const wrapper = mount(CloudAccounts, {
      attachTo: document.body,
      global: { stubs: { transition: false, 'transition-group': false } },
    });

    try {
      await flushPromises();
      await wrapper.findAll('button').find((item) => item.text() === '添加账号')!.trigger('click');
      await flushPromises();
      const dialog = new DOMWrapper(document.querySelector('[role="dialog"]')!);
      expect(dialog.get('button[type="submit"]').text().replaceAll(' ', '')).toBe('保存');
      await dialog.get('form').trigger('submit');
      await vi.waitFor(() => expect(createAccount).toHaveBeenCalledWith({
        name: '',
        provider: 'aws_lightsail',
        credentials: { access_key_id: '', secret_access_key: '' },
      }));
      expect(wrapper.getComponent(Modal).props('open')).toBe(false);
      expect(wrapper.text()).toContain('未命名云账号');
      expect(wrapper.text()).toContain('待验证');
      expect(wrapper.get('[role="switch"]').attributes('disabled')).toBeDefined();
    } finally {
      wrapper.unmount();
    }
  });

  it('verifies an account with stored credentials only after an explicit request', async () => {
    const account = {
      id: 'pending-1', name: '待验证账号', provider: 'aws_lightsail',
      external_account_id: '', credential_version: 1,
      enabled: false, validated_at: null, last_validation_code: 'CLOUD_ACCOUNT_UNVERIFIED',
    } as const;
    vi.spyOn(resourcesApi, 'cloudAccounts')
      .mockResolvedValueOnce({ items: [account], total: 1, page: 1, page_size: 20 })
      .mockResolvedValue({
        items: [{ ...account, external_account_id: 'external-1', last_validation_code: 'OK' }],
        total: 1, page: 1, page_size: 20,
      });
    const validate = vi.spyOn(resourcesApi, 'validateCloudAccount').mockResolvedValue({
      external_account_id: 'external-1', principal_id: 'principal-1', verified_at: '2026-12-12T12:00:00Z',
    });
    const wrapper = mount(CloudAccounts, {
      attachTo: document.body,
      global: { stubs: { transition: false, 'transition-group': false } },
    });

    try {
      await flushPromises();
      await wrapper.get('button[aria-label="验证凭据 待验证账号"]').trigger('click');
      await flushPromises();
      const dialog = new DOMWrapper(document.querySelector('[role="dialog"]')!);
      expect(validate).not.toHaveBeenCalled();
      await inputFor(dialog, '区域').setValue('ap-east-1');
      await dialog.get('form').trigger('submit');
      await vi.waitFor(() => expect(validate).toHaveBeenCalledWith('pending-1', { region: 'ap-east-1' }));
      expect(wrapper.text()).toContain('external-1');
      expect(wrapper.get('[role="switch"]').attributes('disabled')).toBeUndefined();
    } finally {
      wrapper.unmount();
    }
  });

  it('saves a partial draft credential after step-up and offers validation separately', async () => {
    const account = {
      id: 'pending-1', name: '待配置账号', provider: 'aliyun_swas',
      external_account_id: '', credential_version: 0,
      enabled: false, validated_at: null, last_validation_code: 'CLOUD_ACCOUNT_UNVERIFIED',
    } as const;
    const saved = { ...account, credential_version: 1 };
    vi.spyOn(resourcesApi, 'cloudAccounts')
      .mockResolvedValueOnce({ items: [account], total: 1, page: 1, page_size: 20 })
      .mockResolvedValue({ items: [saved], total: 1, page: 1, page_size: 20 });
    const validate = vi.spyOn(resourcesApi, 'validateCloudAccount');
    const writes = vi.fn()
      .mockResolvedValueOnce(Response.json({
        code: 'STEP_UP_REQUIRED', message: '请重新验证身份',
      }, { status: 403 }))
      .mockResolvedValueOnce(Response.json(saved));
    resetCsrfToken();
    vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit) => {
      if (path === '/api/v1/auth/csrf') return Response.json({ csrf_token: 'fixture-csrf' });
      return writes(path, init.method, JSON.parse(String(init.body)));
    }));
    const wrapper = mount(CloudAccounts, {
      attachTo: document.body,
      global: { stubs: { StepUpDialog: true, transition: false, 'transition-group': false } },
    });

    try {
      await flushPromises();
      expect(wrapper.find('button[aria-label="验证凭据 待配置账号"]').exists()).toBe(false);
      await wrapper.get('button[aria-label="补充凭据 待配置账号"]').trigger('click');
      await flushPromises();
      const dialog = new DOMWrapper(document.querySelector('[role="dialog"]')!);
      expect(dialog.text()).not.toContain('区域');
      expect(dialog.get('button[type="submit"]').text()).toBe('保存凭据');
      await inputFor(dialog, 'Secret Key').setValue('fixture-secret-only');
      await dialog.get('form').trigger('submit');
      await vi.waitFor(() => expect(wrapper.findComponent(StepUpDialog).exists()).toBe(true));
      const payload = {
        credentials: { access_key_secret: 'fixture-secret-only' },
        expected_version: 0,
      };
      const endpoint = '/api/v1/cloud-accounts/pending-1/draft-credentials/';
      expect(writes).toHaveBeenCalledExactlyOnceWith(endpoint, 'PATCH', payload);
      expect(inputFor(dialog, 'Access Key').element.value).toBe('');
      expect(inputFor(dialog, 'Secret Key').element.value).toBe('');
      wrapper.getComponent(StepUpDialog).vm.$emit('verified');
      await flushPromises();
      expect(writes).toHaveBeenCalledTimes(1);
      await inputFor(dialog, 'Secret Key').setValue('fixture-secret-only');
      await dialog.get('form').trigger('submit');
      await vi.waitFor(() => expect(writes).toHaveBeenNthCalledWith(2, endpoint, 'PATCH', payload));
      await vi.waitFor(() =>
        expect(wrapper.find('button[aria-label="验证凭据 待配置账号"]').exists()).toBe(true),
      );
      expect(validate).not.toHaveBeenCalled();
      expect(wrapper.get('[role="switch"]').attributes('disabled')).toBeDefined();
    } finally {
      wrapper.unmount();
      vi.unstubAllGlobals();
      resetCsrfToken();
    }
  });

  it('allows an empty draft credential save without starting validation', async () => {
    const account = {
      id: 'pending-empty', name: '待配置账号', provider: 'aws_lightsail',
      external_account_id: '', credential_version: 0,
      enabled: false, validated_at: null, last_validation_code: 'CLOUD_ACCOUNT_UNVERIFIED',
    } as const;
    vi.spyOn(resourcesApi, 'cloudAccounts').mockResolvedValue({
      items: [account], total: 1, page: 1, page_size: 20,
    });
    const writes = vi.fn().mockResolvedValue(Response.json(account));
    resetCsrfToken();
    vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit) => {
      if (path === '/api/v1/auth/csrf') return Response.json({ csrf_token: 'fixture-csrf' });
      return writes(path, init.method, JSON.parse(String(init.body)));
    }));
    const wrapper = mount(CloudAccounts, {
      attachTo: document.body,
      global: { stubs: { transition: false, 'transition-group': false } },
    });

    try {
      await flushPromises();
      await wrapper.get('button[aria-label="补充凭据 待配置账号"]').trigger('click');
      await flushPromises();
      const dialog = new DOMWrapper(document.querySelector('[role="dialog"]')!);
      await dialog.get('form').trigger('submit');
      await vi.waitFor(() => expect(writes).toHaveBeenCalledExactlyOnceWith(
        '/api/v1/cloud-accounts/pending-empty/draft-credentials/',
        'PATCH',
        { credentials: {}, expected_version: 0 },
      ));
      expect(wrapper.find('button[aria-label="验证凭据 待配置账号"]').exists()).toBe(false);
    } finally {
      wrapper.unmount();
      vi.unstubAllGlobals();
      resetCsrfToken();
    }
  });

  it('submits partial credentials and clears them after a failed save', async () => {
    vi.spyOn(resourcesApi, 'cloudAccounts').mockResolvedValue({
      items: [], total: 0, page: 1, page_size: 20,
    });
    const createAccount = vi.spyOn(resourcesApi, 'createCloudAccount')
      .mockRejectedValue(new Error('本地模拟保存失败'));
    const fetch = vi.fn(() => {
      throw new Error('Unexpected network request');
    });
    vi.stubGlobal('fetch', fetch);
    const wrapper = mount(CloudAccounts, {
      attachTo: document.body,
      global: { stubs: { transition: false, 'transition-group': false } },
    });

    try {
      await flushPromises();
      const add = wrapper.findAll('button').find((item) => item.text() === '添加账号')!;
      await add.trigger('click');
      await flushPromises();
      const dialog = new DOMWrapper(document.querySelector('[role="dialog"]')!);
      await inputFor(dialog, '名称').setValue('本地表单测试');
      await inputFor(dialog, 'Access Key').setValue('fixture-access-only');
      await dialog.get('form').trigger('submit');
      await vi.waitFor(() => expect(createAccount).toHaveBeenCalledTimes(1));
      expect(createAccount).toHaveBeenCalledWith({
        name: '本地表单测试',
        provider: 'aws_lightsail',
        credentials: {
          access_key_id: 'fixture-access-only',
          secret_access_key: '',
        },
      });
      await flushPromises();
      expect(inputFor(dialog, 'Access Key').element.value).toBe('');
      expect(inputFor(dialog, 'Secret Key').element.value).toBe('');
      expect(dialog.get('.ant-alert').text()).toContain('本地模拟保存失败');
      expect(document.querySelector('[role="dialog"]')).not.toBeNull();
      expect(fetch).not.toHaveBeenCalled();
    } finally {
      wrapper.unmount();
      vi.unstubAllGlobals();
    }
  }, 15000);

  it('clears both credentials on cancel before reopening the form', async () => {
    vi.spyOn(resourcesApi, 'cloudAccounts').mockResolvedValue({
      items: [], total: 0, page: 1, page_size: 20,
    });
    const createAccount = vi.spyOn(resourcesApi, 'createCloudAccount');
    const fetch = vi.fn(() => {
      throw new Error('Unexpected network request');
    });
    vi.stubGlobal('fetch', fetch);
    const wrapper = mount(CloudAccounts, {
      attachTo: document.body,
      global: { stubs: { transition: false, 'transition-group': false } },
    });
    const createModal = wrapper.getComponent(Modal);

    try {
      await flushPromises();
      const add = wrapper.findAll('button').find((item) => item.text() === '添加账号')!;
      await add.trigger('click');
      await flushPromises();
      const dialog = new DOMWrapper(document.querySelector('[role="dialog"]')!);
      await inputFor(dialog, 'Access Key').setValue('fixture-access-only');
      await inputFor(dialog, 'Secret Key').setValue('fixture-secret-only');
      await dialog.get('.ant-modal-close').trigger('click');
      await flushPromises();
      expect(createModal.props('open')).toBe(false);
      await add.trigger('click');
      await flushPromises();
      const reopened = new DOMWrapper(document.querySelector('[role="dialog"]')!);
      expect(inputFor(reopened, 'Access Key').element.value).toBe('');
      expect(inputFor(reopened, 'Secret Key').element.value).toBe('');
      expect(createAccount).not.toHaveBeenCalled();
      expect(fetch).not.toHaveBeenCalled();
    } finally {
      wrapper.unmount();
      vi.unstubAllGlobals();
    }
  });
});
