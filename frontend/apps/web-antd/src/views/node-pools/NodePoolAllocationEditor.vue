<script setup lang="ts">
import { computed, ref, shallowRef, useId, watch } from 'vue';
import { Alert, Button, InputNumber, Modal, Select } from 'ant-design-vue';

import { regionLabel, resourcesApi, SUPPORTED_REGIONS, type NodePool, type NodePoolAllocation } from '@/api/resources';

const props = defineProps<{ open: boolean; pool: NodePool | null; templateRegions?: string[] }>();
const emit = defineEmits<{
  'update:open': [value: boolean];
  saved: [pool: NodePool];
}>();

type DraftAllocation = Omit<NodePoolAllocation, 'quota'> & { quota: number | undefined };

const formId = useId();
const originalPoolId = ref<string>();
const original = shallowRef(new Map<string, NodePoolAllocation>());
const draft = ref<DraftAllocation[]>([]);
const visibleRegions = ref(new Set<string>());
const supported = new Set<string>(SUPPORTED_REGIONS);
const saving = ref(false);
const error = ref('');

const rows = computed(() => draft.value.filter(({ region }) => visibleRegions.value.has(region)));
const availableRegions = computed(() =>
  [...new Set([...SUPPORTED_REGIONS, ...original.value.keys()])]
    .filter((region) => !visibleRegions.value.has(region))
    .map((region) => ({ label: regionLabel(region), value: region })),
);
const changedRegions = computed(() => {
  const quantities = new Map(draft.value.map(({ region, quota }) => [region, quota]));
  return [...new Set([...original.value.keys(), ...quantities.keys()])]
    .filter((region) => original.value.get(region)?.quota !== quantities.get(region));
});
const reducesBelowUsage = computed(() => rows.value.some(({ region, quota, used }) =>
  quota !== undefined && quota < (used ?? 0) && quota !== original.value.get(region)?.quota));

function poolAllocations(pool: NodePool | null): readonly NodePoolAllocation[] {
  if (!pool) return [];
  if (pool.allocations?.length) return pool.allocations;
  return [{ region: pool.region, quota: pool.quota, used: pool.used }];
}

watch(() => props.open, (open) => {
  if (!open) return;
  const configured = poolAllocations(props.pool);
  originalPoolId.value = props.pool?.id;
  original.value = new Map(configured.map((item) => [item.region, { ...item }]));
  draft.value = configured.map((item) => ({ ...item }));
  visibleRegions.value = new Set(configured
    .filter(({ region, quota, used }) =>
      configured.length === 1 || quota > 0 || (used ?? 0) > 0
      || !supported.has(region) || props.templateRegions?.includes(region))
    .map(({ region }) => region));
  error.value = '';
}, { immediate: true });

function addRegion(region: unknown) {
  if (saving.value || typeof region !== 'string' || visibleRegions.value.has(region)) return;
  if (!availableRegions.value.some((item) => item.value === region)) return;
  const existing = original.value.get(region);
  if (!draft.value.some((item) => item.region === region)) {
    draft.value.push(existing ? { ...existing } : { region, quota: 1 });
  }
  visibleRegions.value.add(region);
}

function canRemove(allocation: DraftAllocation) {
  return (allocation.used ?? 0) === 0 && (draft.value.length > 1 || !originalPoolId.value);
}

function removeRegion(allocation: DraftAllocation) {
  if (saving.value || !canRemove(allocation)) return;
  draft.value = draft.value.filter(({ region }) => region !== allocation.region);
  visibleRegions.value.delete(allocation.region);
}

