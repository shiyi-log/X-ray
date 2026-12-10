import { z } from 'zod';

const count = z.number().int().nonnegative();

export const lightsailPreviewSchema = z.object({
  accountId: z.string().regex(/^[0-9]{12}$/),
  profileName: z.string(),
  regions: z.array(
    z.object({
      region: z.string(),
      targetCount: count.nullable(),
      total: count,
      ready: count,
      pending: count,
      unavailable: count,
      unmanaged: count,
      unverified: count,
      missing: count,
      createCount: count,
      deleteCandidates: z.array(
        z.object({
          name: z.string(),
          nodeId: z.number().int().positive(),
          affectedClients: count,
          sharedClients: count,
        }),
      ),
      blockReasons: z.array(z.string()),
      instances: z.array(
        z.object({
          name: z.string(),
          state: z.string(),
          classification: z.string(),
          nodeId: z.number().int().positive().optional(),
        }),
      ),
    }),
  ),
});

export type LightsailPreview = z.infer<typeof lightsailPreviewSchema>;
export type LightsailRegionPreview = LightsailPreview['regions'][number];
