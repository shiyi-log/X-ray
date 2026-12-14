import { onActivated, onDeactivated, onMounted, onScopeDispose, watch } from 'vue';

// 首次加载交给页面。只在可见时更新快照，前台操作开始后丢弃迟到的结果。
export function useVisibleRefresh<T>(
  load: (signal: AbortSignal) => Promise<T>,
  apply: (value: T) => void,
  paused: () => boolean,
  { refreshOnActivate = true } = {},
) {
  let active = true;
  let timer: ReturnType<typeof setInterval> | undefined;
  let pending: AbortController | undefined;

  async function refresh() {
    if (pending || paused() || !active || document.visibilityState !== 'visible') return;
    const request = new AbortController();
    pending = request;
    try {
      const result = await load(request.signal);
      if (!request.signal.aborted) apply(result);
    } catch {
      // 自动刷新失败时保留上次快照，下一周期再试。
      request.abort();
    } finally {
      if (pending === request) pending = undefined;
    }
  }

  function invalidate() {
    pending?.abort();
    pending = undefined;
  }

  function stop() {
    invalidate();
    clearInterval(timer);
    timer = undefined;
  }

  function sync(immediate = true) {
    if (!active || document.visibilityState !== 'visible') return stop();
    if (timer !== undefined) return;
    timer = setInterval(refresh, 30_000);
    if (immediate) void refresh();
  }

  const visibilityChanged = () => sync();
  watch(paused, (busy) => { if (busy) invalidate(); }, { flush: 'sync' });
  onMounted(() => {
    document.addEventListener('visibilitychange', visibilityChanged);
    sync(false);
  });
  onActivated(() => {
    active = true;
    sync(refreshOnActivate);
  });
  onDeactivated(() => {
    active = false;
    stop();
  });
  onScopeDispose(() => {
    document.removeEventListener('visibilitychange', visibilityChanged);
    stop();
  });
}
