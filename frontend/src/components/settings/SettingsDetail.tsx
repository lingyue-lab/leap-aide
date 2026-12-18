import React, { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { useSettingsTabStore } from '@/stores/useSettingsTabStore';
import { useSettingsStore } from '@/stores/useSettingsStore';
import { useProvidersGateStore } from '@/stores/useProvidersGateStore';
import { useModelsStore } from '@/stores/useModelsStore';
import { useTheme } from '@/contexts/ThemeContext';
import { configFileService, providersService, settingsService } from '@/services/api';
import FileView from '@/components/shared/FileView';
import { EditIcon, Icon } from '@/components/common/Icons';
import LoadingSpinner from '@/components/common/LoadingSpinner';
import CustomScrollbar from '@/components/common/CustomScrollbar';
import { showToast } from '@/utils/toast';
import { sameModelId } from '@/utils/modelSelection';
import type { Settings, Theme, SendKey, FontSize, Provider } from '@/types';

// ─── Reusable field components ────────────────────────────────────────────────

function FieldRow({ label, children, hint }: { label: string; children: React.ReactNode; hint?: React.ReactNode }) {
  return (
    <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 16, padding: '12px 0', borderBottom: '1px solid var(--md-outline-variant)' }}>
      <div style={{ minWidth: 0 }}>
        <div style={{ fontSize: 16, fontWeight: 500, color: 'var(--md-on-surface)', lineHeight: 1.4 }}>{label}</div>
        {hint && <div style={{ fontSize: 14, color: 'var(--md-on-surface-variant)', marginTop: 3, lineHeight: 1.4 }}>{hint}</div>}
      </div>
      <div style={{ flexShrink: 0 }}>{children}</div>
    </div>
  );
}

function Toggle({ checked, onChange }: { checked: boolean; onChange: (v: boolean) => void }) {
  return (
    <button
      role="switch"
      aria-checked={checked}
      onClick={() => onChange(!checked)}
      style={{
        width: 40,
        height: 22,
        borderRadius: 11,
        border: checked ? 'none' : '1px solid var(--md-outline)',
        cursor: 'pointer',
        background: checked ? 'var(--md-primary)' : 'var(--md-surface-container-highest)',
        position: 'relative',
        transition: 'background 0.2s, border-color 0.2s',
        flexShrink: 0,
      }}
    >
      <span
        style={{
          position: 'absolute',
          top: 3,
          left: checked ? 21 : 3,
          width: 16,
          height: 16,
          borderRadius: '50%',
          background: checked ? 'var(--md-on-primary)' : 'var(--md-outline)',
          transition: 'left 0.2s',
          boxShadow: '0 1px 3px rgba(0,0,0,0.3)',
        }}
      />
    </button>
  );
}

type SelectOptionGroup = {
  label: string;
  options: { value: string; label: string }[];
};

function SelectField({ value, onChange, options, optionGroups, disabled = false }: {
  value: string;
  onChange: (v: string) => void;
  options?: { value: string; label: string }[];
  optionGroups?: SelectOptionGroup[];
  disabled?: boolean;
}) {
  return (
    <div style={{ position: 'relative', display: 'inline-block' }}>
      <select
        value={value}
        onChange={(e) => onChange(e.target.value)}
        disabled={disabled}
        style={{
          padding: '5px 28px 5px 10px',
          borderRadius: 'var(--md-shape-xs)',
          border: '1px solid var(--md-outline)',
          background: 'var(--md-surface-container-highest)',
          color: 'var(--md-on-surface)',
          fontSize: 16,
          cursor: disabled ? 'default' : 'pointer',
          opacity: disabled ? 0.6 : 1,
          // 统一下限 200px（对齐 TextInput），上限 280px（M3 菜单 max-width）
          minWidth: 200,
          maxWidth: 280,
          appearance: 'none',
        }}
      >
        {optionGroups
          ? optionGroups.map((group) => (
              <optgroup key={group.label} label={group.label}>
                {group.options.map((o) => (
                  <option key={o.value} value={o.value}>{o.label}</option>
                ))}
              </optgroup>
            ))
          : options?.map((o) => (
              <option key={o.value} value={o.value}>{o.label}</option>
            ))}
      </select>
      <Icon
        name="keyboard_arrow_down"
        size={10}
        style={{ position: 'absolute', right: 8, top: '50%', transform: 'translateY(-50%)', pointerEvents: 'none', color: 'var(--md-on-surface-variant)' }}
      />
    </div>
  );
}

function TextInput({ value, onChange, placeholder }: { value: string; onChange: (v: string) => void; placeholder?: string }) {
  return (
    <input
      type="text"
      value={value}
      onChange={(e) => onChange(e.target.value)}
      placeholder={placeholder}
      style={{
        padding: '5px 10px',
        borderRadius: 'var(--md-shape-xs)',
        border: '1px solid var(--md-outline)',
        background: 'var(--md-surface-container-highest)',
        color: 'var(--md-on-surface)',
        fontSize: 16,
        width: 200,
      }}
    />
  );
}

// ─── Groups ────────────────────────────────────────────────────────────────────

