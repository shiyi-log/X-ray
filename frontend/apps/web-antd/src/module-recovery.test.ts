import { handlePreloadError, recoverStaleModule } from './module-recovery';

function preloadError(payload: Error) {
  return Object.assign(new Event('vite:preloadError', { cancelable: true }), { payload });
}

const stale = new TypeError('Failed to fetch dynamically imported module: /js/old.js');

describe('升级后的动态模块加载恢复', () => {
  it('首次加载旧脚本失败只刷新当前页一次，跨事件和重载均生效', async () => {
    const reload = vi.spyOn(window.location, 'reload').mockImplementation(() => {});
    const current = window.location.href;
    const event = preloadError(stale);
    handlePreloadError(event);
    expect(event.defaultPrevented).toBe(true);
    expect(window.location.href).toBe(current);
    expect(sessionStorage.length).toBe(1);
    expect(sessionStorage.getItem(sessionStorage.key(0)!)).toBe('1');
    expect(localStorage.length).toBe(0);
    recoverStaleModule(stale);
    vi.resetModules();
    const next = await import('./module-recovery');
    const second = preloadError(stale);
    next.handlePreloadError(second);
    expect(second.defaultPrevented).toBe(false);
    expect(reload).toHaveBeenCalledExactlyOnceWith();
  });

  it.each([
    'error loading dynamically imported module: /js/old.js',
    'Importing a module script failed.',
    'Failed to load module script: Expected a JavaScript module script but the server responded with a MIME type of "text/html".',
  ])('路由懒加载失败也可恢复 %s', (message) => {
    const reload = vi.spyOn(window.location, 'reload').mockImplementation(() => {});
    recoverStaleModule(new TypeError(message));
    expect(reload).toHaveBeenCalledOnce();
  });

  it('保留普通请求和模块内部异常，不刷新页面', () => {
    const reload = vi.spyOn(window.location, 'reload').mockImplementation(() => {});
    const event = preloadError(new Error('初始化失败'));
    handlePreloadError(event);
    recoverStaleModule(new TypeError('Failed to fetch'));
    recoverStaleModule(new SyntaxError('Unexpected token'));
    expect(event.defaultPrevented).toBe(false);
    expect(reload).not.toHaveBeenCalled();
    expect(sessionStorage.length).toBe(0);
  });

  it('离线时不消耗重载机会', () => {
    const reload = vi.spyOn(window.location, 'reload').mockImplementation(() => {});
    vi.spyOn(navigator, 'onLine', 'get').mockReturnValue(false);
    recoverStaleModule(stale);
    expect(reload).not.toHaveBeenCalled();
    expect(sessionStorage.length).toBe(0);
  });

  it('没有可持久化的重试标记时保留错误，避免循环刷新', () => {
    const reload = vi.spyOn(window.location, 'reload').mockImplementation(() => {});
    vi.spyOn(sessionStorage, 'setItem').mockImplementation(() => { throw new Error('不可用'); });
    const event = preloadError(stale);
    handlePreloadError(event);
    expect(event.defaultPrevented).toBe(false);
    expect(reload).not.toHaveBeenCalled();
  });
});
