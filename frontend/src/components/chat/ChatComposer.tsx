import React, { useRef, useCallback, useState, useEffect, useMemo } from 'react';
import { useTranslation } from 'react-i18next';
import { useChatStore } from '@/stores/useChatStore';
import { useSettingsStore } from '@/stores/useSettingsStore';
import { useSessionStore } from '@/stores/useSessionStore';
import { useWorkspaceStore } from '@/stores/useWorkspaceStore';
import { useSkillStore } from '@/stores/useSkillStore';
import { personalityService } from '@/services/api';
import ModeSelector from '@/components/common/ModeSelector';
import ApprovalIndicator from '@/components/common/ApprovalIndicator';
import SingleSelection from '@/components/common/SingleSelection';
import MultiSelection from '@/components/common/MultiSelection';
import ContextUsageIndicator from '@/components/chat/ContextUsageIndicator';
import { useModeShortcut } from '@/hooks/useModeShortcut';
import { useSlashCommands } from '@/hooks/useSlashCommands';
import { useModelAvailability } from '@/hooks/useModelAvailability';
import { gateProviders } from '@/utils/providersGate';
import { useProvidersGateStore } from '@/stores/useProvidersGateStore';
import { useModelsStore } from '@/stores/useModelsStore';
import { markSessionSeen } from '@/utils/sessionSeen';
import { sameModelId, findCatalogModelId, stripProviderHint } from '@/utils/modelSelection';
import SlashCommandDropdown from '@/components/chat/SlashCommandDropdown';
import { useIsBusy } from '@/utils/sessionBusy';
import { useWorkspaceDisplay } from '@/hooks/useWorkspaceDisplay';
import type { SlashCommandItem } from '@/components/chat/SlashCommandDropdown';
import type { Personality } from '@/types';
import { Icon } from '@/components/common/Icons';

interface ChatComposerProps {
  onSend: (text: string, attachments?: string[], mode?: string) => void;
  onCancel: () => void;
  cardVisible?: boolean;
  /** Extra CSS class appended to the outer wrap (e.g. 'composer-wrap--centered'). */
  className?: string;
  /** Override the textarea placeholder text (defaults to t('composer.placeholder')). */
  placeholderText?: string;
  /** When session/settings model is empty or not in the catalog, fall back to
   *  this id (used by welcome state so the user always has a model preselected
   *  even if settings.model is for an unconfigured provider). */
  defaultModelId?: string;
  /** Notify parent when the user picks a different model from the picker.
   *  Welcome state uses this so the user's selection is honored on first
   *  send (the placeholder session has no backend row yet, so we can't
   *  POST /api/session/update until the first message creates the real
   *  session).  Not calling updateSessionModel for placeholder sessions
   *  avoids the 404 spam in the console. */
  onModelChange?: (modelId: string) => void;
}

/** Model part of an `@provider:model` id (or the id itself). */
function bareModelId(id: string): string {
  return id.startsWith('@') && id.includes(':')
    ? id.slice(1).split(':').slice(1).join(':')
    : id;
}