interface GroupProps {
  form: Partial<Settings>;
  set: <K extends keyof Settings>(key: K, value: Settings[K]) => void;
}

function AppearanceGroup({ form, set }: GroupProps) {
  const { t } = useTranslation();
  const { setTheme } = useTheme();
  
  const THEMES: { value: Theme; label: string }[] = [
    { value: 'dark',      label: t('settings.themes.dark') },
    { value: 'light',     label: t('settings.themes.light') },
    { value: 'system',    label: t('settings.themes.system') },
  ];

  const LANGUAGES = [
    { value: 'en',    label: 'English' },
    { value: 'zh-CN', label: '中文 (简体)' },
  ];

  const FONT_SIZES: { value: FontSize; label: string }[] = [
    { value: 'small',  label: t('settings.font_sizes.small') },
    { value: 'medium', label: t('settings.font_sizes.medium') },
    { value: 'large',  label: t('settings.font_sizes.large') },
  ];

  return (
    <>
      <FieldRow label={t('settings.fields.theme')} hint={t('settings.fields.theme_hint')}>
        <SelectField
          value={form.theme ?? 'dark'}
          onChange={(v) => {
            const th = v as Theme;
            set('theme', th);
            setTheme(th);
          }}
          options={THEMES}
        />
      </FieldRow>
      <FieldRow label={t('settings.fields.language')} hint={t('settings.fields.language_hint')}>
        <SelectField
          value={form.language ?? 'en'}
          onChange={(v) => set('language', v)}
          options={LANGUAGES}
        />
      </FieldRow>
      <FieldRow label={t('settings.fields.font_size')} hint={t('settings.fields.font_size_hint')}>
        <SelectField
          value={form.font_size ?? 'medium'}
          onChange={(v) => set('font_size', v as FontSize)}
          options={FONT_SIZES}
        />
      </FieldRow>
    </>
  );
}

function InputGroup({ form, set }: GroupProps) {
  const { t } = useTranslation();

  const SEND_KEYS: { value: SendKey; label: string }[] = [
    { value: 'enter',      label: t('settings.send_keys.enter') },
    { value: 'ctrl+enter', label: t('settings.send_keys.ctrl_enter') },
  ];

  return (
    <>
      <FieldRow label={t('settings.fields.send_key')} hint={t('settings.fields.send_key_hint')}>
        <SelectField
          value={form.send_key ?? 'enter'}
          onChange={(v) => set('send_key', v as SendKey)}
          options={SEND_KEYS}
        />
      </FieldRow>
      <FieldRow label={t('settings.fields.busy_input_mode')} hint={t('settings.fields.busy_input_mode_hint')}>
        <SelectField
          value={form.busy_input_mode ?? 'interrupt'}
          onChange={(v) => set('busy_input_mode', v as 'interrupt' | 'queue' | 'steer')}
          options={[
            { value: 'interrupt', label: t('settings.busy_input_modes.interrupt') },
            { value: 'queue', label: t('settings.busy_input_modes.queue') },
            { value: 'steer', label: t('settings.busy_input_modes.steer') },
          ]}
        />
      </FieldRow>
    </>
  );
}

function SessionsGroup({ form, set }: GroupProps) {
  const { t } = useTranslation();
  return (
    <>
      <FieldRow label={t('settings.fields.show_cli_sessions')} hint={t('settings.fields.show_cli_sessions_hint')}>
        <Toggle checked={form.show_cli_sessions ?? true} onChange={(v) => set('show_cli_sessions', v)} />
      </FieldRow>
      <FieldRow label={t('settings.fields.show_messaging_sessions')} hint={t('settings.fields.show_messaging_sessions_hint')}>
        <Toggle checked={form.show_messaging_sessions ?? true} onChange={(v) => set('show_messaging_sessions', v)} />
      </FieldRow>
      <FieldRow label={t('settings.fields.show_cron_sessions')} hint={t('settings.fields.show_cron_sessions_hint')}>
        <Toggle checked={form.show_cron_sessions ?? false} onChange={(v) => set('show_cron_sessions', v)} />
      </FieldRow>
      <FieldRow label={t('settings.fields.session_poll_interval')} hint={t('settings.fields.session_poll_interval_hint')}>
        <TextInput
          value={form.session_poll_interval_sec ?? '10'}
          onChange={(v) => set('session_poll_interval_sec', v)}
          placeholder="10"
        />
      </FieldRow>
      <FieldRow label={t('settings.fields.redact_session_view')} hint={t('settings.fields.redact_session_view_hint')}>
        <Toggle checked={form.redact_session_view ?? false} onChange={(v) => set('redact_session_view', v)} />
      </FieldRow>
      <FieldRow label={t('settings.fields.observer_tab_cleanup')} hint={t('settings.fields.observer_tab_cleanup_hint')}>
        <SelectField
          value={form.observer_tab_cleanup ?? 'session'}
          onChange={(v) => set('observer_tab_cleanup', v as 'session' | 'none')}
          options={[
            { value: 'session', label: t('settings.fields.observer_tab_cleanup_session') },
            { value: 'none', label: t('settings.fields.observer_tab_cleanup_none') },
          ]}
        />
      </FieldRow>
    </>
  );
}

