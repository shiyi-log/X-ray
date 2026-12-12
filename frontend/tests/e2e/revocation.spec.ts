import { expect, test } from '@playwright/test';

import { completePartialRevocation, deleteIssuedSubscription, screenshotPath } from './helpers';

test('一次性交付在关闭后从 DOM 清除', async ({ page }) => {
  await page.goto('/subscriptions');
  const row = page.getByRole('row').filter({ hasText: 'e2e-new-device' });
  await row.getByRole('button', { name: '签发 Token' }).click();
  const dialog = page.getByRole('dialog', { name: '一次性交付' });
  await expect(dialog).toBeVisible();
  const token = (await dialog.locator('code').first().textContent()) || '';
  expect(token).toHaveLength(43);
  expect(await page.evaluate(() => Object.values(localStorage))).not.toContain(token);
  expect(await page.evaluate(() => Object.values(sessionStorage))).not.toContain(token);
  await dialog.getByRole('button', { name: '我已安全保存并关闭' }).click();
  await expect(dialog).toHaveCount(0);
  await expect(page.getByText(token, { exact: true })).toHaveCount(0);
  await page.screenshot({ path: screenshotPath('desktop-subscriptions.png'), fullPage: true });
});

test('单个 Token 可独立撤销并保留在 Token 历史中', async ({ page }) => {
  await page.goto('/subscriptions');
  const subscription = page.getByRole('row').filter({ hasText: 'e2e-new-device' });
  await subscription.getByRole('button', { name: 'e2e-new-device的更多操作' }).click();
  await page.getByRole('menuitem', { name: 'Token 历史', exact: true }).click();
  const history = page.locator('.ant-table-expanded-row').filter({ hasText: 'Token 历史' });
  const token = history.getByRole('row').filter({ hasText: 'Token #1' });
  await expect(token).toBeVisible();
  const revokeResponse = page.waitForResponse((response) =>
    response.url().includes('/tokens/') && response.url().endsWith('/revoke/') && response.request().method() === 'POST',
  );
  await token.getByRole('button', { name: '撤销此 Token' }).click();
  const dialog = page.getByRole('dialog', { name: '撤销 Token' });
  await expect(dialog).toBeVisible();
  await dialog.getByLabel('确认文本').fill('确认撤销令牌');
  await dialog.getByRole('button', { name: '提交操作' }).click();
  const response = await revokeResponse;
  expect(response.status()).toBe(200);
  expect((await response.json()).status).toBe('REVOKED');
  await expect(token.getByText('已撤销')).toBeVisible();
});

test('订阅直接删除后可查看清理进度，部分完成时不宣称全部凭据失效', async ({ page }) => {
  await page.goto('/subscriptions');
  const operationId = await deleteIssuedSubscription(page, 'e2e-revocation-device');
  completePartialRevocation(operationId);
  await page.reload();
  await expect(page.getByText('链接已撤销', { exact: true })).toBeVisible();
  await expect(page.getByText('节点访问撤销未确认', { exact: true })).toBeVisible();
  await expect(page.getByText('全部旧凭据已失效', { exact: true })).toHaveCount(0);
  await page.screenshot({ path: screenshotPath('desktop-partial-revocation.png'), fullPage: true });
});
