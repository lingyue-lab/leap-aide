/**
 * Display value for the cron detail panel's Model card (issue #159 Task 15).
 *
 * Cron storage keeps the BARE model plus a separate provider (the
 * `@provider:` prefix is WebUI-only syntax), while edit mode shows the
 * `@provider:model` composite the picker's option ids carry. The detail
 * card must match edit mode for provider-pinned jobs — but an unpinned job
 * follows config at runtime, so it must stay bare rather than inherit some
 * card's provider (a deliberate deviation from pickerValueForJob's rule-3
 * fallback, which serves form values instead of display).
 */
import { describe, it, expect } from 'vitest';
import { displayModelForJob } from '@/utils/modelSelection';

const groups = [
  {
    provider_id: 'xiaomi-token-plan',
    models: [
      { id: '@xiaomi-token-plan:mimo-v2.6-flash' },
      { id: '@xiaomi-token-plan:mimo-v2.6-pro' },
    ],
  },
  {
    provider_id: 'deepseek',
    models: [{ id: '@deepseek:deepseek-flash' }],
  },
];

describe('displayModelForJob', () => {
  it('returns the bare model for an unpinned job (never a card provider)', () => {
    // Even though a card offers the model as a composite, an unpinned job
    // follows config at runtime — attributing it to a provider would lie.
    expect(displayModelForJob({ model: 'mimo-v2.6-flash' }, groups)).toBe(
      'mimo-v2.6-flash',
    );
    expect(displayModelForJob({ model: 'mimo-v2.6-flash', provider: null }, groups)).toBe(
      'mimo-v2.6-flash',
    );
  });

  it('upgrades a provider-pinned job to the exact @provider:model composite', () => {
    expect(
      displayModelForJob({ model: 'mimo-v2.6-flash', provider: 'xiaomi-token-plan' }, groups),
    ).toBe('@xiaomi-token-plan:mimo-v2.6-flash');
  });

  it('falls through to a card that offers only the model (variant fall-through)', () => {
    // Exact composite and the job's provider card both miss; a lone other
    // card offers the model — the same rule-3 mapping edit mode applies.
    const solo = [{ provider_id: 'fallback', models: [{ id: '@fallback:mimo-v2.6-flash' }] }];
    expect(
      displayModelForJob({ model: 'mimo-v2.6-flash', provider: 'xiaomi-token-plan' }, solo),
    ).toBe('@fallback:mimo-v2.6-flash');
  });

  it('prefers the job provider card over an earlier card with the same model', () => {
    // Rule 2 must beat rule 3: the same model part exists on `other` FIRST,
    // but the job is pinned to `deepseek`.
    const mixed = [
      { provider_id: 'other', models: [{ id: '@other:flash' }] },
      { provider_id: 'deepseek', models: [{ id: 'flash' }] },
    ];
    expect(displayModelForJob({ model: 'flash', provider: 'deepseek' }, mixed)).toBe('flash');
  });

  it('returns the bare model while the catalog is empty/unloaded', () => {
    expect(
      displayModelForJob({ model: 'mimo-v2.6-flash', provider: 'xiaomi-token-plan' }, []),
    ).toBe('mimo-v2.6-flash');
  });

  it('returns empty for an empty model (the card stays hidden)', () => {
    expect(displayModelForJob({}, groups)).toBe('');
    expect(displayModelForJob({ model: '' }, groups)).toBe('');
    expect(displayModelForJob({ model: null, provider: 'xiaomi-token-plan' }, groups)).toBe('');
    expect(displayModelForJob(null, groups)).toBe('');
    expect(displayModelForJob(undefined, groups)).toBe('');
  });
});
