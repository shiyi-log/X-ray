import { DOMWrapper, flushPromises, mount } from '@vue/test-utils';
import { createPinia } from 'pinia';

import { resetCsrfToken } from '@/api/request';
import SubscriptionEditor from './SubscriptionEditor.vue';

const collection = '/api/v1/subscriptions/';
const delivery = {
  subscription_id: 'subscription', token: 'fixture-token',
  url: 'https://example.test/s/fixture', display_once: true, published_revision: 1,
};

function response(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status, headers: { 'Content-Type': 'application/json' },
  });
}

function requestsFixture({ firstError = '', subscriptionId }: { firstError?: string; subscriptionId?: string } = {}) {
  const writes: { path: string; method: string; body: unknown; idempotencyKey: string | null }[] = [];
  let creationAttempts = 0;
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = String(input);
    const method = init?.method || 'GET';
    if (path.endsWith('/csrf')) return response({ csrf_token: 'fixture-csrf' });
    if (path.endsWith('/session')) return response({
      authenticated: true, mfa_required: false, mfa_enabled: false,
      admin: { username: 'fixture-admin' }, expires_at: '2035-11-15T12:00:00Z', recent_auth_until: null,
    });
    if (method === 'GET') {
      return response({ id: subscriptionId, profile: { id: 'profile', name: 'existing' }, assignments: [], revisions: [] });
    }
    writes.push({
      path, method, body: JSON.parse(String(init?.body)),
      idempotencyKey: new Headers(init?.headers).get('Idempotency-Key'),
    });
    if (path === collection) {
      creationAttempts += 1;
      if (firstError && creationAttempts === 1) {
        return response({ code: firstError, message: 'fixture-creation-error' }, 403);
      }
      return response(delivery, 201);
    }
    return response({ id: 'profile', name: 'phone', status: 'ACTIVE', publishing_frozen: false });
  }));
  return writes;
}

async function openEditor(subscriptionId?: string) {
  const wrapper = mount(SubscriptionEditor, {
    props: { open: false, subscriptionId }, attachTo: document.body,
    global: { plugins: [createPinia()], stubs: { transition: false, 'transition-group': false } },
  });
  await wrapper.setProps({ open: true });
  await flushPromises();
  const dialog = new DOMWrapper(document.querySelector('[role="dialog"]')!);
  return { wrapper, dialog };
}

async function submit(dialog: DOMWrapper<Element>) {
  await dialog.get('form').trigger('submit');
  await flushPromises();
}

describe('subscription editor', () => {
  beforeEach(() => resetCsrfToken());
  afterEach(() => vi.unstubAllGlobals());

  it('creates and publishes with a single name-only request before delivering the link', async () => {
    const writes = requestsFixture();
    const { wrapper, dialog } = await openEditor();
    try {
      expect(dialog.get('button[type="submit"]').text()).toBe('创建并发布');
      await dialog.get('input').setValue('  phone  ');
      await submit(dialog);
      expect(writes).toEqual([
        { path: collection, method: 'POST', body: { name: 'phone' }, idempotencyKey: expect.any(String) },
      ]);
      expect(wrapper.emitted('delivery')).toEqual([[delivery]]);
      expect(wrapper.emitted('saved')).toHaveLength(1);
      expect(wrapper.emitted('close')).toHaveLength(1);
      expect(dialog.text()).not.toContain('套餐管理');
      expect(dialog.text()).not.toContain('节点协议');
      expect(localStorage.length).toBe(0);
      expect(sessionStorage.length).toBe(0);
    } finally { wrapper.unmount(); }
  });

  it('saves edits to an existing profile without creating a link or publishing again', async () => {
    const writes = requestsFixture({ subscriptionId: 'subscription' });
    const { wrapper, dialog } = await openEditor('subscription');
    try {
      expect(dialog.get('button[type="submit"]').text()).toBe('保存订阅');
      expect((dialog.get('input').element as HTMLInputElement).value).toBe('existing');
      await dialog.get('input').setValue('renamed');
      await submit(dialog);
      expect(writes).toEqual([
        { path: '/api/v1/access-profiles/profile/', method: 'PATCH', body: { name: 'renamed' }, idempotencyKey: expect.any(String) },
      ]);
      expect(wrapper.emitted('delivery')).toBeUndefined();
    } finally { wrapper.unmount(); }
  });

  it('shows a creation error without requesting a password and retries with the same key', async () => {
    const writes = requestsFixture({ firstError: 'STEP_UP_REQUIRED' });
    const { wrapper, dialog } = await openEditor();
    try {
      await dialog.get('input').setValue('phone');
      await submit(dialog);
      expect(document.querySelector('[aria-label="当前管理员密码"]')).toBeNull();
      expect(dialog.text()).toContain('fixture-creation-error');
      expect((dialog.get('input').element as HTMLInputElement).value).toBe('phone');
      expect(wrapper.emitted('delivery')).toBeUndefined();
      expect(writes).toHaveLength(1);
      expect(wrapper.emitted('saved')).toBeUndefined();
      await submit(dialog);
      expect(writes).toHaveLength(2);
      expect(writes[1]).toEqual(writes[0]);
      expect(wrapper.emitted('delivery')).toEqual([[delivery]]);
      expect(wrapper.emitted('saved')).toHaveLength(1);
      expect(localStorage.length).toBe(0);
      expect(sessionStorage.length).toBe(0);
    } finally { wrapper.unmount(); }
  });

  it('does not open identity verification for an unrelated forbidden response', async () => {
    requestsFixture({ firstError: 'POLICY_DENIED' });
    const { wrapper, dialog } = await openEditor();
    try {
      await dialog.get('input').setValue('phone');
      await submit(dialog);
      expect(dialog.text()).toContain('fixture-creation-error');
      expect(document.querySelector('[aria-label="当前管理员密码"]')).toBeNull();
      expect(wrapper.emitted('delivery')).toBeUndefined();
    } finally { wrapper.unmount(); }
  });
});
