import { useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Alert, Button, Space, Table, Typography } from 'antd';
import type { TableProps } from 'antd';

import {
  lightsailPreviewSchema,
  type LightsailPreview,
  type LightsailRegionPreview,
} from '@/lib/lightsail/preview';
import { HttpUtil } from '@/utils';

interface LightsailInventoryPreviewProps {
  profileName: string;
  accountId: string;
  canPreview: boolean;
}

type Snapshot =
  | { status: 'idle' | 'loading' | 'failed' }
  | { status: 'loaded'; result: LightsailPreview };

type Instance = LightsailRegionPreview['instances'][number];

export default function LightsailInventoryPreview({
  profileName,
  accountId,
  canPreview,
}: LightsailInventoryPreviewProps) {
  const { t } = useTranslation();
  const [snapshot, setSnapshot] = useState<Snapshot>({ status: 'idle' });
  const request = useRef<AbortController | null>(null);

  useEffect(() => () => request.current?.abort(), []);

  async function refresh() {
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    setSnapshot({ status: 'loading' });
    try {
      const response = await HttpUtil.get('/panel/api/setting/lightsail/preview', undefined, {
        silent: true,
        signal: controller.signal,
      });
      if (controller.signal.aborted) return;
      const parsed = lightsailPreviewSchema.safeParse(response.obj);
      if (
        !response.success ||
        !parsed.success ||
        parsed.data.profileName !== profileName ||
        parsed.data.accountId !== accountId
      ) {
        setSnapshot({ status: 'failed' });
        return;
      }
      setSnapshot({ status: 'loaded', result: parsed.data });
    } catch {
      if (!controller.signal.aborted) setSnapshot({ status: 'failed' });
    }
  }

  const inventoryUnavailable = (row: LightsailRegionPreview) =>
    row.blockReasons.includes('inventory_unavailable');
  const instanceColumns: TableProps<Instance>['columns'] = [
    { title: t('pages.settings.lightsail.preview.instance'), dataIndex: 'name', key: 'name' },
    {
      title: t('pages.settings.lightsail.preview.instanceState'),
      dataIndex: 'state',
      key: 'state',
    },
    {
      title: t('pages.settings.lightsail.preview.ownership'),
      key: 'classification',
      render: (_, row) =>
        t('pages.settings.lightsail.preview.classification.' + row.classification, {
          defaultValue: t('pages.settings.lightsail.preview.unknown'),
        }),
    },
  ];
  const columns: TableProps<LightsailRegionPreview>['columns'] = [
    { title: t('pages.settings.lightsail.region'), dataIndex: 'region', key: 'region' },
    {
      title: t('pages.settings.lightsail.targetCount'),
      key: 'target',
      render: (_, row) => row.targetCount ?? t('pages.settings.lightsail.preview.unconfigured'),
    },
    {
      title: t('pages.settings.lightsail.preview.total'),
      key: 'total',
      render: (_, row) => (inventoryUnavailable(row) ? '—' : row.total),
    },
    {
      title: t('pages.settings.lightsail.preview.managed'),
      key: 'managed',
      render: (_, row) =>
        inventoryUnavailable(row) ? '—' : t('pages.settings.lightsail.preview.managedCounts', row),
    },
    {
      title: t('pages.settings.lightsail.preview.excluded'),
      key: 'excluded',
      render: (_, row) =>
        inventoryUnavailable(row) ? '—' : t('pages.settings.lightsail.preview.excludedCounts', row),
    },
    {
      title: t('pages.settings.lightsail.preview.proposedActions'),
      key: 'actions',
      render: (_, row) => {
        if (row.blockReasons.length > 0) {
          return (
            <Space orientation="vertical" size={0}>
              {row.blockReasons.map((reason) => (
                <Typography.Text key={reason} type="warning">
                  {t('pages.settings.lightsail.preview.blockReasons.' + reason, {
                    defaultValue: t('pages.settings.lightsail.preview.blocked'),
                  })}
                </Typography.Text>
              ))}
            </Space>
          );
        }
        if (row.targetCount === null)
          return t('pages.settings.lightsail.preview.unconfiguredAction');
        if (row.createCount > 0) {
          return t('pages.settings.lightsail.preview.create', { count: row.createCount });
        }
        if (row.deleteCandidates.length > 0) {
          return t('pages.settings.lightsail.preview.remove', {
            count: row.deleteCandidates.length,
          });
        }
        return t('pages.settings.lightsail.preview.noChanges');
      },
    },
  ];

  function expandedRow(row: LightsailRegionPreview) {
    return (
      <Space orientation="vertical" style={{ width: '100%' }}>
        {row.instances.length > 0 && (
          <Table
            size="small"
            rowKey="name"
            columns={instanceColumns}
            dataSource={row.instances}
            pagination={{ pageSize: 10, hideOnSinglePage: true }}
          />
        )}
        {row.deleteCandidates.length > 0 && (
          <div>
            <Typography.Text strong>
              {t('pages.settings.lightsail.preview.shrinkImpact')}
            </Typography.Text>
            <ul>
              {row.deleteCandidates.map((candidate) => (
                <li key={candidate.name}>
                  {t('pages.settings.lightsail.preview.candidate', candidate)}
                </li>
              ))}
            </ul>
          </div>
        )}
      </Space>
    );
  }

  const accountBound = Boolean(profileName && accountId);
  return (
    <section
      aria-label={t('pages.settings.lightsail.preview.title')}
      style={{ padding: '10px 20px 20px' }}
    >
      <Space orientation="vertical" style={{ width: '100%' }}>
        <Typography.Title level={4} style={{ marginBottom: 0 }}>
          {t('pages.settings.lightsail.preview.title')}
        </Typography.Title>
        <Typography.Text type="secondary">
          {t('pages.settings.lightsail.preview.hint')}
        </Typography.Text>
        <Button
          disabled={!canPreview || !accountBound}
          loading={snapshot.status === 'loading'}
          onClick={() => void refresh()}
        >
          {t('pages.settings.lightsail.preview.refresh')}
        </Button>
        {!accountBound && (
          <Typography.Text type="secondary">
            {t('pages.settings.lightsail.preview.verifyFirst')}
          </Typography.Text>
        )}
        {accountBound && !canPreview && (
          <Typography.Text type="secondary">
            {t('pages.settings.lightsail.preview.saveFirst')}
          </Typography.Text>
        )}
        {snapshot.status === 'failed' && (
          <Alert type="error" showIcon title={t('pages.settings.lightsail.preview.failed')} />
        )}
        {snapshot.status === 'loaded' &&
          (snapshot.result.regions.length === 0 ? (
            <Alert type="info" showIcon title={t('pages.settings.lightsail.preview.empty')} />
          ) : (
            <section aria-label={t('pages.settings.lightsail.preview.regionalInventory')}>
              <Table
                size="small"
                rowKey="region"
                columns={columns}
                dataSource={snapshot.result.regions}
                pagination={false}
                scroll={{ x: 740 }}
                expandable={{
                  expandedRowRender: expandedRow,
                  rowExpandable: (row) =>
                    row.instances.length > 0 || row.deleteCandidates.length > 0,
                }}
              />
            </section>
          ))}
      </Space>
    </section>
  );
}