function AgentGroup({ form, set }: GroupProps) {
  const { t } = useTranslation();
  const modelsData = useModelsStore((s) => s.data);
  const modelsStatus = useModelsStore((s) => s.status);
  const loadModels = useModelsStore((s) => s.load);

  // Same catalog source as the composer footer: one shared /api/models call.
  useEffect(() => {
    void loadModels();
  }, [loadModels]);

  // Group options by provider, mirroring the composer picker.  The catalog
  // may prefix non-active providers with `@provider:` while config.yaml
  // stores the resolved form, so values are compared with sameModelId().
  // Each option keeps its provider_id: config.yaml's `model.provider`
  // (`active_provider` here) is authoritative, and a name-only match must
  // not select another provider's same-named model.
  const currentModel = (form.model ?? '').trim();
  const modelGroups: SelectOptionGroup[] = [];
  const allOptions: { value: string; label: string; providerId: string }[] = [];
  for (const group of modelsData?.groups ?? []) {
    const groupOptions = group.models.map((model) => ({
      value: model.id,
      label: model.unavailable
        ? `${model.label} (${t('composer.model_unavailable', { ns: 'chat' })})`
        : model.label,
    }));
    if (groupOptions.length > 0) {
      modelGroups.push({ label: group.provider, options: groupOptions });
      for (const option of groupOptions) {
        allOptions.push({ ...option, providerId: group.provider_id ?? '' });
      }
    }
  }
  const activeProvider = modelsData?.active_provider ?? '';
  const matchedOption = allOptions.find((option) => option.value === currentModel)
    ?? (activeProvider
      ? allOptions.find(
          (option) => option.providerId === activeProvider
            && sameModelId(option.value, currentModel),
        )
      : allOptions.find((option) => sameModelId(option.value, currentModel)));
  if (currentModel && !matchedOption) {
    // Keep the configured value visible even when the provider no longer
    // lists it (issue #44: warn, never silently rewrite).
    modelGroups.unshift({
      label: t('settings.fields.default_model_current'),
      options: [{ value: currentModel, label: currentModel }],
    });
  }
  const modelSelectValue = matchedOption?.value ?? currentModel;
  const defaultModelUnavailable =
    modelsData?.default_model_available === false
    && sameModelId(currentModel, modelsData.default_model);
  // Distinguish "provider removed the model" from "the provider's key was
  // deleted" — the latter is fixed by re-adding the key, not by picking a
  // different model.
  const defaultModelKeyMissing =
    defaultModelUnavailable
    && modelsData?.default_model_provider_has_key === false;

  // Global default reasoning effort (from config.yaml, not WebUI settings)
  const [globalEffort, setGlobalEffort] = useState<string>('');

  useEffect(() => {
    fetch('/api/reasoning', { credentials: 'include' })
      .then((r) => r.json())
      .then((d) => setGlobalEffort(d.reasoning_effort || ''))
      .catch(() => {});
  }, []);

  const handleGlobalEffortChange = async (value: string) => {
    setGlobalEffort(value);
    try {
      await fetch('/api/reasoning', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ effort: value || 'none' }),
        credentials: 'include',
      });
    } catch {
      // revert on failure
      fetch('/api/reasoning', { credentials: 'include' })
        .then((r) => r.json())
        .then((d) => setGlobalEffort(d.reasoning_effort || ''))
        .catch(() => {});
    }
  };

  const EFFORT_OPTIONS: { value: string; label: string }[] = [
    { value: '', label: t('chat:reasoning.default') },
    { value: 'none', label: t('chat:reasoning.none') },
    { value: 'minimal', label: t('chat:reasoning.minimal') },
    { value: 'low', label: t('chat:reasoning.low') },
    { value: 'medium', label: t('chat:reasoning.medium') },
    { value: 'high', label: t('chat:reasoning.high') },
    { value: 'xhigh', label: t('chat:reasoning.xhigh') },
  ];

  return (
    <>
      <FieldRow
        label={t('settings.fields.default_model')}
        hint={
          <>
            <div>{t('settings.fields.default_model_hint')}</div>
            {defaultModelUnavailable && (
              <div style={{ color: 'var(--md-error)', marginTop: 4 }}>
                {defaultModelKeyMissing
                  ? t('settings.fields.default_model_key_missing')
                  : t('settings.fields.default_model_unavailable')}
              </div>
            )}
          </>
        }
      >
        <SelectField
          value={modelSelectValue}
          onChange={(v) => set('model', v)}
          optionGroups={modelGroups}
          disabled={modelsStatus === 'loading' && modelGroups.length === 0}
        />
      </FieldRow>
      <FieldRow label={t('settings.fields.default_reasoning_effort')} hint={t('settings.fields.default_reasoning_effort_hint')}>
        <SelectField
          value={globalEffort}
          onChange={handleGlobalEffortChange}
          options={EFFORT_OPTIONS}
        />
      </FieldRow>
      <FieldRow label={t('settings.fields.default_mode')} hint={t('settings.fields.default_mode_hint')}>
        <SelectField
          value={form.default_mode ?? 'manual'}
          onChange={(v) => set('default_mode', v as 'manual' | 'smart' | 'yolo')}
          options={[
            { value: 'manual', label: t('mode.manual', { ns: 'chat' }) },
            { value: 'smart', label: t('mode.smart', { ns: 'chat' }) },
            { value: 'yolo', label: t('mode.yolo', { ns: 'chat' }) },
          ]}
        />
      </FieldRow>
      <FieldRow label={t('settings.fields.approval_timeout')} hint={t('settings.fields.approval_timeout_hint')}>
        <TextInput
          value={form.approval_timeout_sec ?? '60'}
          onChange={(v) => set('approval_timeout_sec', v)}
          placeholder="60"
        />
      </FieldRow>
      <FieldRow label={t('settings.fields.clarify_timeout')} hint={t('settings.fields.clarify_timeout_hint')}>
        <TextInput
          value={form.clarify_timeout_sec ?? '600'}
          onChange={(v) => set('clarify_timeout_sec', v)}
          placeholder="600"
        />
      </FieldRow>
    </>
  );
}

