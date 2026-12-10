import { beforeEach, describe, expect, it, vi } from 'vitest';
import { useGateAuraStore } from '@/stores/useGateAuraStore';
import { gateauraService } from '@/services/api';
import { wsManager } from '@/stores/wsManager';
import type {
  GateAuraGateway,
  GateAuraHealth,
  GateAuraServer,
  GateAuraSnapshot,
} from '@/types';

vi.mock('@/services/api', () => ({
  gateauraService: {
    snapshot: vi.fn(),
    refresh: vi.fn(),
    toolCalls: vi.fn(),
  },
}));

vi.mock('@/stores/wsManager', () => ({
  wsManager: {
    addNotifyListener: vi.fn(() => () => {}),
  },
}));

function makeServer(
  id: string,
  overrides: Partial<GateAuraServer> = {},
): GateAuraServer {
  return {
    id,
    type: 'mcp',
    typeLabel: 'Streamable HTTP',
    endpoint: `http://${id}.example/mcp`,
    probe: {
      state: 'healthy',
      protocolEra: 'legacy',
      lastCheckedAt: '2026-12-04T00:00:00.000Z',
      consecutiveFailures: 0,
      lastError: '',
      reason: '',
    },
    ...overrides,
  };
}

function makeGateway(overrides: Partial<GateAuraGateway> = {}): GateAuraGateway {
  return {
    configured: true,
    serverName: 'agent_bus',
    url: 'http://192.168.1.200:8788/mcp',
    host: '192.168.1.200:8888',
    installed: false,
    installedByProfile: { default: true },
    state: 'succeeded',
    message: '',
    hermesStatus: {
      status: 'connected',
      connected: true,
      disabled: false,
      tools: 18,
      error: '',
    },
    ...overrides,
  };
}

function makeHealth(overrides: Partial<GateAuraHealth> = {}): GateAuraHealth {
  return {
    bus: {
      url: 'http://192.168.1.200:8790',
      state: 'ok',
      message: '',
      checkedAt: '2026-12-04T00:00:00.000Z',
    },
    gateway: {
      url: 'http://192.168.1.200:8788/mcp',
      state: 'ok',
      message: '',
      checkedAt: '2026-12-04T00:00:00.000Z',
    },
    ...overrides,
  };
}

function makeSnapshot(
  overrides: Partial<GateAuraSnapshot> = {},
): GateAuraSnapshot {
  return {
    configured: true,
    baseUrl: 'http://192.168.1.200:8790',
    profile: 'default',
    servers: [makeServer('alpha')],
    gateway: makeGateway(),
    health: makeHealth(),
    events: [],
    sourceErrors: { targets: null, events: null },
    fetchedAt: '2026-12-04T00:00:00.000Z',
    loading: false,
    ...overrides,
  };
}

function resetStore() {
  useGateAuraStore.setState({
    gateauraTabActive: false,
    initialized: false,
    configured: false,
    baseUrl: '',
    profile: null,
    servers: [],
    gateway: {
      configured: false,
      serverName: 'agent_bus',
      url: '',
      host: '',
      installed: false,
      installedByProfile: {},
      state: 'idle',
      message: '',
      hermesStatus: null,
    },
    health: {
      bus: { url: '', state: 'unknown', message: '', checkedAt: '' },
      gateway: { url: '', state: 'unknown', message: '', checkedAt: '' },
    },
    events: [],
    sourceErrors: { targets: null, events: null },
    fetchedAt: null,
    loading: false,
    error: null,
    selectedServerId: null,
    pendingSnapshot: null,
    toolCalls: {},
    toolCallsLoading: false,
    toolCallsError: null,
  });
}

