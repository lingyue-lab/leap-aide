/**
 * The composer's Stop button must state its scope: it interrupts only the
 * main turn — subagents keep running and their results still arrive
 * (issue #121 rework; stopping everything is the dropdown's stop-all item).
 *
 * The tooltip therefore carries `sessions.stop_turn_tooltip` in both
 * shipped locales instead of the bare "Stop generating" label.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import ChatComposer from '@/components/chat/ChatComposer';
import { useSessionStore } from '@/stores/useSessionStore';
import { useSettingsStore } from '@/stores/useSettingsStore';
import { useProvidersGateStore } from '@/stores/useProvidersGateStore';
import { useModelsStore } from '@/stores/useModelsStore';
import i18n from '@/i18n/config';

// Busy is a precondition of the stop button, not the behaviour under test:
// force it on instead of driving the whole StreamManager/WebSocket path.
vi.mock('@/utils/sessionBusy', () => ({
  useIsBusy: () => true,
  getIsSessionBusy: () => true,
  getDelegateChildrenStatus: vi.fn(async () => ({ running_count: 0, total_count: 0 })),
}));

vi.mock('@/services/api', async () => {
  const actual = await vi.importActual<any>('@/services/api');
  return {
    ...actual,
    modelsService: {
      getModels: vi.fn(() => Promise.resolve({ groups: [] })),
      getModelAvailability: vi.fn(() =>
        Promise.resolve({ model: '', provider: '', available: null, provider_has_key: null }),
      ),
    },
    personalityService: { getAll: vi.fn(() => Promise.resolve([])) },
  };
});

vi.mock('@/components/common/ApprovalIndicator', () => ({ default: () => null }));
vi.mock('@/components/chat/ContextUsageIndicator', () => ({ default: () => null }));

describe('ChatComposer — stop button scope tooltip', () => {
  beforeEach(() => {
    // Known-configured providers so gateProviders() passes without opening
    // the configure dialog (mirrors ChatComposer.default-model tests).
    useProvidersGateStore.setState({
      configured: true,
      checkedAt: Date.now(),
      lastErrorStatus: null,
    });
    useModelsStore.getState().cancel();
    useModelsStore.setState({ data: null, status: 'idle', error: null, fetchedAt: null });
    useSettingsStore.setState({
      settings: { model: 'anthropic/claude-opus-4.6' } as any,
    });
    useSessionStore.setState({
      sessions: [],
      currentSessionId: 'sess-1',
      currentSession: {
        session_id: 'sess-1',
        title: 'Test',
        model: 'anthropic/claude-opus-4.6',
        messages: [],
        created_at: 0,
      } as any,
      pendingNewSession: null,
    });
    vi.stubGlobal(
      'fetch',
      vi.fn(() => Promise.resolve(new Response('{}', { status: 200 }))),
    );
  });

  afterEach(async () => {
    vi.unstubAllGlobals();
    await i18n.changeLanguage('en');
  });

  it('labels the stop button with the turn-only scope (en)', async () => {
    render(<ChatComposer onSend={() => {}} onCancel={() => {}} />);

    const stop = await screen.findByTitle('Stop this turn (subagents keep running)');
    expect(stop).toHaveClass('cancel-btn');
  });

  it('labels the stop button with the turn-only scope (zh-CN)', async () => {
    await i18n.changeLanguage('zh-CN');
    render(<ChatComposer onSend={() => {}} onCancel={() => {}} />);

    const stop = await screen.findByTitle('停止当前回合（子代理继续运行）');
    expect(stop).toHaveClass('cancel-btn');
  });
});