function OtherGroup({ form, set }: GroupProps) {
  const { t } = useTranslation();
  return (
    <>
      <FieldRow label={t('settings.fields.sound_effects')} hint={t('settings.fields.sound_effects_hint')}>
        <Toggle checked={form.sound_enabled ?? true} onChange={(v) => set('sound_enabled', v)} />
      </FieldRow>
      <FieldRow label={t('settings.fields.desktop_notifications')} hint={t('settings.fields.desktop_notifications_hint')}>
        <Toggle
          checked={form.notifications_enabled ?? false}
          onChange={async (v) => {
            if (v && typeof Notification !== 'undefined' && Notification.permission !== 'granted') {
              const permission = await Notification.requestPermission();
              if (permission !== 'granted') return; // user denied — don't save the toggle
            }
            set('notifications_enabled', v);
          }}
        />
      </FieldRow>
      <FieldRow label={t('settings.fields.session_ttl')} hint={t('settings.fields.session_ttl_hint')}>
        <SelectField
          value={form.session_ttl ?? '86400'}
          onChange={(v) => set('session_ttl', v)}
          options={[
            { value: '3600',    label: '1 hour' },
            { value: '14400',   label: '4 hours' },
            { value: '43200',   label: '12 hours' },
            { value: '86400',   label: '24 hours' },
            { value: '604800',  label: '7 days' },
            { value: '2592000', label: '30 days' },
          ]}
        />
      </FieldRow>
    </>
  );
}

// ─── History Group ────────────────────────────────────────────────────────────

function HistoryGroup({ form, set }: GroupProps) {
  const { t } = useTranslation();
  const MSG_THRESHOLDS = [
    { value: '0',   label: t('common:disabled', 'Disabled') },
    { value: '30',  label: '30 messages' },
    { value: '50',  label: '50 messages' },
    { value: '100', label: '100 messages' },
    { value: '200', label: '200 messages' },
    { value: '500', label: '500 messages' },
  ];
  const TOKEN_THRESHOLDS = [
    { value: '0',    label: t('common:disabled', 'Disabled') },
    { value: '0.05', label: '5% of context' },
    { value: '0.50', label: '50% of context' },
    { value: '0.60', label: '60% of context' },
    { value: '0.70', label: '70% of context' },
    { value: '0.85', label: '85% of context' },
  ];
  const POOR_RATIOS = [
    { value: '0.25', label: '25% retained' },
    { value: '0.5',  label: '50% retained' },
    { value: '0.6',  label: '60% retained' },
    { value: '0.7',  label: '70% retained' },
    { value: '0.8',  label: '80% retained' },
  ];
  const DISABLE_AFTER = [
    { value: '1',  label: '1 poor attempt' },
    { value: '2',  label: '2 poor attempts' },
    { value: '3',  label: '3 poor attempts' },
    { value: '5',  label: '5 poor attempts' },
    { value: '10', label: '10 poor attempts' },
  ];
  return (
    <>
      <FieldRow
        label={t('settings.fields.auto_compress_msg_threshold')}
        hint={t('settings.fields.auto_compress_msg_threshold_hint')}
      >
        <SelectField
          value={String(form.auto_compress_threshold ?? '0')}
          onChange={(v) => set('auto_compress_threshold', v)}
          options={MSG_THRESHOLDS}
        />
      </FieldRow>
      <FieldRow
        label={t('settings.fields.auto_compress_token_threshold')}
        hint={t('settings.fields.auto_compress_token_threshold_hint')}
      >
        <SelectField
          value={String(form.auto_compress_token_threshold ?? '0')}
          onChange={(v) => set('auto_compress_token_threshold', v)}
          options={TOKEN_THRESHOLDS}
        />
      </FieldRow>
      <FieldRow
        label={t('settings.fields.auto_compress_poor_ratio')}
        hint={t('settings.fields.auto_compress_poor_ratio_hint')}
      >
        <SelectField
          value={String(form.auto_compress_poor_ratio ?? '0.5')}
          onChange={(v) => set('auto_compress_poor_ratio', v)}
          options={POOR_RATIOS}
        />
      </FieldRow>
      <FieldRow
        label={t('settings.fields.auto_compress_disable_after')}
        hint={t('settings.fields.auto_compress_disable_after_hint')}
      >
        <SelectField
          value={String(form.auto_compress_disable_after ?? '3')}
          onChange={(v) => set('auto_compress_disable_after', v)}
          options={DISABLE_AFTER}
        />
      </FieldRow>
      <FieldRow
        label={t('settings.fields.max_compaction_snapshots')}
        hint={t('settings.fields.max_compaction_snapshots_hint')}
      >
        <SelectField
          value={String(form.max_compaction_snapshots ?? '5')}
          onChange={(v) => set('max_compaction_snapshots', v)}
          options={[
            { value: '3',  label: '3 snapshots' },
            { value: '5',  label: '5 snapshots' },
            { value: '10', label: '10 snapshots' },
            { value: '20', label: '20 snapshots' },
          ]}
        />
      </FieldRow>
    </>
  );
}

