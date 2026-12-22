import { describe, it, expect, beforeEach, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import GateAuraPanel from '@/components/sidebar/GateAuraPanel';
import GateAuraOverview from '@/components/gateaura/GateAuraOverview';
import GateAuraA2ADetail from '@/components/gateaura/GateAuraA2ADetail';
import { useGateAuraStore } from '@/stores/useGateAuraStore';
import { gateauraService } from '@/services/api';
import type { GateAuraA2AAgent, GateAuraA2AInbound } from '@/types';

vi.mock('@/services/api', () => ({
  gateauraService: {
    snapshot: vi.fn(),
    refresh: vi.fn(),
    toolCalls: vi.fn(),
    registerA2A: vi.fn(),
    unregisterA2A: vi.fn(),
    setA2AAgentToken: vi.fn(),
  },
}));

vi.mock('@/stores/wsManager', () => ({
  wsManager: {
    addNotifyListener: vi.fn(() => () => {}),
  },
}));

function makeInbound(overrides: Partial<GateAuraA2AInbound> = {}): GateAuraA2AInbound {
  return {
    enabled: true,
    autoRegister: true,
    topology: 'sidecar',
    agentName: 'leap-aide-abc12345',
    port: 9900,
    publicUrl: 'http://gateway.corp.local:9900',
    hasToken: true,
    cardState: 'ok',
    cardMessage: '',
    registrationState: 'registered',
    errorCode: '',
    errorMessage: '',
    checkedAt: '2026-12-21T00:00:00.000Z',
    registeredAt: '2026-12-21T00:00:00.000Z',
    ...overrides,
  };
}

function makeAgent(overrides: Partial<GateAuraA2AAgent> = {}): GateAuraA2AAgent {
  return {
    id: 'leap-aide-abc12345',
    url: 'http://gateway.corp.local:9900',
    agentCardUrl: 'http://gateway.corp.local:9900/.well-known/agent-card.json',
    description: 'LeapAide edge A2A agent',
    auth: { type: 'bearer', hasToken: true },
    card: { name: 'Hermes Agent', version: '1.0.0', description: 'Edge' },
    probe: {
      state: 'healthy',
      lastCheckedAt: '2026-12-21T00:00:00.000Z',
      consecutiveFailures: 0,
      lastError: '',
    },
    owner: { channel: 'api', mine: true },
    tags: ['leap-aide'],
    metadata: { source: 'leap-aide', topology: 'sidecar' },
    createdAt: '2026-12-21T00:00:00.000Z',
    updatedAt: '2026-12-21T00:00:00.000Z',
    ...overrides,
  };
}

beforeEach(() => {
  vi.clearAllMocks();
  useGateAuraStore.setState({
    configured: true,
    baseUrl: 'http://192.168.1.201:8790',
    profile: 'default',
    servers: [],
    a2aAgents: [makeAgent()],
    a2aInbound: makeInbound(),
    selectedServerId: null,
    selectedA2AAgentId: null,
    loading: false,
    sourceErrors: { targets: null, events: null, a2aAgents: null },
  });
});

describe('GateAuraOverview — A2A inbound card & controls', () => {
  it('shows self A2A inbound status, publicUrl, agent name, and registration state', () => {
    render(<GateAuraOverview />);
    expect(screen.getByText('gateaura.a2a_inbound_title')).toBeInTheDocument();
    expect(screen.getByText('leap-aide-abc12345')).toBeInTheDocument();
    expect(screen.getByText('http://gateway.corp.local:9900')).toBeInTheDocument();
    // Test i18n stub returns defaultValue when no GateAura translation bundle is loaded.
    expect(screen.getByText('registered')).toBeInTheDocument();
  });

  it('shows clear error when A2A_PUBLIC_URL is missing', () => {
    useGateAuraStore.setState({
      a2aInbound: makeInbound({
        publicUrl: '',
        registrationState: 'failed',
        errorCode: 'missing_public_url',
        errorMessage: 'A2A_PUBLIC_URL is required before registering',
      }),
    });
    render(<GateAuraOverview />);
    expect(screen.getByText('failed')).toBeInTheDocument();
    expect(
      screen.getByText('A2A_PUBLIC_URL is required before registering'),
    ).toBeInTheDocument();
  });

  it('triggers manual register and unregister actions', async () => {
    vi.mocked(gateauraService.registerA2A).mockResolvedValue({
      ok: true,
      a2aInbound: makeInbound(),
    });
    vi.mocked(gateauraService.unregisterA2A).mockResolvedValue({
      ok: true,
      a2aInbound: makeInbound({ registrationState: 'unregistered' }),
    });
    vi.mocked(gateauraService.snapshot).mockResolvedValue({
      configured: true,
      baseUrl: 'http://192.168.1.201:8790',
      profile: 'default',
      servers: [],
      a2aAgents: [],
      a2aInbound: makeInbound({ registrationState: 'unregistered' }),
      gateway: useGateAuraStore.getState().gateway,
      health: useGateAuraStore.getState().health,
      events: [],
      sourceErrors: { targets: null, events: null, a2aAgents: null },
      fetchedAt: null,
      loading: false,
    });

    render(<GateAuraOverview />);
    fireEvent.click(screen.getByRole('button', { name: 'gateaura.a2a_register' }));
    await waitFor(() => expect(gateauraService.registerA2A).toHaveBeenCalledTimes(1));

    fireEvent.click(screen.getByRole('button', { name: 'gateaura.a2a_unregister' }));
    await waitFor(() => expect(gateauraService.unregisterA2A).toHaveBeenCalledTimes(1));
  });
});

describe('GateAuraPanel & GateAuraA2ADetail — A2A agents catalog', () => {
  it('replaces Coming soon with real A2A agents list, count, and dot status', () => {
    render(<GateAuraPanel />);
    const header = screen.getByText('gateaura.a2a_agents');
    expect(screen.getByText('1')).toBeInTheDocument();
    fireEvent.click(header);

    expect(screen.queryByText('gateaura.a2a_empty')).not.toBeInTheDocument();
    expect(screen.getByText('leap-aide-abc12345')).toBeInTheDocument();
    expect(screen.getByTitle('healthy')).toBeInTheDocument();
  });

  it('shows graceful unsupported notice when GateAura lacks A2A API', () => {
    useGateAuraStore.setState({
      a2aAgents: [],
      sourceErrors: { targets: null, events: null, a2aAgents: 'unsupported' },
    });
    render(<GateAuraPanel />);
    fireEvent.click(screen.getByText('gateaura.a2a_agents'));
    expect(screen.getByText('gateaura.a2a_unsupported')).toBeInTheDocument();
  });

  it('renders read-only A2A agent detail without exposing any plaintext token', () => {
    useGateAuraStore.setState({ selectedA2AAgentId: 'leap-aide-abc12345' });
    render(<GateAuraA2ADetail />);
    expect(screen.getAllByText('leap-aide-abc12345').length).toBeGreaterThan(0);
    expect(screen.getByText('http://gateway.corp.local:9900')).toBeInTheDocument();
    expect(
      screen.getByText('http://gateway.corp.local:9900/.well-known/agent-card.json'),
    ).toBeInTheDocument();
    expect(screen.getByText('gateaura.a2a_auth_bearer_set')).toBeInTheDocument();
  });

  it('auto-opens write-only token input on auth rejection and saves it', async () => {
    vi.mocked(gateauraService.setA2AAgentToken).mockResolvedValue({
      ok: true,
      agentId: 'peer-401',
      hasLocalToken: true,
    });
    useGateAuraStore.setState({
      a2aAgents: [
        makeAgent({
          id: 'peer-401',
          probe: {
            state: 'unhealthy',
            lastCheckedAt: '2026-12-21T00:00:00.000Z',
            consecutiveFailures: 2,
            lastError: 'HTTP 401 unauthorized',
          },
        }),
      ],
      selectedA2AAgentId: 'peer-401',
    });

    render(<GateAuraA2ADetail />);
    const input = screen.getByPlaceholderText('gateaura.a2a_local_token_placeholder');
    expect(input).toHaveAttribute('type', 'password');
    fireEvent.change(input, { target: { value: 'tok-from-user' } });
    fireEvent.click(screen.getByRole('button', { name: 'gateaura.a2a_local_token_save' }));
    await waitFor(() =>
      expect(gateauraService.setA2AAgentToken).toHaveBeenCalledWith('peer-401', 'tok-from-user'),
    );
    expect(screen.getByText('gateaura.a2a_local_token_saved')).toBeInTheDocument();
  });
});
