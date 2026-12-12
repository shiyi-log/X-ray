import { computed, reactive, shallowRef, watch, type Ref } from 'vue';

import { regionLabel, resourcesApi, type Capability } from '@/api/resources';

type Allocation = { region: string; available: number };
type Status = Capability['status'] | 'UNKNOWN' | 'FAILED';
const reasons: Record<Status, string> = {
  SUPPORTED: '',
  UNSUPPORTED: '云厂商不支持',
  UNVERIFIED: '能力未验证',
  UNKNOWN: '能力未登记',
  FAILED: '暂时无法确认',
};

export function useCreationRegions(accountId: () => string, allocations: Ref<Allocation[]>) {
  const statuses = reactive(new Map<string, Status>());
  const loadingRegions = shallowRef(false);
  const failedRegions = computed(() => allocations.value
    .filter(({ region }) => statuses.get(region) === 'FAILED')
    .map(({ region }) => region));
  const regionOptions = computed(() => allocations.value.map(({ region, available }) => {
    const status = statuses.get(region);
    const reason = status ? reasons[status] || (available < 1 ? '额度已用完' : '') : '查询中';
    return {
      label: `${regionLabel(region)}（${reason || `可用 ${available}`}）`,
      value: region,
      disabled: Boolean(reason),
      reason,
    };
  }));

  let controller: AbortController | undefined;

  async function load(id: string, regions: string[], signal: AbortSignal) {
    loadingRegions.value = true;
    for (const region of regions) statuses.delete(region);
    // 共用待查询列表，单区失败不拦截其他地区的结果。
    async function worker() {
      while (!signal.aborted) {
        const region = regions.shift();
        if (!region) return;
        try {
          const { items } = await resourcesApi.capabilities(id, region, signal);
          if (signal.aborted) return;
          const create = items.find((item) =>
            item.name === 'create_instance' && item.regions.includes(region),
          );
          statuses.set(region, create?.status ?? 'UNKNOWN');
        } catch {
          if (!signal.aborted) statuses.set(region, 'FAILED');
        }
      }
    }
    await Promise.all(Array.from({ length: Math.min(regions.length, 4) }, worker));
    if (!signal.aborted) loadingRegions.value = false;
  }

  watch(accountId, (id, _, onCleanup) => {
    statuses.clear();
    loadingRegions.value = false;
    if (!id) return;
    const current = new AbortController();
    controller = current;
    onCleanup(() => current.abort());
    void load(id, allocations.value.map(({ region }) => region), current.signal);
  }, { flush: 'sync' });

  function retryRegions() {
    if (loadingRegions.value || !controller || controller.signal.aborted) return;
    void load(accountId(), [...failedRegions.value], controller.signal);
  }

  return { regionOptions, loadingRegions, failedRegions, retryRegions };
}