export default function ChatComposer({ onSend, onCancel, cardVisible: cardVisibleProp, className, placeholderText, defaultModelId, onModelChange }: ChatComposerProps) {
  const busy = useIsBusy();
  const { t } = useTranslation('chat');
  const { messages, pendingFiles, lastUsage } = useChatStore();
  const { settings } = useSettingsStore();
  const { currentSession, updateSessionModel, updateSessionReasoningEffort, updateSessionPersonality } = useSessionStore();
  useModeShortcut();

  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const [input, setInput] = useState('');
  const [isDragOver, setIsDragOver] = useState(false);
  // Shared model catalog (issue #16): all components read the same store —
  // concurrent mounts share one request and the TTL cache.
  const modelGroups = useModelsStore((s) => s.data?.groups ?? []);
  const activeProvider = useModelsStore((s) => s.data?.active_provider ?? '');
  const defaultModelFromCatalog = useModelsStore((s) => s.data?.default_model);
  const defaultModelAvailable = useModelsStore((s) => s.data?.default_model_available);
  const defaultModelProviderHasKey = useModelsStore(
    (s) => s.data?.default_model_provider_has_key,
  );
  const modelsLoading = useModelsStore((s) => s.status === 'loading');
  const loadModels = useModelsStore((s) => s.load);
  const cancelModelsLoad = useModelsStore((s) => s.cancel);
  const invalidateModels = useModelsStore((s) => s.invalidate);
  const cardVisible = cardVisibleProp ?? false;

  // Eagerly load model list for /model arg completion (store-deduped).
  useEffect(() => {
    void loadModels();
  }, [loadModels]);

  // Extract flat model ID list for slash-command dynamic arg completion
  const modelIds = useMemo(() => {
    const ids: string[] = [];
    for (const g of modelGroups) {
      for (const m of g.models) {
        ids.push(m.id);
      }
    }
    return ids;
  }, [modelGroups]);

  // Slash command autocomplete state
  const [slashOpen, setSlashOpen] = useState(false);
  const [slashFilter, setSlashFilter] = useState('');
  const [slashSelectedIndex, setSlashSelectedIndex] = useState(0);
  const [cursorPos, setCursorPos] = useState(0);

  // Reasoning effort options
  const REASONING_EFFORT_LEVELS = ['none', 'minimal', 'low', 'medium', 'high', 'xhigh'] as const;

  // Global reasoning config fallback (fetched on mount)
  const [globalReasoningEffort, setGlobalReasoningEffort] = useState<string>('medium');

  useEffect(() => {
    fetch('/api/reasoning', { credentials: 'include' })
      .then(r => r.json().catch(() => ({})))
      .then((d: any) => {
        if (d?.reasoning_effort) setGlobalReasoningEffort(d.reasoning_effort);
        if (typeof d?.show_reasoning === 'boolean') {
          useChatStore.getState().setShowReasoning(d.show_reasoning);
        }
      })
      .catch(() => {});
  }, []);

  // Resolve current reasoning effort: session override → global config → 'medium'
  const effectiveReasoningEffort: string =
    currentSession?.reasoning_effort || globalReasoningEffort || 'medium';

  // Personality state
  const [personalities, setPersonalities] = useState<Personality[]>([]);
  const effectivePersonality = currentSession?.personality || null;

  // Workspace chip state
  const workspaces = useWorkspaceStore((s) => s.workspaces);
  const assignWorkspace = useSessionStore((s) => s.assignWorkspace);
  const currentWorkspacePath: string | undefined = (currentSession as any)?.workspace;
  const { label: effectiveWorkspaceName } = useWorkspaceDisplay(currentWorkspacePath);
  // WebUI sessions cannot select external workspaces
  const isWebUISession = !(currentSession as any)?._readonly && !(currentSession as any)?.is_cli_session;

  const handleSelectWorkspace = useCallback(async (workspacePath: string | null) => {
    if (!currentSession) return;
    try {
      await assignWorkspace(currentSession.session_id, workspacePath || '');
    } catch (err) {
      console.error('Failed to assign workspace:', err);
    }
  }, [currentSession, assignWorkspace]);

  const workspaceDisabled = !currentSession || (currentSession as any)?._readonly || (currentSession as any)?.is_cli_session;

  // Fetch available personalities on mount
  useEffect(() => {
    personalityService.getAll()
      .then(setPersonalities)
      .catch(() => {});
  }, []);

  const handlePersonalitySelect = useCallback(async (name: string | null) => {
    if (!currentSession?.session_id) return;
    try {
      await updateSessionPersonality(currentSession.session_id, name ?? '');
    } catch {
      // silently ignore
    }
  }, [currentSession, updateSessionPersonality]);

  // Voice input state — Web Speech API
  const { i18n } = useTranslation();
  const [voiceSupported, setVoiceSupported] = useState(false);
  const [voiceListening, setVoiceListening] = useState(false);
  const recognitionRef = useRef<any>(null);

  useEffect(() => {
    const SR = (window as any).SpeechRecognition || (window as any).webkitSpeechRecognition;
    setVoiceSupported(!!SR);
  }, []);

  const handleVoiceToggle = useCallback(() => {
    const SR = (window as any).SpeechRecognition || (window as any).webkitSpeechRecognition;
    if (!SR) return;

    if (voiceListening && recognitionRef.current) {
      recognitionRef.current.stop();
      return;
    }

    const recognition = new SR();
    // Use browser/system locale for speech recognition, not UI language.
    // navigator.language reflects the OS language which maps to the user's
    // spoken language. Fall back to i18n language, then en-US.
    const speechLang = (navigator.language || i18n.language || 'en-US').toLowerCase();
    recognition.lang = speechLang.startsWith('zh') ? 'zh-CN'
      : speechLang.startsWith('ja') ? 'ja-JP'
      : speechLang.startsWith('ko') ? 'ko-KR'
      : 'en-US';
    recognition.interimResults = false;
    recognition.continuous = false;

    recognition.onresult = (event: any) => {
      const transcript: string = event.results[0][0].transcript;
      const textarea = textareaRef.current;
      if (textarea) {
        const pos = textarea.selectionStart ?? textarea.value.length;
        const before = textarea.value.slice(0, pos);
        const after = textarea.value.slice(pos);
        const newValue = before + transcript + ' ' + after;
        setInput(newValue);
        const newPos = pos + transcript.length + 1;
        setTimeout(() => {
          textarea.setSelectionRange(newPos, newPos);
          textarea.focus();
        }, 0);
      }
      setVoiceListening(false);
    };

    recognition.onerror = () => setVoiceListening(false);
    recognition.onend = () => setVoiceListening(false);

    recognitionRef.current = recognition;
    recognition.start();
    setVoiceListening(true);
  }, [voiceListening, i18n.language]);

  // Slash command autocomplete — dynamic args including personality names
  const personalityNames = useMemo(() => ['none', ...personalities.map(p => p.name)], [personalities]);

  const slashDynamicArgs = useMemo(() => ({
    model: modelIds,
    reasoning: ['none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'show', 'hide', 'default'],
    personality: personalityNames,
  }), [modelIds, personalityNames]);

  const { matchCommands, flattenMatching } = useSlashCommands(slashDynamicArgs);

  const matchingGroups = useMemo(() => matchCommands(slashFilter), [matchCommands, slashFilter]);
  const flatCommandCount = useMemo(() => flattenMatching(matchingGroups).length, [matchingGroups, flattenMatching]);

  // Determine if current model supports extended thinking
  const currentModelSupportsThinking = useMemo(() => {
    const sessionModelId = currentSession?.model ?? '';
    if (!sessionModelId || modelGroups.length === 0) return true; // default: enabled until models load
    // The stored model may carry the `@provider:` hint while the catalog
    // lists the active provider's ids bare — resolve to the catalog entry.
    const catalogId = findCatalogModelId(modelGroups, sessionModelId, activeProvider);
    if (!catalogId) return true; // unknown model: fail open
    for (const g of modelGroups) {
      for (const m of g.models) {
        if (m.id === catalogId) {
          return m.supportsExtendedThinking !== false;
        }
      }
    }
    return true; // unknown model: fail open
  }, [currentSession?.model, modelGroups, activeProvider]);

  const handleReasoningSelect = useCallback(async (effort: string | null) => {
    if (!currentSession?.session_id || !effort) return;
    try {
      await updateSessionReasoningEffort(currentSession.session_id, effort);
    } catch {
      // silently ignore
    }
  }, [currentSession, updateSessionReasoningEffort]);

  // ── Skills multi-selection ─────────────────────────────────────────────
  const skills = useSkillStore((s) => s.skills);
  const loadSkills = useSkillStore((s) => s.loadSkills);
  const updateSessionSkills = useSessionStore((s) => s.updateSessionSkills);
  const currentSessionId = useSessionStore((s) => s.currentSessionId);
  const sessions = useSessionStore((s) => s.sessions);

  const activeItem = sessions.find((s) => s.session_id === currentSessionId);
  const sessionSkills: string[] | null =
    activeItem !== undefined
      ? (activeItem.skills ?? null)
      : (currentSession?.skills ?? null);
  const activeSessionId = currentSessionId ?? currentSession?.session_id;

  const isDefault = sessionSkills === null;

  const selectedSkillValues: string[] = isDefault
    ? skills.map(s => s.dir_name || s.name)
    : (sessionSkills ?? []);

  const skillOptionGroups = useMemo(() => {
    const groups: Record<string, { value: string; label: string; description?: string }[]> = {};
    for (const skill of skills) {
      const cat = skill.category || 'General';
      if (!groups[cat]) groups[cat] = [];
      groups[cat].push({
        value: skill.dir_name || skill.name,
        label: skill.label || skill.name,
        description: skill.description,
      });
    }
    return Object.keys(groups).sort().map(header => ({
      header,
      items: groups[header],
    }));
  }, [skills]);

  const handleSkillsChange = useCallback(async (selected: string[]) => {
    if (!activeSessionId) return;
    try {
      await updateSessionSkills(activeSessionId, selected);
    } catch {
      // silently ignore
    }
  }, [activeSessionId, updateSessionSkills]);

  const handleSkillsOpen = useCallback(() => {
    if (skills.length === 0) loadSkills();
  }, [skills.length, loadSkills]);

  const skillsTriggerLabel = (() => {
    if (!skills.length) return t('session_skills.panel_title', { ns: 'common' });
    return t('session_skills.count', { ns: 'common', count: selectedSkillValues.length, total: skills.length });
  })();

  const sendByCtrlEnter = settings?.send_key === 'ctrl+enter';
  const hasInput = input.trim().length > 0 || pendingFiles.length > 0;
  const sendMode = busy ? (settings?.busy_input_mode ?? 'interrupt') : undefined;
  // Allow sending while busy if mode is interrupt, queue, or steer
  const busyAllowsSend = !!(busy && sendMode && (sendMode === 'interrupt' || sendMode === 'queue' || sendMode === 'steer'));

  // Derive last compression time: prefer persisted session field (survives page
  // refresh), fall back to scanning live messages' _compression metadata (SSE).
  const lastCompressionTime = useMemo(() => {
    const fromSession = currentSession?.last_compression_time;
    if (fromSession && fromSession > 0) return fromSession;
    let latest = 0;
    for (const msg of messages) {
      if (msg._compression && msg._compression.compression_time > latest) {
        latest = msg._compression.compression_time;
      }
    }
    return latest > 0 ? latest : null;
  }, [currentSession?.last_compression_time, messages]);

  // Resolve displayed model: session model → settings default → 'Model'.
  // A session model persisted by the backend (state.db model__webui) is
  // authoritative even when the live catalog no longer lists it: the send
  // path uses that value, so substituting another model here would misreport
  // which model the session actually runs (issue #55).
  const allModelIds = useMemo(() => {
    const ids = new Set<string>();
    for (const g of modelGroups) {
      for (const m of g.models) {
        if (m.id) ids.add(m.id);
      }
    }
    return ids;
  }, [modelGroups]);
  // Final fallback: the first model from any provider group the catalog
  // returns.  Used when neither session.model nor settings.model points to a
  // model in the loaded catalog (format mismatch, stale provider, or missing
  // settings).  Mirrors the WelcomeState pattern in MainContent.tsx:71-87,
  // but lives inside the composer so the chat view (which does not pass
  // defaultModelId) also gets a preselected model.
  const firstCatalogModelId = useMemo(() => {
    for (const g of modelGroups) {
      if (g.models?.[0]?.id) return g.models[0].id;
    }
    return '';
  }, [modelGroups]);
  // User's explicit pick (overrides effectiveModel for display + onSend).
  // Declared before the availability derivation below because a pick also
  // dismisses the "configured default unavailable" warning: once the user has
  // chosen another model for this conversation, the broken default is no
  // longer what will be sent.  The picker calls handleModelSelect →
  // setSelectedModelId(...) so the trigger label updates immediately even
  // when the underlying session can't persist the change yet (placeholder
  // sessions in welcome state have no backend row → POST /api/session/update
  // would 404). Parent is notified via onModelChange so the selection
  // survives the first send.
  const [selectedModelId, setSelectedModelId] = useState<string | null>(null);
  const sessionId = currentSession?.session_id;
  // A pick belongs to the conversation it was made in.  Switching sessions
  // (including welcome → real promotion, which replaces the pending session)
  // must not leak it into another conversation or keep suppressing that
  // conversation's unavailable-default warning.
  useEffect(() => {
    setSelectedModelId(null);
  }, [sessionId]);
  const isPendingNewSession = !!sessionId?.startsWith('new-local-');
  const sessionModel = currentSession?.model ?? '';
  const settingsModel = settings?.model ?? '';
  // settings.model and the catalog's default_model are the CLI-shaped
  // config.yaml values (usually bare or namespaced), while every catalog id
  // is @provider:model.  Map such a value onto the catalog identity so the
  // picker highlights the same model; when several providers offer the id,
  // the active provider's group wins.
  const catalogIdFor = useCallback((value: string): string => {
    if (!value) return '';
    if (allModelIds.has(value)) return value;
    const bare = bareModelId(value);
    // A namespaced config value ("anthropic/claude-opus-4.6") also matches
    // the group whose provider id is that namespace (mirrors the backend's
    // normalize_model_prefix).
    const slash = value.indexOf('/');
    const nsPrefix = slash >= 0 ? value.slice(0, slash).toLowerCase() : '';
    const nsRest = slash >= 0 ? value.slice(slash + 1) : '';
    const active = activeProvider.toLowerCase();
    let fallback = '';
    for (const g of modelGroups) {
      for (const m of g.models) {
        if (!m.id?.startsWith('@')) continue;
        const modelBare = bareModelId(m.id);
        const matches = modelBare === bare
          || (nsPrefix && nsRest && g.provider_id?.toLowerCase() === nsPrefix && modelBare === nsRest);
        if (!matches) continue;
        if (active && g.provider_id?.toLowerCase() === active) return m.id;
        if (!fallback) fallback = m.id;
      }
    }
    // Cold catalog: keep the raw value until groups arrive.
    return fallback || (allModelIds.size === 0 ? value : '');
  }, [allModelIds, modelGroups, activeProvider]);
  const settingsCatalogModel = catalogIdFor(settingsModel);
  // The configured default (config.yaml `model.default`) exactly as config
  // stores it.  It keeps its raw form even when the catalog no longer offers
  // it: the footer must name the model the user configured, never another
  // provider's same-named entry (issue #44).
  const configuredDefaultModel = (defaultModelFromCatalog || settingsModel || '').trim();
  // The same value mapped onto the catalog identity the picker shows (empty
  // when the catalog does not offer it).
  const configuredDefaultCatalogId = catalogIdFor(configuredDefaultModel);
  // The model this conversation runs: the configured default for a new
  // conversation (the welcome state starts exactly that), the session's own
  // model for an existing one.  A welcome placeholder's model is a snapshot
  // taken when the placeholder was created (possibly before settings
  // loaded), not an explicit user choice — deriving the display from the
  // live configured default keeps it in step with what handleWelcomeSend
  // actually sends (issue #44).  The session's stored identity is
  // authoritative (issue #55) — never substitute another catalog entry for
  // it here.
  const conversationModel = isPendingNewSession
    ? configuredDefaultModel
    : (sessionModel || configuredDefaultModel);
  // `sameModelId` normalizes the `@provider:` hint and the vendor namespace,
  // so a stored identity matches the raw configured value.
  const isConfiguredDefault = !!conversationModel
    && sameModelId(conversationModel, configuredDefaultModel);
  // Whether the warning talks about the *default* model or about the model
  // this conversation runs.  The distinction is contextual, not by value: an
  // existing session runs the model the user picked for it, so calling that
  // "the default model" is misleading even when the two happen to be equal.
  const conversationRunsConfiguredDefault = isPendingNewSession || !sessionModel;
  // A pick of the configured default itself keeps the warning; any other
  // pick — including the same trailing model name on a different provider —
  // makes it obsolete, because that pick is the route that will be sent.
  // The picker's id for the configured default is its catalog identity
  // (`@provider:model`), which the backend also uses for the injected
  // unavailable entry, so both spellings must count as "not another model".
  const userPickedOtherModel = !!selectedModelId
    && selectedModelId !== configuredDefaultModel
    && selectedModelId !== configuredDefaultCatalogId;
  // Availability of the conversation's own model.  The catalog reports the
  // configured default's availability; a session that runs another model
  // needs its own verdict, so the backend is asked directly (issue #44
  // follow-up: after the provider's API key was removed the session used to
  // fall back to the next available model without saying anything).
  const sessionAvailability = useModelAvailability(
    isPendingNewSession ? '' : sessionModel,
  );
  // The catalog's verdict applies to the configured default; the backend's
  // verdict applies to the model the session runs.  `null` means unknown —
  // only an explicit `false` marks a model as unusable.
  const conversationAvailable = isPendingNewSession
    ? defaultModelAvailable
    : (sessionAvailability?.available
        ?? (isConfiguredDefault ? defaultModelAvailable : null));
  const conversationProviderHasKey = isPendingNewSession
    ? defaultModelProviderHasKey
    : (sessionAvailability?.provider_has_key
        ?? (isConfiguredDefault ? defaultModelProviderHasKey : null));
  // Keep the conversation's model visible (and warn) when its provider
  // stopped offering it or its API key was removed.  The model is never
  // replaced by another one — a conversation must not silently switch
  // models (issue #44 follow-up).
  const showUnavailable = conversationAvailable === false
    && !!conversationModel
    && !userPickedOtherModel;
  // The provider group disappears together with a deleted key; the backend
  // reports that state explicitly so the footer can explain the empty picker.
  const showDefaultKeyMissing = showUnavailable
    && conversationProviderHasKey === false;
  // model__webui NULL (issue #55): the session has no model identity, and the
  // backend rejects chat start until the user picks one.  Show the
  // placeholder instead of impersonating the session with settings/default.
  const sessionModelInvalid = Boolean(currentSession?.model_invalid);
  // A session with no routable model identity cannot start a chat turn
  // (issue #55).  Block prompts until a model is picked, but keep slash
  // commands available so /model can repair the session.
  const isSlashCommand = input.trim().startsWith('/');
  const modelBlocksSend = sessionModelInvalid && !isSlashCommand;
  const canSend = hasInput && (!busy || busyAllowsSend) && !modelBlocksSend;
  const effectiveModel = sessionModelInvalid
    ? ''
    : showUnavailable
      ? conversationModel
      : !isPendingNewSession && sessionModel
        ? sessionModel
        // New conversation (or a session with no model): fall back to the
        // configured default's catalog identity (the welcome state sends
        // exactly that model), then to settings.model, then to the
        // default/first catalog model.  A value that resolves to no catalog
        // entry is skipped — otherwise the picker would highlight an
        // unrelated provider (e.g. settings.model defaults to "anthropic/..."
        // while only DeepSeek is configured).
        : (configuredDefaultCatalogId
            || settingsCatalogModel
            || (defaultModelId && allModelIds.has(defaultModelId)
                ? defaultModelId
                : firstCatalogModelId));
  const activeDisplayModelId = selectedModelId ?? effectiveModel;
  // The id the picker must mark as selected.  A stored session model may be
  // in a form the catalog does not list literally (a legacy bare name, or a
  // value that predates the `@provider:model` convention); the picker
  // compares ids literally, so resolve it to the catalog entry.  This also
  // maps the unavailable configured default onto the entry injected for it.
  const pickerModelId = useMemo(
    () => findCatalogModelId(modelGroups, activeDisplayModelId, activeProvider) ?? activeDisplayModelId,
    [modelGroups, activeDisplayModelId, activeProvider],
  );
  // Show the bare model name: "@provider:model" keeps its full remainder
  // (which may itself be namespaced, e.g. "@nous:anthropic/claude-opus-4.6");
  // namespaced ids keep the historical last-segment label.
  const displayModelBase = pickerModelId
    ? pickerModelId.startsWith('@') && pickerModelId.includes(':')
      ? stripProviderHint(pickerModelId)
      : pickerModelId.split('/').pop() ?? pickerModelId
    : 'Model';
  const displayModel = showUnavailable
    ? `${displayModelBase} (${t('composer.model_unavailable')})`
    : displayModelBase;

  // A model pick that the backend refused to save.  Shown under the input so
  // the failure is visible instead of leaving the picker showing a model the
  // session does not actually run.
  const [modelSaveError, setModelSaveError] = useState<string | null>(null);

  // A model pick belongs to the session that was active when it was made.
  // Reset it on session switch (including placeholder → real promotion) so
  // the trigger reflects the new session's model and model_invalid state.
  useEffect(() => {
    setSelectedModelId(null);
    setModelSaveError(null);
  }, [currentSession?.session_id]);

  // Invalidate + reload the shared catalog when the providers gate
  // transitions (configured toggles between true / false). Without this,
  // the user who first opened the chat with no providers (empty catalog
  // cached as ready by the failed fetch) would never see a real model list
  // after configuring a provider — they'd have to reload the page. Skipping
  // the initial null state avoids a spurious reset on first mount before
  // the boot check resolves.
  const gateConfigured = useProvidersGateStore((s) => s.configured);
  useEffect(() => {
    if (gateConfigured !== null) {
      invalidateModels();
      void loadModels();
    }
  }, [gateConfigured, invalidateModels, loadModels]);

  const handleModelSelect = useCallback(async (modelId: string | null) => {
    if (!modelId) return;
    // Always reflect the user's pick in the trigger label immediately
    // (selectedModelId overrides effectiveModel in display), and notify the
    // parent so the choice is honored on first send in welcome state.
    setSelectedModelId(modelId);
    setModelSaveError(null);
    onModelChange?.(modelId);
    // Persist via SDK API only when we have a real backend session.
    // Welcome-state placeholder sessions have no backend row yet — POSTing
    // /api/session/update returns 404 and spams the console. The pick will
    // land on the real session after the first send + promotePendingToReal.
    const sid = currentSession?.session_id;
    if (!sid || sid.startsWith('new-local-')) return;
    try {
      await updateSessionModel(sid, modelId);
    } catch (err) {
      // The pick did not reach the backend, so the session still runs the
      // old model.  Say so and fall back to the session's real model in the
      // trigger — otherwise the picker claimed a model the session does
      // not use.
      setModelSaveError((err as Error)?.message || t('composer.modelSaveFailed'));
      setSelectedModelId(null);
    }
  }, [currentSession, updateSessionModel, onModelChange, t]);

  // Wrapper for the model chip's popover: gate first, then load models.
  // Lets the user see the gate dialog (with "Configure providers" CTA) when
  // they click an empty-state chip, instead of opening a popover that just
  // shows "No models available".
  const handleModelMenuOpen = useCallback(async () => {
    let outcome: 'passed' | 'navigated' = 'passed';
    try {
      outcome = await gateProviders();
    } catch {
      outcome = 'passed';
    }
    if (outcome !== 'passed') return;
    loadModels();
  }, [loadModels]);

  // Auto-resize textarea
  useEffect(() => {
    const textarea = textareaRef.current;
    if (!textarea) return;
    textarea.style.height = 'auto';
    const h = Math.min(textarea.scrollHeight, 200);
    textarea.style.height = h + 'px';
    textarea.style.overflowY = h >= 200 ? 'auto' : 'hidden';
  }, [input]);

  const handleSubmit = useCallback(async () => {
    if (!canSend) return;
    const text = input.trim();
    if (!text && pendingFiles.length === 0) return;

    // Gate: refuse to send until at least one model provider is configured.
    // Catches slash commands, paste, drop, voice transcripts — every path
    // flows through handleSubmit, so a single check is sufficient.
    let outcome: 'passed' | 'navigated' = 'passed';
    try {
      outcome = await gateProviders();
    } catch {
      // Dialog or check threw — fail open.
      outcome = 'passed';
    }
    if (outcome !== 'passed') return;

    setInput('');
    if (textareaRef.current) {
      textareaRef.current.style.height = 'auto';
    }

    // Slash commands (/help, /status, /model, etc.) are read-only queries
    // that don't affect the LLM context — never interrupt a running stream.
    const isSlash = text.startsWith('/');
    const mode = (busy && !isSlash) ? (settings?.busy_input_mode ?? 'interrupt') : undefined;
    onSend(text, pendingFiles.length > 0 ? pendingFiles.map(f => f.name) : undefined, mode);
  }, [canSend, input, pendingFiles, onSend, busy, settings?.busy_input_mode]);

  const handleKeyDown = useCallback((e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    // Check for IME composition
    if (e.nativeEvent.isComposing) return;

    // ── Slash command dropdown keyboard handling ──
    if (slashOpen) {
      if (e.key === 'ArrowDown') {
        e.preventDefault();
        setSlashSelectedIndex((i) => Math.min(i + 1, flatCommandCount - 1));
        return;
      }
      if (e.key === 'ArrowUp') {
        e.preventDefault();
        setSlashSelectedIndex((i) => Math.max(i - 1, 0));
        return;
      }
      if (e.key === 'Enter' || e.key === 'Tab') {
        e.preventDefault();
        const flat = flattenMatching(matchingGroups);
        if (flat.length > 0) {
          const idx = Math.min(slashSelectedIndex, flat.length - 1);
          const cmd = flat[idx];
          const displayName = cmd.displayName || cmd.name;

          const lastSlashPos = input.lastIndexOf('/');
          const afterSlash = input.slice(lastSlashPos + 1);

          // Enter when the user has already typed what completion would
          // produce → close dropdown and submit as-is (don't overwrite).
          // For example: /memory approve a1b2c3d4 should submit, not
          // replace with just /memory.  But /model clau should still
          // complete to /model claude-opus-4-8.
          const completionTarget = displayName.split('|')[0].trim();
          if (
            e.key === 'Enter' &&
            (afterSlash === completionTarget || afterSlash.startsWith(completionTarget + ' '))
          ) {
            setSlashOpen(false);
            setSlashFilter('');
            handleSubmit();
            return;
          }

          // Replace /partial with /command-name
          const beforeSlash = input.slice(0, input.lastIndexOf('/'));
          const afterCursor = input.slice(cursorPos);
          const newValue = beforeSlash + '/' + displayName + ' ' + afterCursor;
          setInput(newValue);
          setSlashOpen(false);
          setSlashFilter('');
          const newCursorPos = beforeSlash.length + displayName.length + 2; // +2 for / and space
          setTimeout(() => {
            textareaRef.current?.setSelectionRange(newCursorPos, newCursorPos);
            textareaRef.current?.focus();
          }, 0);
        } else {
          // No matching commands — close dropdown.
          // On Enter, also submit the current input normally.
          setSlashOpen(false);
          setSlashFilter('');
          if (e.key === 'Enter') {
            handleSubmit();
          }
        }
        return;
      }
      if (e.key === 'Escape') {
        e.preventDefault();
        setSlashOpen(false);
        return;
      }
    }

    const isEnter = e.key === 'Enter';
    const shouldSend = sendByCtrlEnter ? (isEnter && (e.ctrlKey || e.metaKey)) : (isEnter && !e.shiftKey);

    if (shouldSend) {
      e.preventDefault();
      handleSubmit();
    } else if (e.key === 'Escape' && busy) {
      e.preventDefault();
      onCancel();
    }
  }, [sendByCtrlEnter, handleSubmit, busy, onCancel, slashOpen, input, cursorPos, matchingGroups, flatCommandCount, flattenMatching, slashSelectedIndex]);

  const handleDrop = useCallback((e: React.DragEvent) => {
    e.preventDefault();
    setIsDragOver(false);
    const files = Array.from(e.dataTransfer.files);
    files.forEach((file) => {
      useChatStore.getState().addPendingFile(file);
    });
  }, []);

  const handleDragOver = useCallback((e: React.DragEvent) => {
    e.preventDefault();
    setIsDragOver(true);
  }, []);

  const handleDragLeave = useCallback(() => {
    setIsDragOver(false);
  }, []);

  const handlePaste = useCallback(async (e: React.ClipboardEvent) => {
    const items = Array.from(e.clipboardData.items);
    for (const item of items) {
      if (item.kind === 'file') {
        e.preventDefault();
        const file = item.getAsFile();
        if (file) {
          useChatStore.getState().addPendingFile(file);
        }
      }
    }
  }, []);

  const handleFileSelect = useCallback((e: React.ChangeEvent<HTMLInputElement>) => {
    const files = Array.from(e.target.files || []);
    files.forEach((file) => {
      useChatStore.getState().addPendingFile(file);
    });
    if (fileInputRef.current) {
      fileInputRef.current.value = '';
    }
  }, []);

  const handleAttachClick = useCallback(() => {
    fileInputRef.current?.click();
  }, []);

  const handleRemoveFile = useCallback((index: number) => {
    useChatStore.getState().removePendingFile(index);
  }, []);

  if (cardVisible) return null;

  return (
    <div
      className={`composer-wrap ${className ?? ''} ${isDragOver ? 'drag-over' : ''} ${sessionModelInvalid ? 'composer-wrap--model-invalid' : ''}`.trim()}
      onDrop={handleDrop}
      onDragOver={handleDragOver}
      onDragLeave={handleDragLeave}
    >
      {/* Slash command autocomplete dropdown */}
      {slashOpen && (
        <div style={{ position: 'relative' }}>
          <SlashCommandDropdown
            groups={matchingGroups}
            selectedIndex={slashSelectedIndex}
            onSelect={(cmd: SlashCommandItem) => {
              let displayName = cmd.displayName || cmd.name;
              // If there are multiple args (pipe-separated), use only the first
              const pipeIdx = displayName.indexOf('|');
              if (pipeIdx > 0) displayName = displayName.slice(0, pipeIdx);
              const beforeSlash = input.slice(0, input.lastIndexOf('/'));
              const afterCursor = input.slice(cursorPos);
              const newValue = beforeSlash + '/' + displayName + ' ' + afterCursor;
              setInput(newValue);
              setSlashOpen(false);
              setSlashFilter('');
              const newCursorPos = beforeSlash.length + displayName.length + 2;
              setTimeout(() => {
                textareaRef.current?.setSelectionRange(newCursorPos, newCursorPos);
                textareaRef.current?.focus();
              }, 0);
            }}
            onMouseEnterIndex={setSlashSelectedIndex}
          />
        </div>
      )}

      <div className="composer-box">
        {/* Drop hint - only visible when dragging */}
        {isDragOver && (
          <div className="drop-hint">
            <Icon name="upload" size={32} />
            {t('composer.drop_files')}
          </div>
        )}
        
        {/* Attach tray */}
        <input
          ref={fileInputRef}
          type="file"
          multiple
          accept="image/*,text/*,application/pdf,.md,.py,.js,.ts,.yaml,.yml,.toml,.csv,.sh,.txt,.log,.env"
          style={{ display: 'none' }}
          onChange={handleFileSelect}
        />
        
        <div className={`attach-tray ${pendingFiles.length > 0 ? 'has-files' : ''}`}>
          {pendingFiles.map((file, index) => (
            <div key={index} className="attach-chip">
              <Icon name="attach_file" size={18} />
              <span>{file.name}</span>
              <button onClick={() => handleRemoveFile(index)}>×</button>
            </div>
          ))}
        </div>
        
        {/* Textarea — wrapped so scrollbar is clipped to rounded top corners */}
        <div className="composer-textarea-wrap">
          <textarea
            ref={textareaRef}
            className="composer-textarea no-focus-ring"
          rows={1}
          placeholder={placeholderText ?? t('composer.placeholder')}
          value={input}
          onFocus={() => {
            const sid = currentSession?.session_id;
            if (sid) markSessionSeen(sid);
          }}
          onChange={(e) => {
            const value = e.target.value;
            const pos = e.target.selectionStart ?? value.length;
            setInput(value);
            setCursorPos(pos);

            // Detect slash at word boundary: start of input or preceded by whitespace
            const beforeCursor = value.slice(0, pos);
            const lastSlashIdx = (() => {
              let idx = beforeCursor.lastIndexOf('/');
              if (idx === -1) return -1;
              if (idx === 0 || /\s/.test(beforeCursor[idx - 1])) return idx;
              return -1;
            })();

            if (lastSlashIdx >= 0) {
              const partial = beforeCursor.slice(lastSlashIdx + 1);
              // Show dropdown for slash in command position;
              // matchCommands handles both command-name and arg-level filtering.
              // Only open if there are actual matches to avoid blocking
              // normal typing after a completed /command.
              const matched = matchCommands(partial);
              if (matched.length > 0) {
                setSlashOpen(true);
                setSlashFilter(partial);
                setSlashSelectedIndex(0);
              } else {
                setSlashOpen(false);
                setSlashFilter('');
              }
            } else {
              setSlashOpen(false);
              setSlashFilter('');
            }
          }}
          onKeyDown={handleKeyDown}
          onPaste={handlePaste}
          disabled={cardVisible}
          />
        </div>

        {/* Model identity error — the backend rejects chat start for a session
            with no routable model (issue #55).  M3 error supporting text:
            body-small, error color, icon + text so color is not the only
            signal, announced to assistive tech as an alert. */}
        {sessionModelInvalid && (
          <div className="composer-model-error" role="alert">
            <Icon name="warning" size={18} />
            <span>{t('composer.modelRequired')}</span>
          </div>
        )}

        {/* The model pick was not saved — the session still runs its previous
            model.  Same M3 error supporting text as the identity error
            above; without it the failure was swallowed and the picker kept
            claiming the unsaved pick. */}
        {modelSaveError && (
          <div className="composer-model-error" role="alert">
            <Icon name="warning" size={18} />
            <span>{modelSaveError}</span>
          </div>
        )}

        {/* The model this conversation uses is no longer offered by its
            provider — most often because the provider's API key was removed,
            which makes the picker show few/no models.  Explain why instead of
            leaving an apparently broken empty chip. */}
        {showUnavailable && (
          <div className="composer-model-warning" role="status">
            <Icon name="warning" size={14} />
            <span>
              {showDefaultKeyMissing
                ? (conversationRunsConfiguredDefault
                    ? t('composer.default_model_key_missing')
                    : t('composer.current_model_key_missing'))
                : t('composer.model_not_offered')}
            </span>
          </div>
        )}

        {/* Footer */}
        <div className="composer-footer">
          <div className="composer-left">
            {/* Voice input button — Web Speech API */}
            {voiceSupported && (
              <button
                className={`icon-btn${voiceListening ? ' voice-active' : ''}`}
                onClick={handleVoiceToggle}
                title={voiceListening ? t('composer.voiceStop') : t('composer.voiceStart')}
                disabled={cardVisible}
              >
                <Icon name="mic" size={18} fill={voiceListening ? 1 : 0} />
              </button>
            )}
            <button
              className="icon-btn"
              onClick={handleAttachClick}
              title={t('composer.attach')}
              disabled={cardVisible}
            >
              <Icon name="attach_file" size={18} />
            </button>

            {/* Model */}
            <SingleSelection
              value={pickerModelId}
              trigger={
                <Icon name="monitor" size={18} />
              }
              triggerLabel={displayModel}
              optionGroups={modelGroups.map(g => ({
                header: g.provider,
                items: g.models.map(m => ({
                  value: m.id,
                  label: m.unavailable
                    ? `${m.label} (${t('composer.model_unavailable')})`
                    : m.label,
                  description: m.id,
                })),
              }))}
              onSelect={handleModelSelect}              loading={modelsLoading}
              onOpen={handleModelMenuOpen}
              onCancelLoading={cancelModelsLoad}
              emptyText="No models available"
              header="Model"
            />

            {/* Reasoning */}
            <SingleSelection
              value={effectiveReasoningEffort}
              trigger={
                <Icon name="bolt" size={18} />
              }
              triggerLabel={t('reasoning.label')}
              disabled={!currentModelSupportsThinking}
              options={REASONING_EFFORT_LEVELS.map(l => ({ value: l, label: t(`reasoning.${l}`) }))}
              onSelect={handleReasoningSelect}              header={t('reasoning.label')}
            />

            {/* Personality */}
            <SingleSelection
              value={effectivePersonality}
              trigger={
                <Icon name="person" size={18} />
              }
              triggerLabel={effectivePersonality || 'Personality'}
              options={personalities.map(p => ({ value: p.name, label: p.name, description: p.description || '' }))}
              onSelect={handlePersonalitySelect}              header="Personality"
              showNone
            />

            {/* Workspace */}
            {!workspaceDisabled && (
              <SingleSelection
                value={currentWorkspacePath || null}
                trigger={
                  <Icon name="folder_open" size={18} />
                }
                triggerLabel={currentWorkspacePath ? effectiveWorkspaceName : 'Workspace'}
                options={workspaces
                  .filter((ws: any) => !(isWebUISession && ws.external))
                  .map((ws: any) => ({
                    value: ws.path,
                    label: ws.external ? `${ws.name}(EXT)` : ws.name,
                  }))}
                onSelect={handleSelectWorkspace}                header="Workspace"
                emptyText="No workspaces added"
              />
            )}

            {/* Skills — multi-selection popover */}
            <MultiSelection
              selectedValues={selectedSkillValues}
              onChange={handleSkillsChange}
              trigger={
                <Icon name="layers" size={18} />
              }
              triggerLabel={skillsTriggerLabel}
              triggerClass="icon-btn"
              optionGroups={skillOptionGroups}
              onOpen={handleSkillsOpen}
              emptyText={t('session_skills.no_skills', { ns: 'common', defaultValue: 'No skills installed' })}
              header={t('session_skills.panel_title', { ns: 'common', defaultValue: 'Session Skills' })}
            />

            {/* Session approval indicator — shield icon, colored when active */}
            <ApprovalIndicator />

            <ContextUsageIndicator usage={lastUsage} session={currentSession} lastCompressionTime={lastCompressionTime} streaming={busy} />
          </div>

          {/* Mode selector — between model chip and send button */}
          <ModeSelector sessionId={currentSession?.session_id ?? null} />

          <div className="composer-right">
            {/* Streaming with no input text: show cancel button instead of send.
                As soon as the user starts typing, switch back to send so they can
                queue/steer/interrupt while the agent is running.
                The tooltip states the button's scope: it interrupts the turn
                only — subagents keep running. Stopping everything lives in
                the session actions dropdown. */}
            {busy && !input.trim() ? (
              <button
                className="cancel-btn"
                onClick={onCancel}
                title={t('sessions.stop_turn_tooltip', { ns: 'common' })}
                aria-label={t('composer.stop')}
              >
                <Icon name="stop" size={14} fill={1} />
              </button>
            ) : (
              <button
                className="send-btn"
                onClick={handleSubmit}
                title={t('composer.send')}
                disabled={!canSend}
              >
                <Icon name="arrow_upward" size={18} />
              </button>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
