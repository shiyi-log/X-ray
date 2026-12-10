import { describe, expect, it } from 'vitest';

import { AllSetting } from '@/models/setting';
import { AllSettingSchema } from '@/schemas/setting';

describe('Lightsail settings', () => {
  it('defaults automation to the backend Lightsail contract', () => {
    const setting = new AllSetting();

    expect(setting.lightsailScaleEnabled).toBe(false);
    expect(setting.lightsailAccountId).toBe('');
    expect(setting.lightsailDailyRestartEnabled).toBe(false);
    expect(setting.lightsailRestartTime).toBe('04:00');
    expect(setting.lightsailTimeZone).toBe('Asia/Shanghai');
    expect(setting.lightsailRegionTargets).toBe('[]');
  });

  it('accepts profile, region targets, and a valid restart time', () => {
    const result = AllSettingSchema.safeParse({
      lightsailProfileName: 'production-panel',
      lightsailAccountId: '123456789012',
      lightsailRegionTargets:
        '[{"region":"ap-southeast-1","bundleId":"small_3_0","blueprintId":"ubuntu_24_04","targetCount":2}]',
      lightsailScaleEnabled: true,
      lightsailDailyRestartEnabled: true,
      lightsailRestartTime: '04:00',
      lightsailTimeZone: 'Asia/Shanghai',
    });

    expect(result.success).toBe(true);
  });

  it('accepts legacy unbound settings and rejects malformed account IDs', () => {
    expect(AllSettingSchema.safeParse({ lightsailAccountId: '' }).success).toBe(true);
    expect(AllSettingSchema.safeParse({ lightsailAccountId: '12345678901x' }).success).toBe(false);
  });

  it('rejects invalid restart time strings', () => {
    expect(AllSettingSchema.safeParse({ lightsailRestartTime: '24:60' }).success).toBe(false);
  });

  it('rejects invalid Lightsail time zones', () => {
    expect(AllSettingSchema.safeParse({ lightsailTimeZone: 'Not/AZone' }).success).toBe(false);
  });

  it('requires a named profile when a region target is configured', () => {
    const result = AllSettingSchema.safeParse({
      lightsailRegionTargets:
        '[{"region":"ap-southeast-1","bundleId":"small_3_0","blueprintId":"ubuntu_24_04","targetCount":1}]',
    });

    expect(result.success).toBe(false);
  });

  it.each([
    ['malformed JSON', '[{'],
    [
      'a negative target count',
      '[{"region":"ap-southeast-1","bundleId":"small_3_0","blueprintId":"ubuntu_24_04","targetCount":-1}]',
    ],
  ])('rejects %s in region targets before saving', (_description, lightsailRegionTargets) => {
    const result = AllSettingSchema.safeParse({
      lightsailProfileName: 'panel-node-pool',
      lightsailRegionTargets,
    });

    expect(result.success).toBe(false);
  });
});
