import { flushPromises, mount } from '@vue/test-utils';
import { onTestFinished } from 'vitest';

import type { Page } from '@/api/resources';
import { usePaginatedResource } from './usePaginatedResource';

function setup(loader: (page: number, size: number) => Promise<Page<number>>) {
  let state!: ReturnType<typeof usePaginatedResource<Page<number>>>;
  const wrapper = mount({
    setup() {
      state = usePaginatedResource(loader);
      return () => null;
    },
  });
  onTestFinished(() => wrapper.unmount());
  return state;
}

describe('服务端分页', () => {
  it('更改每页数量和重置筛选都从第一页开始，刷新保留当前页', async () => {
    const load = vi.fn(async (page: number, size: number) => ({
      page, page_size: size, total: 101, items: [(page - 1) * size + 1],
    }));
    const { pagination, reset, reload, data } = setup(load);
    await flushPromises();
    expect(pagination.value).toMatchObject({
      current: 1, total: 101, pageSize: 25, showSizeChanger: true,
      pageSizeOptions: ['10', '25', '50', '100'],
    });
    await pagination.value.onChange(3, 25);
    await pagination.value.onChange(2, 100);
    expect(pagination.value.current).toBe(1);
    await pagination.value.onChange(2, 100);
    await reload();
    expect(data.value?.items).toEqual([101]);
    await reset();
    expect(data.value?.items).toEqual([1]);
    expect(load.mock.calls).toEqual([[1, 25], [3, 25], [1, 100], [2, 100], [2, 100], [1, 100]]);
  });

  it('总数减少时补读最后有效页，清空后保持第一页', async () => {
    let total = 101;
    const load = vi.fn(async (page: number, size: number) => ({
      page, page_size: size, total, items: (page - 1) * size < total ? [page] : [],
    }));
    const { pagination, reload, data } = setup(load);
    await flushPromises();
    await pagination.value.onChange(5, 25);
    total = 27;
    await reload();
    expect(data.value?.items).toEqual([2]);
    expect(pagination.value.current).toBe(2);
    total = 0;
    await reload();
    expect(pagination.value).toMatchObject({ current: 1, total: 0 });
    expect(data.value?.items).toEqual([]);
  });

  it('旧请求晚到时不能覆盖新页、重置错误或提前结束加载', async () => {
    let finishFirst!: (value: Page<number>) => void;
    let failSecond!: (reason: Error) => void;
    const load = vi.fn(async (page: number) => ({ page, page_size: 25, total: 101, items: [page] }))
      .mockImplementationOnce(() => new Promise(resolve => { finishFirst = resolve; }))
      .mockImplementationOnce(() => new Promise((_, reject) => { failSecond = reject; }));
    const { pagination, loading, error, data, reload } = setup(load);
    const second = pagination.value.onChange(2, 25);
    finishFirst({ page: 1, page_size: 25, total: 1, items: [1] });
    await flushPromises();
    expect(loading.value).toBe(true);
    expect(data.value).toBeNull();
    await pagination.value.onChange(3, 25);
    failSecond(new Error('过期请求异常'));
    await second;
    expect(error.value).toBe('');
    expect(data.value?.items).toEqual([3]);
    load.mockRejectedValueOnce(new Error('当前页异常'));
    await reload();
    expect(error.value).toBe('当前页异常');
    await reload();
    expect(error.value).toBe('');
    expect(load).toHaveBeenLastCalledWith(3, 25);
  });
});
