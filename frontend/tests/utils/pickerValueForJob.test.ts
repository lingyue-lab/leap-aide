/**
 * Reverse-mapping a stored cron job to the model picker's option id
 * (issue #159).
 *
 * The cron store keeps the BARE model plus a separate provider (the
 * `@provider:` prefix is WebUI-only syntax), while the picker's option ids
 * are `@provider:model` composites — so reopening the edit form must
 * upgrade the stored value to the id the select actually renders, without
 * clobbering a fresh user pick.
 */
import { describe, it, expect } from 'vitest';
import { pickerValueForJob } from '@/utils/modelSelection';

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

describe('pickerValueForJob', () => {
  it('maps an exact @provider:model composite', () => {
    expect(
      pickerValueForJob({ model: 'mimo-v2.6-flash', provider: 'xiaomi-token-plan' }, groups),
    ).toBe('@xiaomi-token-plan:mimo-v2.6-flash');
  });

  it('prefers the job provider card when the option id is bare', () => {
    // Rule 2 must beat rule 3: the same model part exists in the `other`
    // card FIRST, but the job is pinned to `deepseek`.
    const mixed = [
      { provider_id: 'other', models: [{ id: '@other:flash' }] },
      { provider_id: 'deepseek', models: [{ id: 'flash' }] },
    ];
    expect(pickerValueForJob({ model: 'flash', provider: 'deepseek' }, mixed)).toBe('flash');
  });

  it('falls back to any card when the job carries no provider', () => {
    expect(pickerValueForJob({ model: 'deepseek-flash' }, groups)).toBe(
      '@deepseek:deepseek-flash',
    );
  });

  it('falls back to the bare stored id when nothing matches', () => {
    expect(pickerValueForJob({ model: 'retired-model', provider: 'x' }, groups)).toBe(
      'retired-model',
    );
    expect(pickerValueForJob({ model: 'retired-model' }, [])).toBe('retired-model');
  });

  it('keeps a fresh user pick (untouched-state rule)', () => {
    expect(
      pickerValueForJob(
        { model: 'mimo-v2.6-flash', provider: 'xiaomi-token-plan' },
        groups,
        '@deepseek:deepseek-flash',
      ),
    ).toBe('@deepseek:deepseek-flash');
  });

  it('maps only while the live value still equals the stored model', () => {
    expect(pickerValueForJob({ model: 'deepseek-flash' }, groups, 'deepseek-flash')).toBe(
      '@deepseek:deepseek-flash',
    );
    // Same job, user already re-picked to a model the rules would remap.
    expect(pickerValueForJob({ model: 'deepseek-flash' }, groups, '@deepseek:deepseek-flash')).toBe(
      '@deepseek:deepseek-flash',
    );
  });

  it('holds the bare id while the catalog loads, then upgrades it', () => {
    // The catalog loads asynchronously: with no groups yet the helper must
    // return the stored id (today's behavior), and remap once they arrive.
    const job = { model: 'mimo-v2.6-flash', provider: 'xiaomi-token-plan' };
    expect(pickerValueForJob(job, [], 'mimo-v2.6-flash')).toBe('mimo-v2.6-flash');
    expect(pickerValueForJob(job, groups, 'mimo-v2.6-flash')).toBe(
      '@xiaomi-token-plan:mimo-v2.6-flash',
    );
  });

  it('leaves the defaultModel fallback alone when no model is stored', () => {
    expect(pickerValueForJob({}, groups, 'some-default')).toBe('some-default');
    expect(pickerValueForJob(undefined, groups, 'some-default')).toBe('some-default');
    expect(pickerValueForJob({ model: null, provider: null }, groups, '')).toBe('');
  });
});
