import { onActivated, onDeactivated, shallowRef, watch, type Ref } from 'vue';

export function useRefreshOnReturn(loading: Readonly<Ref<boolean>>, reload: () => Promise<void>) {
  let left = false;
  const pending = shallowRef(false);

  onDeactivated(() => {
    left = true;
    pending.value = false;
  });
  onActivated(() => {
    // 首次进入由资源自身加载，快速切回时合并为一次补刷。
    if (!left) return;
    left = false;
    pending.value = true;
  });

  watch([loading, pending], ([busy, shouldRefresh]) => {
    if (busy || !shouldRefresh) return;
    pending.value = false;
    void reload();
  });
}
