import { useLayoutEffect, useMemo, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Alert, Button, Input, InputNumber, Select, Space, Switch, TimePicker } from 'antd';
import { DeleteOutlined, PlusOutlined } from '@ant-design/icons';
import dayjs from 'dayjs';

import type { AllSetting } from '@/models/setting';
import {
  parseLightsailRegionTargets,
  serializeLightsailRegionTargets,
} from '@/lib/lightsail/targets';
import { SettingListItem } from '@/components/ui';
import { HttpUtil } from '@/utils';
import LightsailInventoryPreview from './LightsailInventoryPreview';

interface RegionInfo {
  name: string;
  displayName: string;
}
interface BundleInfo {
  id: string;
  name: string;
  price: number;
  active: boolean;
}
interface BlueprintInfo {
  id: string;
  name: string;
  version: string;
  active: boolean;
}
interface CatalogInfo {
  bundles: BundleInfo[];
  blueprints: BlueprintInfo[];
}

interface CatalogSnapshot {
  profileName: string;
  regions: RegionInfo[];
  catalogs: Record<string, CatalogInfo>;
  zones: Record<string, string[]>;
}

const emptyCatalog: CatalogSnapshot = { profileName: '', regions: [], catalogs: {}, zones: {} };

interface LightsailSettingsTabProps {
  allSetting: AllSetting;
  updateSetting: (patch: Partial<AllSetting>) => void;
  canPreview: boolean;
}