// ─── Providers Group ──────────────────────────────────────────────────────────

function ProviderRow({ provider }: { provider: Provider }) {
  const { t } = useTranslation();
  // has_key: key already stored — show masked display, input locked
  // no key: input open, user can type and save directly
  const MASKED = '••••••••••••••••';
  const [apiKey, setApiKey] = useState('');
  const [hasKey, setHasKey] = useState(provider.has_key);
  const [saving, setSaving] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [feedback, setFeedback] = useState<{ type: 'ok' | 'err' | 'warn'; msg: string } | null>(null);
  // Last known verification result for the stored key (from GET /api/providers'
  // key_status, updated on save). 'auth' renders a persistent error line — the
  // key is stored but the provider rejects it.
  const [keyStatus, setKeyStatus] = useState<Provider['key_status']>(provider.key_status ?? null);

  const flashFeedback = (type: 'ok' | 'err' | 'warn', msg: string) => {
    setFeedback({ type, msg });
    setTimeout(() => setFeedback(null), 3000);
  };

  const handleSave = async () => {
    if (!apiKey.trim() || saving) return;
    setSaving(true);
    try {
      const res = await providersService.setKey(provider.id, apiKey.trim());
      if (res.ok) {
        if (res.warning) {
          // Key saved but not verified (network/timeout) — surface the notice
          // inline; a warning is not a plain success confirmation.
          flashFeedback('warn', res.warning);
        } else {
          showToast(t('settings.providers.saved'));
        }
        setApiKey('');
        setHasKey(true);
        setKeyStatus(res.validated ? 'ok' : (provider.key_status ?? null));
        // The key change (possibly a fix for a rejected one) can immediately
        // alter which providers appear in the catalog — refresh the picker
        // now instead of waiting for the store's 5-minute TTL. ChatComposer
        // only reloads on gate true↔false transitions, so a 2nd provider
        // (or a corrected key) would otherwise leave a stale model list.
        const ms = useModelsStore.getState();
        ms.invalidate();
        void ms.load();
        // Refresh the gate with a fresh provider list. Fail-open on
        // network error (user just added a key — assume they now have
        // at least one configured provider). ProvidersGroup on next
        // mount will correct if this assumption is wrong.
        providersService.getProviders()
          .then((r) => {
            const configured = (r.providers ?? []).some((p) => p.has_key);
            useProvidersGateStore.getState().setConfigured(configured);
          })
          .catch(() => {
            useProvidersGateStore.getState().setConfigured(true);
          });
      } else {
        flashFeedback('err', res.error ?? 'Failed');
      }
    } catch (e) {
      flashFeedback('err', (e as Error).message);
    } finally {
      setSaving(false);
    }
  };

  const handleDelete = async () => {
    setDeleting(true);
    try {
      const res = await providersService.deleteKey(provider.id);
      if (res.ok) {
        flashFeedback('ok', t('settings.providers.cleared'));
        setApiKey('');
        setHasKey(false);
        setKeyStatus(null);
        // Removing the key can drop the provider (and the configured default
        // model) from the catalog immediately.  Without this invalidation the
        // shared store keeps serving its 5-minute TTL snapshot, so the
        // Agent Behavior warning and the composer picker lag behind the
        // deletion.  Mirror handleSave's refresh.
        const ms = useModelsStore.getState();
        ms.invalidate();
        void ms.load();
        // Refresh the gate with a fresh provider list. Fail-closed on
        // network error (user just deleted a key — assume they may now
        // have zero configured providers; the next chat / tasks click
        // will then show the gate dialog). ProvidersGroup on next mount
        // will correct if this assumption is wrong.
        providersService.getProviders()
          .then((r) => {
            const configured = (r.providers ?? []).some((p) => p.has_key);
            useProvidersGateStore.getState().setConfigured(configured);
          })
          .catch(() => {
            useProvidersGateStore.getState().setConfigured(false);
          });
      } else {
        flashFeedback('err', res.error ?? 'Failed');
      }
    } catch (e) {
      flashFeedback('err', (e as Error).message);
    } finally {
      setDeleting(false);
    }
  };

  const keySourceBadge = () => {
    if (provider.is_oauth) return null;
    if (!hasKey) return { label: t('settings.providers.no_key'), color: 'var(--muted)' };
    const src: Record<string, string> = {
      env_file: '.env',
      env_var: 'env',
      config_yaml: 'config.yaml',
      oauth: 'OAuth',
      // A save from this UI always writes ~/.hermes/.env, but right after
      // the save the provider prop is still the pre-save snapshot whose
      // key_source is 'none' — rendering that raw value showed a
      // meaningless "None" badge between 未配置 and .env. Treat the stale
      // state as .env; the real source takes over once the list refreshes.
      none: '.env',
    };
    return { label: src[provider.key_source] ?? provider.key_source, color: 'var(--md-success)' };
  };

  const badge = keySourceBadge();

  return (
    <div style={{
      border: '1px solid var(--md-outline)',
      borderRadius: 'var(--md-shape-sm)',
      marginBottom: 8,
      overflow: 'hidden',
    }}>
      {/* Provider header row */}
      <div style={{
        display: 'flex',
        alignItems: 'center',
        gap: 10,
        padding: '10px 14px',
        background: 'var(--surface)',
      }}>
        {/* Status dot */}
        <span style={{
          width: 8,
          height: 8,
          borderRadius: '50%',
          background: hasKey ? 'var(--md-success)' : 'var(--md-outline)',
          flexShrink: 0,
          border: `1px solid ${hasKey ? 'var(--md-success)' : 'var(--md-outline-variant)'}`,
        }} />
        <span style={{ fontSize: 16, fontWeight: 600, color: 'var(--md-on-surface)', flex: 1 }}>
          {provider.display_name}
        </span>
        {badge && (
          <span style={{ fontSize: 14, color: badge.color, background: 'var(--md-state-hover)', border: '1px solid var(--md-outline)', borderRadius: 'var(--md-shape-xs)', padding: '1px 6px' }}>
            {badge.label}
          </span>
        )}
      </div>

      {/* API key row — only for configurable providers */}
      {provider.configurable && (
        <div style={{ padding: '10px 14px', background: 'var(--md-surface-container-high)', display: 'flex', alignItems: 'center', gap: 8 }}>
          {hasKey ? (
            /* Has key: show masked display + clear button only */
            <>
              <span style={{
                flex: 1,
                padding: '5px 10px',
                fontSize: 16,
                fontFamily: 'monospace',
                color: 'var(--md-on-surface-variant)',
                letterSpacing: 2,
              }}>
                {MASKED}
              </span>

              {/* Clear / delete icon */}
              <button
                onClick={handleDelete}
                disabled={deleting}
                title={t('settings.providers.clear_key')}
                style={{ background: 'none', border: 'none', cursor: 'pointer', padding: 4, color: 'var(--md-error)', flexShrink: 0, opacity: deleting ? 0.5 : 1 }}
              >
                <Icon name="delete" size={17} />
              </button>
            </>
          ) : (
            /* No key: open input + save button */
            <>
              <input
                type="text"
                value={apiKey}
                onChange={(e) => setApiKey(e.target.value)}
                onKeyDown={(e) => { if (e.key === 'Enter') handleSave(); }}
                placeholder={t('settings.providers.enter_key')}
                disabled={saving}
                style={{
                  flex: 1,
                  padding: '5px 10px',
                  borderRadius: 'var(--md-shape-xs)',
                  border: '1px solid var(--md-outline)',
                  background: 'var(--md-surface-container-highest)',
                  color: 'var(--md-on-surface)',
                  fontSize: 16,
                  fontFamily: 'monospace',
                  minWidth: 0,
                  opacity: saving ? 0.6 : 1,
                }}
              />

              {/* Save icon — while saving, swap in an M3 indeterminate
                  spinner: save-time key validation fetches the provider's
                  model list, which can take several seconds. */}
              {saving ? (
                <span style={{ padding: 4, flexShrink: 0, display: 'inline-flex' }}>
                  <LoadingSpinner mode="inline" size={20} minimal />
                </span>
              ) : (
                <button
                  onClick={handleSave}
                  disabled={!apiKey.trim()}
                  title={t('settings.providers.save_key')}
                  style={{ background: 'none', border: 'none', cursor: apiKey.trim() ? 'pointer' : 'not-allowed', padding: 4, color: apiKey.trim() ? 'var(--md-primary)' : 'var(--md-outline)', flexShrink: 0 }}
                >
                  <Icon name="save" size={17} />
                </button>
              )}
            </>
          )}
        </div>
      )}

      {/* Non-configurable hint */}
      {!provider.configurable && (
        <div style={{ padding: '6px 14px 8px', fontSize: 14, color: 'var(--md-on-surface-variant)' }}>
          {provider.is_oauth
            ? t('settings.providers.oauth_hint')
            : t('settings.providers.not_configurable_hint')}
        </div>
      )}

      {/* Persistent invalid-key notice: the stored key was rejected by the
          provider (background probe / save-time validation result). Unlike
          the flash below, this stays until the key is fixed or removed. */}
      {hasKey && keyStatus === 'auth' && !feedback && (
        <div style={{ padding: '4px 14px 8px', fontSize: 14, color: 'var(--md-error)' }}>
          {t('settings.providers.key_invalid')}
        </div>
      )}

      {/* Feedback message */}
      {feedback && (
        <div style={{
          padding: '4px 14px 8px',
          fontSize: 14,
          // Warn uses a fixed amber (M3 tertiary is pinkish and fails as a
          // warning color in both themes).
          color: feedback.type === 'ok' ? 'var(--md-success)' : feedback.type === 'warn' ? '#e65100' : 'var(--md-error)',
        }}>
          {feedback.msg}
        </div>
      )}
    </div>
  );
}

