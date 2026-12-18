import { describe, it, expect, afterEach, vi } from 'vitest';
import { useSettingsStore } from '@/stores/useSettingsStore';
import enCommon from '@/i18n/locales/en/common.json';
import zhCNCommon from '@/i18n/locales/zh-CN/common.json';

describe('redact_session_view (issue #132)', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    useSettingsStore.setState({ settings: null, loading: false, error: null });
  });

  it('defaults to false when the backend payload has no redact_session_view', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, json: async () => ({}) }));
    await useSettingsStore.getState().loadSettings();
    expect(useSettingsStore.getState().settings?.redact_session_view).toBe(false);
  });

  it('defines the label and hint keys in both en and zh-CN locales', () => {
    for (const dict of [enCommon, zhCNCommon]) {
      const fields = (dict as unknown as { settings: { fields: Record<string, unknown> } }).settings.fields;
      expect(typeof fields.redact_session_view).toBe('string');
      expect((fields.redact_session_view as string).length).toBeGreaterThan(0);
      expect(typeof fields.redact_session_view_hint).toBe('string');
      expect((fields.redact_session_view_hint as string).length).toBeGreaterThan(0);
    }
  });
});
