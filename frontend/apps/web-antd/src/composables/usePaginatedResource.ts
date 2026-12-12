import { computed, onMounted, onScopeDispose, shallowRef } from 'vue';

import type { Page } from '@/api/resources';

export function usePaginatedResource<T extends Page<unknown>>(
  loader: (page: number, pageSize: number) => Promise<T>,
) {
  const data = shallowRef<T | null>(null);
  const loading = shallowRef(true);
  const error = shallowRef('');
  const current = shallowRef(1);
  const pageSize = shallowRef(25);
  let requestId = 0;

  async function reload() {
    const id = ++requestId;
    loading.value = true;
    error.value = '';
    try {
      while (id === requestId) {
        const result = await loader(current.value, pageSize.value);
        if (id !== requestId) return;
        // 列表可能在刷新期间缩短，仅向前回退，直到当前页有效。
        const last = Math.max(1, Math.ceil(result.total / pageSize.value));
        if (current.value > last) {
          current.value = last;
          continue;
        }
        data.value = result;
        break;
      }
    } catch (caught) {
      if (id === requestId) {
        error.value = caught instanceof Error ? caught.message : '数据加载失败';
      }
    } finally {
      if (id === requestId) loading.value = false;
    }
  }

  function reset() {
    current.value = 1;
    return reload();
  }

  const pagination = computed(() => ({
    current: current.value,
    pageSize: pageSize.value,
    total: data.value?.total ?? 0,
    showSizeChanger: true,
    pageSizeOptions: ['10', '25', '50', '100'],
    showTotal: (total: number) => `共 ${total} 条`,
    onChange(page: number, size: number) {
      current.value = size === pageSize.value ? page : 1;
      pageSize.value = size;
      return reload();
    },
  }));

  onMounted(() => void reload());
  onScopeDispose(() => { requestId++; });
  return { data, loading, error, reload, reset, pagination };
}