function ProvidersGroup() {
  const { t } = useTranslation();
  const [providers, setProviders] = useState<Provider[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    setLoading(true);
    providersService.getProviders()
      .then((res) => {
        setProviders(res.providers ?? []);
        // ProvidersGroup is the single source of truth for the gate: each
        // time the user opens Settings → Providers we sync the gate from
        // the backend response. This corrects stale state left behind by
        // a failed `check()` (e.g. transient network blip after a delete
        // would otherwise leave the gate stuck on its previous value).
        const configured = (res.providers ?? []).some((p) => p.has_key);
        useProvidersGateStore.getState().setConfigured(configured);
      })
      .catch((e) => setError((e as Error).message))
      .finally(() => setLoading(false));
  }, []);

  if (loading) {
    return (
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'center', height: 120, color: 'var(--md-on-surface-variant)', fontSize: 16 }}>
        {t('loading')}
      </div>
    );
  }

  if (error) {
    return <div style={{ color: 'var(--md-error)', fontSize: 16 }}>{error}</div>;
  }

  // Sort: has_key first, then configurable, then alphabetical
  const sorted = [...providers].sort((a, b) => {
    if (a.has_key !== b.has_key) return a.has_key ? -1 : 1;
    if (a.configurable !== b.configurable) return a.configurable ? -1 : 1;
    return a.display_name.localeCompare(b.display_name);
  });

  return (
    <div>
      <div style={{ fontSize: 14, color: 'var(--md-on-surface-variant)', marginBottom: 14, lineHeight: 1.5 }}>
        {t('settings.providers.hint')}
      </div>
      {sorted.map((p) => (
        <ProviderRow key={p.id} provider={p} />
      ))}
    </div>
  );
}