export default function LightsailSettingsTab({
  allSetting,
  updateSetting,
  canPreview,
}: LightsailSettingsTabProps) {
  const { t } = useTranslation();
  const profileName = allSetting.lightsailProfileName.trim();
  const accountId = allSetting.lightsailAccountId;
  const [catalog, setCatalog] = useState<CatalogSnapshot>(emptyCatalog);
  const [checkingProfile, setCheckingProfile] = useState('');
  const [failedProfile, setFailedProfile] = useState('');
  const profileRequest = useRef<AbortController | null>(null);
  const { regions, catalogs, zones } = catalog.profileName === profileName ? catalog : emptyCatalog;

  useLayoutEffect(() => {
    profileRequest.current = new AbortController();
    return () => profileRequest.current?.abort();
  }, [profileName]);

  const targets = useMemo(() => {
    try {
      return parseLightsailRegionTargets(allSetting.lightsailRegionTargets);
    } catch {
      return [];
    }
  }, [allSetting.lightsailRegionTargets]);

  function updateTargets(next: typeof targets) {
    updateSetting({ lightsailRegionTargets: serializeLightsailRegionTargets(next) });
  }

  const usedRegions = useMemo(() => new Set(targets.map((target) => target.region)), [targets]);
  const regionChoices = regions.map((region) => region.name);
  const availableRegions = regionChoices.filter((region) => !usedRegions.has(region));

  function updateCatalog(update: (snapshot: CatalogSnapshot) => CatalogSnapshot) {
    setCatalog((current) =>
      update(current.profileName === profileName ? current : { ...emptyCatalog, profileName }),
    );
  }

  async function loadCatalog(region: string, signal = profileRequest.current?.signal) {
    const msg = await HttpUtil.post<CatalogInfo>(
      '/panel/api/setting/lightsail/catalog',
      { profileName, region },
      { silent: true, signal },
    );
    const result = msg.obj;
    if (!signal?.aborted && msg.success && result) {
      updateCatalog((current) => ({
        ...current,
        catalogs: { ...current.catalogs, [region]: result },
      }));
    }
  }

  async function loadZones(
    region: string,
    signal = profileRequest.current?.signal,
  ): Promise<string[]> {
    const msg = await HttpUtil.post<string[]>(
      '/panel/api/setting/lightsail/zones',
      { profileName, region },
      { silent: true, signal },
    );
    if (signal?.aborted) return [];
    const loaded = msg.success && Array.isArray(msg.obj) ? msg.obj : [];
    updateCatalog((current) => ({ ...current, zones: { ...current.zones, [region]: loaded } }));
    return loaded;
  }

  async function verifyProfile() {
    profileRequest.current?.abort();
    const controller = new AbortController();
    profileRequest.current = controller;
    const { signal } = controller;
    setCheckingProfile(profileName);
    setFailedProfile('');
    setCatalog(emptyCatalog);
    try {
      const verified = await HttpUtil.post<{ accountId: string }>(
        '/panel/api/setting/lightsail/verifyProfile',
        { profileName },
        { silent: true, signal },
      );
      if (signal.aborted) return;
      const verifiedAccountId = verified.obj?.accountId;
      if (!verified.success || !verifiedAccountId || !/^[0-9]{12}$/.test(verifiedAccountId)) {
        setFailedProfile(profileName);
        return;
      }
      if (verifiedAccountId !== accountId) updateSetting({ lightsailAccountId: verifiedAccountId });
      const regionResult = await HttpUtil.post<RegionInfo[]>(
        '/panel/api/setting/lightsail/regions',
        { profileName },
        { silent: true, signal },
      );
      if (signal.aborted) return;
      const loadedRegions = regionResult.obj;
      if (!regionResult.success || !Array.isArray(loadedRegions)) {
        setFailedProfile(profileName);
        return;
      }
      updateCatalog((current) => ({ ...current, regions: loadedRegions }));
      await Promise.all(
        targets.flatMap((target) => [
          loadCatalog(target.region, signal),
          loadZones(target.region, signal),
        ]),
      );
    } catch {
      if (!signal.aborted) setFailedProfile(profileName);
    } finally {
      if (!signal.aborted) setCheckingProfile('');
    }
  }

  return (
    <div className="lightsail-settings">
      <SettingListItem
        paddings="small"
        title={t('pages.settings.lightsail.profile')}
        description={t('pages.settings.lightsail.profileHint')}
      >
        <Input
          aria-label={t('pages.settings.lightsail.profile')}
          autoComplete="off"
          maxLength={64}
          value={allSetting.lightsailProfileName}
          placeholder="default"
          onChange={(event) => {
            const nextProfileName = event.target.value.trim();
            if (nextProfileName === profileName) return;
            profileRequest.current?.abort();
            setCatalog(emptyCatalog);
            setCheckingProfile('');
            setFailedProfile('');
            updateSetting({ lightsailProfileName: nextProfileName, lightsailAccountId: '' });
          }}
        />
        <Space style={{ marginTop: 8 }}>
          <Button
            disabled={!profileName}
            loading={Boolean(profileName && checkingProfile === profileName)}
            onClick={() => void verifyProfile()}
          >
            {t('pages.settings.lightsail.verifyProfile')}
          </Button>
          {accountId && <span>{t('pages.settings.lightsail.verifiedAccount', { accountId })}</span>}
        </Space>
        {profileName && failedProfile === profileName && (
          <Alert type="error" showIcon title={t('pages.settings.lightsail.verifyFailed')} />
        )}
      </SettingListItem>

      <SettingListItem
        paddings="small"
        title={t('pages.settings.lightsail.regions')}
        description={t('pages.settings.lightsail.regionsHint')}
      >
        <Space orientation="vertical" size="middle" style={{ width: '100%' }}>
          {regions.length === 0 && (
            <Alert
              type="info"
              showIcon
              title={t('pages.settings.lightsail.verifyProfileForRegions')}
            />
          )}
          {targets.map((target, index) => (
            <Space
              key={`${target.region}-${index}`}
              wrap
              size={[8, 8]}
              style={{ width: '100%' }}
              align="start"
            >
              <Select
                aria-label={t('pages.settings.lightsail.region')}
                style={{ width: 170 }}
                value={target.region}
                options={[
                  {
                    value: target.region,
                    label:
                      regions.find((region) => region.name === target.region)?.displayName ||
                      target.region,
                  },
                  ...regionChoices
                    .filter((region) => !usedRegions.has(region))
                    .map((region) => ({
                      value: region,
                      label: regions.find((row) => row.name === region)?.displayName || region,
                    })),
                ]}
                onChange={(region) => {
                  const next = [...targets];
                  next[index] = { ...target, region, availabilityZone: '' };
                  updateTargets(next);
                  if (profileName) {
                    void loadCatalog(region);
                    void loadZones(region);
                  }
                }}
              />
              <Select
                aria-label={t('pages.settings.lightsail.availabilityZone')}
                style={{ width: 170 }}
                value={target.availabilityZone || undefined}
                placeholder={t('pages.settings.lightsail.availabilityZone')}
                disabled={!zones[target.region]?.length}
                options={(zones[target.region] || []).map((zone) => ({ value: zone, label: zone }))}
                onChange={(availabilityZone) => {
                  const next = [...targets];
                  next[index] = { ...target, availabilityZone };
                  updateTargets(next);
                }}
              />
              <Select
                aria-label={t('pages.settings.lightsail.bundle')}
                style={{ width: 150 }}
                value={target.bundleId}
                options={
                  catalogs[target.region]
                    ? catalogs[target.region].bundles
                        .filter((bundle) => bundle.active)
                        .map((bundle) => ({
                          value: bundle.id,
                          label: bundle.name + ' - $' + bundle.price + '/mo',
                        }))
                    : []
                }
                onChange={(bundleId) => {
                  const next = [...targets];
                  next[index] = { ...target, bundleId };
                  updateTargets(next);
                }}
              />
              <Select
                aria-label={t('pages.settings.lightsail.blueprint')}
                style={{ width: 175 }}
                value={target.blueprintId}
                options={
                  catalogs[target.region]
                    ? catalogs[target.region].blueprints
                        .filter((blueprint) => blueprint.active)
                        .map((blueprint) => ({
                          value: blueprint.id,
                          label: blueprint.name + ' ' + blueprint.version,
                        }))
                    : []
                }
                onChange={(blueprintId) => {
                  const next = [...targets];
                  next[index] = { ...target, blueprintId };
                  updateTargets(next);
                }}
              />
              <InputNumber
                aria-label={t('pages.settings.lightsail.targetCount')}
                style={{ width: 105 }}
                min={0}
                max={1000}
                precision={0}
                value={target.targetCount}
                onChange={(targetCount) => {
                  if (targetCount == null) return;
                  const next = [...targets];
                  next[index] = { ...target, targetCount };
                  updateTargets(next);
                }}
              />
              <Button
                danger
                aria-label={t('pages.settings.lightsail.removeRegion')}
                icon={<DeleteOutlined aria-hidden />}
                onClick={() =>
                  updateTargets(targets.filter((_, targetIndex) => targetIndex !== index))
                }
              />
            </Space>
          ))}
          <Button
            icon={<PlusOutlined aria-hidden />}
            disabled={regions.length === 0 || availableRegions.length === 0}
            onClick={() => {
              const region = availableRegions[0];
              const existingZones = zones[region] || [];
              const addTarget = (availabilityZone: string) => {
                if (!availabilityZone) return;
                updateTargets([
                  ...targets,
                  {
                    region,
                    availabilityZone,
                    bundleId: 'small_3_0',
                    blueprintId: 'ubuntu_24_04',
                    targetCount: 1,
                  },
                ]);
              };
              if (existingZones.length) {
                addTarget(existingZones[0]);
              } else if (profileName) {
                void loadZones(region).then((loaded) => addTarget(loaded[0] || ''));
              }
              if (profileName) void loadCatalog(region);
            }}
          >
            {t('pages.settings.lightsail.addRegion')}
          </Button>
        </Space>
      </SettingListItem>

      <LightsailInventoryPreview
        key={JSON.stringify([
          profileName,
          accountId,
          allSetting.lightsailRegionTargets,
          canPreview,
        ])}
        profileName={profileName}
        accountId={accountId}
        canPreview={canPreview}
      />

      <SettingListItem
        paddings="small"
        title={t('pages.settings.lightsail.hourlyReconcile')}
        description={t('pages.settings.lightsail.hourlyReconcileHint')}
      >
        <Switch checked={false} disabled />
      </SettingListItem>

      <SettingListItem
        paddings="small"
        title={t('pages.settings.lightsail.dailyRestart')}
        description={t('pages.settings.lightsail.dailyRestartHint')}
      >
        <Space wrap>
          <Switch
            aria-label={t('pages.settings.lightsail.dailyRestart')}
            checked={false}
            disabled
          />
          <TimePicker
            aria-label={t('pages.settings.lightsail.restartTime')}
            format="HH:mm"
            minuteStep={5}
            value={dayjs(`2000-01-01T${allSetting.lightsailRestartTime || '04:00'}`)}
            onChange={(time) =>
              time && updateSetting({ lightsailRestartTime: time.format('HH:mm') })
            }
            disabled
          />
          <span>{allSetting.lightsailTimeZone}</span>
        </Space>
      </SettingListItem>

      <Alert type="info" showIcon title={t('pages.settings.lightsail.lifecycleUnavailable')} />
    </div>
  );
}