async function save() {
  if (saving.value || !changedRegions.value.length || !draft.value.length) return;
  const desired = new Map<string, number>();
  for (const { region, quota } of draft.value) {
    if (quota === undefined || !Number.isSafeInteger(quota) || quota < 0) {
      error.value = '目标台数必须是非负整数。';
      return;
    }
    desired.set(region, quota);
  }

  const changed = changedRegions.value;
  saving.value = true;
  error.value = '';
  try {
    const { items, allocation_write_guard: guarded } = await resourcesApi.nodePools();
    const latest = items[0] ?? null;
    const current = new Map(poolAllocations(latest).map((item) => [item.region, item]));
    if (latest?.id !== originalPoolId.value || changed.some((region) => {
      const previous = original.value.get(region);
      const actual = current.get(region);
      return actual?.quota !== previous?.quota || (actual?.used ?? 0) !== (previous?.used ?? 0);
    })) {
      error.value = '本次修改的地区配置或占用台数已变化，请关闭窗口后重新设置。';
      return;
    }

    const merged = new Map([...current].map(([region, { quota }]) => [region, quota]));
    for (const region of changed) {
      const quota = desired.get(region);
      if (quota === undefined) merged.delete(region);
      else merged.set(region, quota);
    }
    if (!merged.size) {
      error.value = '至少保留一个地区。';
      return;
    }

    const allocations = [...merged].map(([region, quota]) => ({ region, quota }));
    const expectedAllocations = [...current.values()]
      .map(({ region, quota, used = 0 }) => ({ region, quota, used }));
    const saved = latest
      ? await resourcesApi.updateNodePool(latest.id, {
          allocations,
          ...(guarded === true && { expected_allocations: expectedAllocations }),
        })
      : await resourcesApi.createNodePool({
          allocations,
          ...(guarded === true && { create_only: true }),
        });
    emit('saved', saved);
    emit('update:open', false);
  } catch (caught) {
    error.value = caught instanceof Error ? caught.message : '目标台数保存失败，请重试。';
  } finally {
    saving.value = false;
  }
}
</script>

<template>
  <Modal
    :open="props.open"
    title="设置台数"
    :width="560"
    :body-style="{ maxHeight: 'calc(100dvh - 220px)', overflowY: 'auto' }"
    :closable="!saving"
    :mask-closable="!saving"
    :keyboard="!saving"
    @cancel="!saving && emit('update:open', false)"
  >
    <form :id="formId" class="space-y-3" @submit.prevent="save">
      <p v-if="!rows.length" class="text-sm text-muted-foreground">添加地区后填写目标台数。</p>
      <div v-for="allocation in rows" :key="allocation.region" class="allocation-row">
        <div>
          <p class="font-medium">{{ regionLabel(allocation.region) }}{{ supported.has(allocation.region) ? '' : '（历史地区）' }}</p>
          <p v-if="allocation.used" class="text-xs text-muted-foreground">已占用 {{ allocation.used }} 台</p>
        </div>
        <InputNumber
          :value="allocation.quota"
          :min="0"
          :precision="0"
          :disabled="saving"
          class="w-full"
          :aria-label="`${allocation.region}目标台数`"
          @update:value="(value) => (allocation.quota = typeof value === 'number' ? value : undefined)"
        />
        <Button
          type="text"
          :disabled="saving || !canRemove(allocation)"
          :aria-label="`移除地区 ${regionLabel(allocation.region)}`"
          @click="removeRegion(allocation)"
        >
          移除
        </Button>
      </div>
      <label v-if="availableRegions.length" :for="`${formId}-region`" class="sr-only">添加地区</label>
      <Select
        v-if="availableRegions.length"
        :id="`${formId}-region`"
        :value="[]"
        :options="availableRegions"
        :disabled="saving"
        class="w-full"
        placeholder="添加地区"
        aria-label="添加地区"
        show-search
        option-filter-prop="label"
        @change="addRegion"
      />
      <Alert
        v-if="reducesBelowUsage"
        type="warning"
        message="目标低于当前占用台数。启用数量对齐时，符合条件的服务器可能被缩容。"
        show-icon
      />
      <Alert v-if="error" :message="error" type="error" show-icon />
    </form>
    <template #footer>
      <Button :disabled="saving" @click="emit('update:open', false)">取消</Button>
      <Button type="primary" html-type="submit" :form="formId" :loading="saving" :disabled="!changedRegions.length || !draft.length">
        保存
      </Button>
    </template>
  </Modal>
</template>

<style scoped>
.allocation-row {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 5.5rem auto;
  align-items: center;
  gap: 8px;
  padding-bottom: 12px;
  border-bottom: 1px solid hsl(var(--border));
}
</style>