interface ConfigGroupProps {
  content: string;
  editing: boolean;
  editContent: string;
  onEditChange: (v: string) => void;
  onSave: () => void;
  onCancel: () => void;
  saving: boolean;
  saveError: string | null;
  loadError: string | null;
  onContentLoaded: (raw: string) => void;
  onLoadError: (msg: string) => void;
}

function ConfigGroup({ content, editing, editContent, onEditChange, onSave, onCancel, saving, saveError, loadError, onContentLoaded, onLoadError }: ConfigGroupProps) {
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    setLoading(true);
    configFileService.getRaw()
      .then((raw) => { onContentLoaded(raw); })
      .catch((e) => onLoadError((e as Error).message))
      .finally(() => setLoading(false));
  }, []);

  return (
    <FileView
      content={content}
      fileType="text"
      filePath="config.yaml"
      loading={loading}
      error={loadError || undefined}
      editing={editing}
      editContent={editContent}
      onEditChange={onEditChange}
      onSave={onSave}
      onCancel={onCancel}
      saving={saving}
      editError={saveError || undefined}
    />
  );
}

function AboutGroup() {
  const { t } = useTranslation();
  const { settings } = useSettingsStore();
  const version = (settings as (Settings & { webui_version?: string }) | null)?.webui_version;

  return (
    <>
      <FieldRow label={t('settings.fields.version')}>
        <span style={{ fontSize: 14, color: 'var(--md-on-surface-variant)', fontFamily: 'monospace' }}>
          {version ?? '—'}
        </span>
      </FieldRow>
      <FieldRow label={t('settings.fields.license')}>
        <span style={{ fontSize: 14, color: 'var(--md-on-surface-variant)', fontFamily: 'monospace' }}>
          MIT License
        </span>
      </FieldRow>
    </>
  );
}

// ─── Group label map ───────────────────────────────────────────────────────────

// ─── Main component ────────────────────────────────────────────────────────────

