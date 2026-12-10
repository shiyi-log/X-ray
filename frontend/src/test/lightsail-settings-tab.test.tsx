import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { useState } from 'react';

import LightsailSettingsTab from '@/pages/settings/LightsailSettingsTab';
import { AllSetting } from '@/models/setting';
import { renderWithProviders } from './test-utils';
import { HttpUtil, Msg } from '@/utils';

const boundAccountId = '123456789012';
const boundProfileName = 'panel-node-pool';
const emptyRegion = {
  total: 0,
  ready: 0,
  pending: 0,
  unavailable: 0,
  unmanaged: 0,
  unverified: 0,
  missing: 0,
  createCount: 0,
  deleteCandidates: [],
  blockReasons: [],
  instances: [],
};

function ProfileDraft({
  initialSettings,
  updateSetting,
}: {
  initialSettings: AllSetting;
  updateSetting: (patch: Partial<AllSetting>) => void;
}) {
  const [settings, setSettings] = useState(initialSettings);
  return (
    <LightsailSettingsTab
      allSetting={settings}
      canPreview={false}
      updateSetting={(patch) => {
        updateSetting(patch);
        setSettings((current) => new AllSetting({ ...current, ...patch }));
      }}
    />
  );
}

beforeEach(() => {
  vi.spyOn(HttpUtil, 'post')
    .mockReset()
    .mockResolvedValue({ success: true, obj: {} } as never);
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe('Lightsail settings tab', () => {
  it('shows saved regional inventory, zero targets, retired regions and shrink impact', async () => {
    const get = vi.spyOn(HttpUtil, 'get').mockResolvedValue(
      new Msg(true, '', {
        profileName: boundProfileName,
        accountId: boundAccountId,
        regions: [
          {
            ...emptyRegion,
            region: 'us-east-1',
            targetCount: 0,
            total: 3,
            ready: 1,
            unavailable: 1,
            unmanaged: 1,
            deleteCandidates: [
              { name: 'managed-ready', nodeId: 42, affectedClients: 5, sharedClients: 2 },
            ],
            instances: [
              { name: 'managed-ready', state: 'running', classification: 'ready', nodeId: 42 },
              {
                name: 'managed-stopped',
                state: 'stopped',
                classification: 'unavailable',
                nodeId: 43,
              },
              { name: 'manual-instance', state: 'running', classification: 'unmanaged' },
            ],
          },
          { ...emptyRegion, region: 'us-west-2', targetCount: null },
          {
            ...emptyRegion,
            region: 'eu-west-2',
            targetCount: 1,
            blockReasons: ['inventory_unavailable'],
          },
        ],
      }),
    );
    const updateSetting = vi.fn();
    renderWithProviders(
      <LightsailSettingsTab
        allSetting={
          new AllSetting({
            lightsailProfileName: boundProfileName,
            lightsailAccountId: boundAccountId,
          })
        }
        updateSetting={updateSetting}
        canPreview
      />,
    );

    fireEvent.click(screen.getByRole('button', { name: 'Refresh inventory preview' }));

    const overview = await screen.findByRole('region', { name: 'Regional inventory' });
    const eastRow = within(overview).getByRole('row', { name: /us-east-1 0 / });
    expect(eastRow).toBeTruthy();
    expect(
      within(overview).getByRole('row', { name: /us-west-2 .*No configured target/ }),
    ).toBeTruthy();
    expect(
      within(overview).getByRole('row', { name: /eu-west-2 .*Inventory could not be read/ }),
    ).toBeTruthy();
    fireEvent.click(within(eastRow).getByRole('button', { name: /expand row/i }));
    expect(screen.getByText('manual-instance')).toBeTruthy();
    expect(screen.getByText('managed-stopped')).toBeTruthy();
    expect(screen.getByText('managed-ready · 5 affected clients · 2 shared clients')).toBeTruthy();
    expect(get).toHaveBeenCalledWith('/panel/api/setting/lightsail/preview', undefined, {
      silent: true,
      signal: expect.any(AbortSignal),
    });
    expect(HttpUtil.post).not.toHaveBeenCalled();
    expect(updateSetting).not.toHaveBeenCalled();
  });

  it('invalidates the previous preview when settings have unsaved changes', async () => {
    const get = vi.spyOn(HttpUtil, 'get').mockResolvedValue(
      new Msg(true, '', {
        profileName: boundProfileName,
        accountId: boundAccountId,
        regions: [{ ...emptyRegion, region: 'us-east-1', targetCount: 2, createCount: 2 }],
      }),
    );
    const settings = new AllSetting({
      lightsailProfileName: boundProfileName,
      lightsailAccountId: boundAccountId,
    });
    const updateSetting = vi.fn();
    function SettingsHarness() {
      const [canPreview, setCanPreview] = useState(true);
      return (
        <>
          <button onClick={() => setCanPreview(false)}>Edit saved settings</button>
          <LightsailSettingsTab
            allSetting={settings}
            updateSetting={updateSetting}
            canPreview={canPreview}
          />
        </>
      );
    }
    renderWithProviders(<SettingsHarness />);
    fireEvent.click(screen.getByRole('button', { name: 'Refresh inventory preview' }));
    expect(await screen.findByRole('region', { name: 'Regional inventory' })).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: 'Edit saved settings' }));
    expect(screen.queryByRole('region', { name: 'Regional inventory' })).toBeNull();
    expect(screen.getByRole('button', { name: 'Refresh inventory preview' })).toHaveProperty(
      'disabled',
      true,
    );
    expect(get).toHaveBeenCalledTimes(1);
  });

  it('requires a saved account and hides raw errors from inventory reads', async () => {
    const get = vi
      .spyOn(HttpUtil, 'get')
      .mockResolvedValue(new Msg(false, 'Fake provider failure details'));
    function SettingsHarness() {
      const [accountId, setAccountId] = useState('');
      return (
        <>
          <button type="button" onClick={() => setAccountId(boundAccountId)}>
            Load saved account
          </button>
          <LightsailSettingsTab
            allSetting={
              new AllSetting({
                lightsailProfileName: boundProfileName,
                lightsailAccountId: accountId,
              })
            }
            updateSetting={vi.fn()}
            canPreview
          />
        </>
      );
    }
    renderWithProviders(<SettingsHarness />);

    expect(screen.getByRole('button', { name: 'Refresh inventory preview' })).toHaveProperty(
      'disabled',
      true,
    );
    expect(get).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: 'Load saved account' }));
    fireEvent.click(screen.getByRole('button', { name: 'Refresh inventory preview' }));
    expect(await screen.findByText(/Inventory could not be loaded/)).toBeTruthy();
    expect(screen.queryByText('Fake provider failure details')).toBeNull();
    expect(screen.queryByRole('region', { name: 'Regional inventory' })).toBeNull();
  });

  it('clears the saved binding and discards an old profile verification response', async () => {
    let completeVerification!: (value: Msg<{ accountId: string }>) => void;
    const verify = new Promise<Msg<{ accountId: string }>>((resolve) => {
      completeVerification = resolve;
    });
    const post = vi.spyOn(HttpUtil, 'post').mockReturnValueOnce(verify);
    const updateSetting = vi.fn();
    renderWithProviders(
      <ProfileDraft
        initialSettings={
          new AllSetting({
            lightsailProfileName: boundProfileName,
            lightsailAccountId: boundAccountId,
          })
        }
        updateSetting={updateSetting}
      />,
    );

    fireEvent.click(screen.getByRole('button', { name: /verify aws profile/i }));
    fireEvent.change(screen.getByPlaceholderText('default'), {
      target: { value: 'other-profile' },
    });
    await act(async () => completeVerification(new Msg(true, '', { accountId: boundAccountId })));

    expect(screen.queryByText(/123456789012/)).toBeNull();
    expect(updateSetting).toHaveBeenCalledExactlyOnceWith({
      lightsailProfileName: 'other-profile',
      lightsailAccountId: '',
    });
    expect(post).toHaveBeenCalledTimes(1);
  });

  it('adds a region target with an explicit plan after loading the AWS region catalog', async () => {
    vi.spyOn(HttpUtil, 'post')
      .mockResolvedValueOnce({
        success: true,
        msg: '',
        obj: { accountId: '123456789012' },
      } as never)
      .mockResolvedValueOnce({
        success: true,
        msg: '',
        obj: [{ name: 'us-east-1', displayName: 'Virginia' }],
      } as never)
      .mockResolvedValueOnce({
        success: true,
        msg: '',
        obj: ['us-east-1a', 'us-east-1b'],
      } as never)
      .mockResolvedValueOnce({
        success: true,
        msg: '',
        obj: {
          bundles: [{ id: 'small_3_0', name: 'Small', price: 12, active: true }],
          blueprints: [{ id: 'ubuntu_24_04', name: 'Ubuntu', version: '24.04', active: true }],
        },
      } as never);
    const updateSetting = vi.fn();
    const settings = new AllSetting({ lightsailProfileName: 'xray-prod' });
    renderWithProviders(
      <LightsailSettingsTab
        allSetting={settings}
        updateSetting={updateSetting}
        canPreview={false}
      />,
    );

    fireEvent.click(screen.getByRole('button', { name: /verify aws profile/i }));
    const addRegion = await screen.findByRole('button', { name: 'Add region' });
    await waitFor(() => expect((addRegion as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(addRegion as HTMLButtonElement);
    await waitFor(() =>
      expect(updateSetting).toHaveBeenCalledWith({
        lightsailRegionTargets:
          '[{"region":"us-east-1","availabilityZone":"us-east-1a","bundleId":"small_3_0","blueprintId":"ubuntu_24_04","targetCount":1}]',
      }),
    );
  });

  it('never writes an AWS credential into settings when changing the profile reference', () => {
    const updateSetting = vi.fn();
    renderWithProviders(
      <LightsailSettingsTab
        allSetting={new AllSetting()}
        updateSetting={updateSetting}
        canPreview={false}
      />,
    );

    fireEvent.change(screen.getByPlaceholderText('default'), {
      target: { value: 'panel-node-pool' },
    });

    expect(updateSetting).toHaveBeenCalledWith({
      lightsailProfileName: 'panel-node-pool',
      lightsailAccountId: '',
    });
  });

  it('keeps lifecycle automation disabled until provisioning and scheduling are wired', () => {
    renderWithProviders(
      <LightsailSettingsTab
        allSetting={new AllSetting()}
        updateSetting={vi.fn()}
        canPreview={false}
      />,
    );

    const switches = screen.getAllByRole('switch');
    expect(switches).toHaveLength(2);
    expect(screen.getByRole('switch', { name: 'Hourly capacity reconciliation' })).toHaveProperty(
      'disabled',
      true,
    );
    expect(screen.getByRole('switch', { name: 'Daily instance restart' })).toHaveProperty(
      'disabled',
      true,
    );
    expect(screen.getByText(/Automatic scaling, daily restart, node registration/)).toBeTruthy();
  });

  it('offers all 19 current Lightsail instance regions', async () => {
    vi.spyOn(HttpUtil, 'post')
      .mockResolvedValueOnce({
        success: true,
        msg: '',
        obj: { accountId: '123456789012' },
      } as never)
      .mockResolvedValueOnce({
        success: true,
        msg: '',
        obj: [
          'us-east-1',
          'us-east-2',
          'us-west-2',
          'ap-east-1',
          'ap-southeast-3',
          'ap-southeast-5',
          'ap-south-1',
          'ap-northeast-2',
          'ap-southeast-1',
          'ap-southeast-2',
          'ap-northeast-1',
          'ca-central-1',
          'eu-central-1',
          'eu-west-1',
          'eu-west-2',
          'eu-west-3',
          'eu-north-1',
          'eu-south-2',
          'sa-east-1',
        ].map((name) => ({ name, displayName: name })),
      } as never)
      .mockResolvedValueOnce({
        success: true,
        msg: '',
        obj: { bundles: [], blueprints: [] },
      } as never);
    const setting = new AllSetting({
      lightsailProfileName: 'panel-node-pool',
      lightsailRegionTargets:
        '[{"region":"us-east-1","bundleId":"small_3_0","blueprintId":"ubuntu_24_04","targetCount":1}]',
    });
    renderWithProviders(<ProfileDraft initialSettings={setting} updateSetting={vi.fn()} />);
    fireEvent.click(screen.getByRole('button', { name: /verify aws profile/i }));
    await screen.findByText(/123456789012/);

    const regionSelect = document.querySelector('.ant-select');
    expect(regionSelect).not.toBeNull();
    fireEvent.mouseDown(regionSelect as Element);
    const visibleOptions = () =>
      Array.from(document.querySelectorAll('.ant-select-item-option')).map((option) =>
        option.textContent?.trim(),
      );
    const regionOptions = visibleOptions();
    const list = document.querySelector('.ant-select-dropdown-list-holder');
    expect(list).not.toBeNull();
    fireEvent.scroll(list as Element, { target: { scrollTop: 1000 } });
    await waitFor(() => expect(visibleOptions()).toContain('sa-east-1'));
    regionOptions.push(...visibleOptions());
    expect(new Set(regionOptions).size).toBe(19);
    expect(regionOptions).toContain('ap-east-1');
    expect(regionOptions).toContain('ap-southeast-5');
    expect(regionOptions).toContain('eu-south-2');
    expect(regionOptions).not.toContain('us-west-1');
  });

  it('checks the named profile and never sends AWS secrets from the panel', async () => {
    const post = vi
      .spyOn(HttpUtil, 'post')
      .mockResolvedValueOnce({
        success: true,
        msg: '',
        obj: { accountId: '123456789012' },
      } as never)
      .mockResolvedValueOnce({
        success: true,
        msg: '',
        obj: [{ name: 'ap-southeast-1', displayName: 'Singapore' }],
      } as never)
      .mockResolvedValueOnce({
        success: true,
        msg: '',
        obj: {
          bundles: [{ id: 'small_3_0', name: 'Small', price: 12, active: true }],
          blueprints: [{ id: 'ubuntu_24_04', name: 'Ubuntu', version: '24.04', active: true }],
        },
      } as never);
    const setting = new AllSetting();
    setting.lightsailProfileName = 'panel-node-pool';
    setting.lightsailRegionTargets =
      '[{"region":"ap-southeast-1","bundleId":"small_3_0","blueprintId":"ubuntu_24_04","targetCount":1}]';
    const updateSetting = vi.fn();
    renderWithProviders(<ProfileDraft initialSettings={setting} updateSetting={updateSetting} />);

    fireEvent.click(screen.getByRole('button', { name: /verify aws profile/i }));

    expect(await screen.findByText(/123456789012/)).toBeTruthy();
    expect(await screen.findByText('Small - $12/mo')).toBeTruthy();
    expect(updateSetting).toHaveBeenCalledWith({ lightsailAccountId: boundAccountId });
    expect(post).toHaveBeenNthCalledWith(
      1,
      '/panel/api/setting/lightsail/verifyProfile',
      { profileName: 'panel-node-pool' },
      { silent: true, signal: expect.any(AbortSignal) },
    );
    expect(post.mock.calls.flat().join(' ')).not.toMatch(/secretAccessKey|accessKeyId|password/i);
    post.mockRestore();
  });
});
