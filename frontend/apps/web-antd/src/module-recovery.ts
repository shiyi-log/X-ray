import { version } from '../package.json';

const reloadKey = `xray:module-reload:${version}`;
const moduleLoadError = /^(?:Failed to fetch dynamically imported module|error loading dynamically imported module|Importing a module script failed|Failed to load module script:.*text\/html)/i;

export function recoverStaleModule(error: unknown) {
  if (!(error instanceof Error) || !moduleLoadError.test(error.message) || navigator.onLine === false) {
    return false;
  }

  // 同一标签页的同一版本只允许重载一次，不保留报错内容或页面地址。
  try {
    if (sessionStorage.getItem(reloadKey)) return false;
    sessionStorage.setItem(reloadKey, '1');
  } catch {
    return false;
  }
  window.location.reload();
  return true;
}

export function handlePreloadError(event: VitePreloadErrorEvent) {
  if (recoverStaleModule(event.payload)) event.preventDefault();
}