export default function SettingsDetail() {
  const { t } = useTranslation();
  const selectedGroup = useSettingsTabStore((s) => s.selectedGroup);
  const { settings, updateSettings, loadSettings } = useSettingsStore();
  const [form, setForm] = useState<Partial<Settings>>({});
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // ── Config group state (lifted from ConfigGroup) ──────────────────────────
  const [configEditing, setConfigEditing]     = useState(false);
  const [configSaving, setConfigSaving]       = useState(false);
  const [configLoadError, setConfigLoadError] = useState<string | null>(null);
  const [configSaveError, setConfigSaveError] = useState<string | null>(null);
  const [configSource, setConfigSource]       = useState(''); // last-saved server content
  const [configEditContent, setConfigEditContent] = useState(''); // draft while editing

  useEffect(() => {
    if (!settings) loadSettings();
  }, []);

  useEffect(() => {
    if (settings) setForm({ ...settings });
  }, [settings]);

  // Reset transient Save feedback when group changes
  useEffect(() => {
    setError(null);
    setConfigEditing(false);
    setConfigLoadError(null);
    setConfigSaveError(null);
    setConfigEditContent('');
  }, [selectedGroup]);

  const setField = <K extends keyof Settings>(key: K, value: Settings[K]) => {
    setForm((prev) => ({ ...prev, [key]: value }));
  };

  const handleSave = async () => {
    setSaving(true);
    setError(null);
    // Capture before any await: the settings store may be refreshed below.
    const originalModel = settings?.model ?? '';
    const nextModel = (form.model ?? '').trim();
    // Exact-string comparison intentionally: `deepseek/x` and `@deepseek:x`
    // route differently, so a normalized match must still be saved.
    const modelChanged = !!nextModel && nextModel !== originalModel;
    try {
      // Save the default model FIRST (config.yaml via the backend resolver).
      // If it fails, the rest of the form is left unsaved and can be retried.
      if (modelChanged) {
        await settingsService.setDefaultModel(nextModel);
      }
      await updateSettings(form as Settings);
      if (modelChanged) {
        // Re-read the server-authoritative value so the form shows the
        // resolved config.yaml form, then refresh the catalog so the new
        // default's availability is current.
        await loadSettings();
        const models = useModelsStore.getState();
        models.invalidate();
        void models.load();
      }
      showToast(t('common.saved'));
    } catch (err) {
      setError((err as Error).message || 'Failed to save settings');
    } finally {
      setSaving(false);
    }
  };

  const handleConfigEdit = () => {
    setConfigEditContent(configSource);
    setConfigEditing(true);
    setConfigSaveError(null);
  };

  const handleConfigCancel = () => {
    setConfigEditing(false);
    setConfigEditContent('');
    setConfigSaveError(null);
  };

  const handleConfigSave = async () => {
    setConfigSaving(true);
    setConfigSaveError(null);
    try {
      await configFileService.saveRaw(configEditContent);
      setConfigSource(configEditContent);
      // Stay in edit mode: Save is a checkpoint, not an exit. The toolbar
      // (Save/Cancel) remains, matching the workspace file editor.
      showToast(t('common.saved'));
    } catch (e) {
      setConfigSaveError((e as Error).message);
    } finally {
      setConfigSaving(false);
    }
  };

  const isAbout = selectedGroup === 'about';
  const isConfig = selectedGroup === 'config';
  const isProviders = selectedGroup === 'providers';

  return (
    <div className="settings-detail">
      {/* Header bar — hidden for config while editing (EditorView provides its own toolbar) */}
      {!(isConfig && configEditing) && (
        <div className="topbar">
          <div className="flex-1 min-w-0 overflow-hidden">
            <div className="topbar-title">{t(`settings.groups.${selectedGroup}`)}</div>
            <div className="topbar-meta">{t('settings.preferences')}</div>
          </div>

          {isConfig ? (
            <div className="flex items-center gap-2">
              <button
                className="icon-btn"
                onClick={handleConfigEdit}
                title={t('edit')}
              >
                <EditIcon />
              </button>
            </div>
          ) : (
            /* Normal settings Save button */
            !isAbout && !isProviders && (
              <div className="topbar-chips">
                {error && (
                  <span className="text-sm text-[var(--md-error)]">{error}</span>
                )}
                <button
                  onClick={handleSave}
                  disabled={saving}
                  className="cron-btn run text-sm"
                  style={{
                    opacity: saving ? 0.7 : 1,
                  }}
                >
                  {saving ? t('settings.actions.saving') : t('settings.actions.save')}
                </button>
              </div>
            )
          )}
        </div>
      )}

      {/* Content */}
      {isConfig ? (
        <div style={{ flex: 1, display: 'flex', flexDirection: 'column', overflow: 'hidden' }}>
          <ConfigGroup
            content={configSource}
            editing={configEditing}
            editContent={configEditContent}
            onEditChange={setConfigEditContent}
            onSave={handleConfigSave}
            onCancel={handleConfigCancel}
            saving={configSaving}
            saveError={configSaveError}
            loadError={configLoadError}
            onContentLoaded={(raw) => setConfigSource(raw)}
            onLoadError={(msg) => setConfigLoadError(msg)}
          />
        </div>
      ) : (
        <CustomScrollbar style={{ flex: 1 }}>
          <div style={{ padding: '8px 24px 24px' }}>
            <div style={{ maxWidth: 560, margin: '0 auto' }}>
              {selectedGroup === 'appearance' && <AppearanceGroup form={form} set={setField} />}
              {selectedGroup === 'input' && <InputGroup form={form} set={setField} />}
              {selectedGroup === 'sessions' && <SessionsGroup form={form} set={setField} />}
              {selectedGroup === 'agent' && <AgentGroup form={form} set={setField} />}
              {selectedGroup === 'other' && <OtherGroup form={form} set={setField} />}
              {selectedGroup === 'history' && <HistoryGroup form={form} set={setField} />}
              {selectedGroup === 'about' && <AboutGroup />}
              {selectedGroup === 'providers' && <ProvidersGroup />}
            </div>
          </div>
        </CustomScrollbar>
      )}
    </div>
  );
}