describe('useGateAuraStore', () => {
  beforeEach(() => {
    resetStore();
    vi.clearAllMocks();
  });

  it('resolves the gateway installed flag from installedByProfile', () => {
    useGateAuraStore.getState().applySnapshot(makeSnapshot(), false);
    const gateway = useGateAuraStore.getState().gateway;
    expect(gateway.installed).toBe(true);
    expect(gateway.hermesStatus?.status).toBe('connected');
    expect(gateway.serverName).toBe('agent_bus');
  });

  it('keeps URL health independent of the Hermes runtime status', () => {
    useGateAuraStore.getState().applySnapshot(
      makeSnapshot({
        gateway: makeGateway({
          hermesStatus: {
            status: 'failed',
            connected: false,
            disabled: false,
            tools: 0,
            error: 'failed to send message',
          },
        }),
        health: makeHealth(),
      }),
      false,
    );

    const state = useGateAuraStore.getState();
    expect(state.health.bus.state).toBe('ok');
    expect(state.health.gateway.state).toBe('ok');
    expect(state.gateway.hermesStatus?.status).toBe('failed');
  });

  it('applies a failed URL health state', () => {
    useGateAuraStore.getState().applySnapshot(
      makeSnapshot({
        health: makeHealth({
          gateway: {
            url: 'http://192.168.1.200:8788/mcp',
            state: 'failed',
            message: 'Connection refused',
            checkedAt: '2026-12-04T00:00:00.000Z',
          },
        }),
      }),
      false,
    );

    expect(useGateAuraStore.getState().health.gateway.state).toBe('failed');
    expect(useGateAuraStore.getState().health.bus.state).toBe('ok');
  });

  it('marks the gateway not installed for a profile without the entry', () => {
    useGateAuraStore.getState().applySnapshot(
      makeSnapshot({
        gateway: makeGateway({ installedByProfile: { other: true } }),
      }),
      false,
    );
    expect(useGateAuraStore.getState().gateway.installed).toBe(false);
  });

  it('buffers a WS snapshot until the REST snapshot supplies the profile', () => {
    const wsSnapshot = makeSnapshot({ profile: null });
    useGateAuraStore.getState().applySnapshot(wsSnapshot, true);

    expect(useGateAuraStore.getState().servers).toEqual([]);
    expect(useGateAuraStore.getState().pendingSnapshot).not.toBeNull();

    useGateAuraStore.getState().applySnapshot(
      makeSnapshot({ gateway: makeGateway({ installedByProfile: {} }) }),
      false,
    );

    const state = useGateAuraStore.getState();
    expect(state.profile).toBe('default');
    expect(state.gateway.installed).toBe(true);
    expect(state.pendingSnapshot).toBeNull();
  });

  it('clears the selection when the selected server disappears', () => {
    useGateAuraStore.setState({ selectedServerId: 'alpha' });
    useGateAuraStore
      .getState()
      .applySnapshot(makeSnapshot({ servers: [] }), false);
    expect(useGateAuraStore.getState().selectedServerId).toBeNull();
  });

  it('initializes once and loads the snapshot when the panel activates', async () => {
    vi.mocked(gateauraService.snapshot).mockResolvedValue(makeSnapshot());

    useGateAuraStore.getState().setGateAuraTabActive(true);
    await vi.waitFor(() => {
      expect(useGateAuraStore.getState().loading).toBe(false);
    });

    expect(wsManager.addNotifyListener).toHaveBeenCalledTimes(1);
    expect(gateauraService.snapshot).toHaveBeenCalledTimes(1);

    useGateAuraStore.getState().setGateAuraTabActive(false);
    useGateAuraStore.getState().setGateAuraTabActive(true);
    await vi.waitFor(() => {
      expect(gateauraService.snapshot).toHaveBeenCalledTimes(2);
    });
    expect(wsManager.addNotifyListener).toHaveBeenCalledTimes(1);
  });

  it('caches tool calls per server', async () => {
    vi.mocked(gateauraService.toolCalls).mockResolvedValue({
      serverId: 'alpha',
      installed: true,
      items: [
        {
          id: 1,
          sessionId: 's1',
          toolName: 'mcp__agent_bus__alpha_search',
          ts: 1,
          input: '{"command":"ls"}',
          content: 'hello',
          preview: 'hello',
        },
      ],
    });

    await useGateAuraStore.getState().loadToolCalls('alpha');
    await useGateAuraStore.getState().loadToolCalls('alpha');

    expect(gateauraService.toolCalls).toHaveBeenCalledTimes(1);
    expect(useGateAuraStore.getState().toolCalls.alpha).toHaveLength(1);
  });
});
