import { createHmac } from 'node:crypto';
import { execFileSync } from 'node:child_process';
import path from 'node:path';

import { expect, type Page } from '@playwright/test';

import { acceptanceRoot, testEnvironment } from '../../playwright.config';

const base32Alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ234567';

function decodeBase32(value: string) {
  let bits = '';
  for (const character of value.replace(/=+$/, '').toUpperCase()) {
    bits += base32Alphabet.indexOf(character).toString(2).padStart(5, '0');
  }
  const bytes: number[] = [];
  for (let index = 0; index + 8 <= bits.length; index += 8) {
    bytes.push(Number.parseInt(bits.slice(index, index + 8), 2));
  }
  return Buffer.from(bytes);
}

export function currentTotp(secret = 'JBSWY3DPEHPK3PXP') {
  const counter = Math.floor(Date.now() / 1000 / 30);
  const buffer = Buffer.alloc(8);
  buffer.writeBigUInt64BE(BigInt(counter));
  const digest = createHmac('sha1', decodeBase32(secret)).update(buffer).digest();
  const offset = digest[digest.length - 1]! & 0x0f;
  const binary =
    ((digest[offset]! & 0x7f) << 24) |
    ((digest[offset + 1]! & 0xff) << 16) |
    ((digest[offset + 2]! & 0xff) << 8) |
    (digest[offset + 3]! & 0xff);
  return String(binary % 1_000_000).padStart(6, '0');
}

export async function deleteIssuedSubscription(page: Page, name: string) {
  const row = page.getByRole('row').filter({ hasText: name });
  const deletion = page.waitForResponse((response) =>
    response.request().method() === 'DELETE' &&
    /^\/api\/v1\/subscriptions\/[0-9a-f-]+\/$/.test(new URL(response.url()).pathname),
  );
  await row.getByRole('button', { name: `删除订阅${name}`, exact: true }).click();
  await expect(page.getByRole('dialog')).toHaveCount(0);
  const response = await deletion;
  expect(response.status()).toBe(202);
  const { operation_id: operationId, link_revoked: linkRevoked } = await response.json();
  expect(linkRevoked).toBe(true);
  expect(operationId).toMatch(/^[0-9a-f-]{36}$/);
  await expect(page.getByText(/^共 \d+ 条记录$|^暂无订阅，可创建第一个订阅$/)).toBeVisible();
  await expect(row).toHaveCount(0);
  const details = page.getByRole('link', { name: '查看清理进度', exact: true });
  await expect(details).toHaveAttribute('href', `/operations/${operationId}`);
  await details.click();
  await expect(page).toHaveURL(`/operations/${operationId}`);
  return operationId;
}

export function completePartialRevocation(operationId: string) {
  const python = path.resolve(import.meta.dirname, '../../../backend/.venv/bin/python');
  const manage = path.resolve(import.meta.dirname, '../../../backend/manage.py');
  execFileSync(
    python,
    [manage, 'complete_e2e_revocation', '--operation-id', operationId],
    { cwd: path.resolve(import.meta.dirname, '../../..'), env: testEnvironment, stdio: 'inherit' },
  );
}

export function screenshotPath(name: string) {
  return path.join(acceptanceRoot, 'screenshots', name);
}

export function tracePath(name: string) {
  return path.join(acceptanceRoot, name);
}

export function sanitizeTraceArchive(target: string) {
  const sanitizer = path.resolve(import.meta.dirname, '../../../scripts/sanitize-playwright-trace.py');
  execFileSync('python3', [sanitizer, target], { stdio: 'ignore' });
}

export function traceContainsSecret(target: string, secret: string) {
  const script = [
    'import sys, zipfile',
    'needle = sys.stdin.buffer.read()',
    'with zipfile.ZipFile(sys.argv[1]) as archive:',
    '    found = any(needle in archive.read(name) for name in archive.namelist())',
    "sys.stdout.write('1' if found else '0')",
  ].join('\n');
  const result = execFileSync('python3', ['-c', script, target], {
    input: Buffer.from(secret),
  });
  return result.equals(Buffer.from('1'));
}
