import type { CloudAccount } from '@/api/resources';

export function templateAccountIssue(account?: CloudAccount) {
  if (!account) return '云账号不存在';
  if (!account.external_account_id || !account.credential_version) return '云账号未验证';
  if (!account.enabled) return '云账号已停用';
  return '';
}
