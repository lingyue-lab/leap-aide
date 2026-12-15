import { describe, it, expect, beforeEach, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import GateAuraPanel from '@/components/sidebar/GateAuraPanel';
import GateAuraOverview from '@/components/gateaura/GateAuraOverview';
import GateAuraDetail from '@/components/gateaura/GateAuraDetail';
import GateAuraHealthNotice from '@/components/gateaura/GateAuraHealthNotice';
import { useGateAuraStore } from '@/stores/useGateAuraStore';
import type {
  GateAuraGateway,
  GateAuraHealth,
  GateAuraServer,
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

function makeGateway(
  overrides: Partial<GateAuraGateway> = {},
): GateAuraGateway {
  return {
    configured: true,
    serverName: 'agent_bus',
    url: 'http://192.168.1.200:8788/mcp',
    host: '',
    installed: true,
    installedByProfile: { default: true },
    state: 'succeeded',
    message: '',
    hermesStatus: {
      status: 'failed',
      connected: false,
      disabled: false,
      tools: 0,
      error: 'failed to send message',
    },
    ...overrides,
  };
}

function makeHealth(overrides: Partial<GateAuraHealth> = {}): GateAuraHealth {
  return {
    bus: {
      url: 'http://192.168.1.201:8790',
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

function makeServer(overrides: Partial<GateAuraServer> = {}): GateAuraServer {
  return {
    id: 'dev0',
    type: 'mcp',
    typeLabel: 'Streamable HTTP',
    endpoint: 'http://192.168.1.200:8888/',
    probe: {
      state: 'not_monitored',
      protocolEra: '',
      lastCheckedAt: '',
      consecutiveFailures: 0,
      lastError: '',
      reason: '',
    },
    ...overrides,
  };
}

function setPanelState({
  gateway = makeGateway(),
  health = makeHealth(),
  servers = [makeServer()],
}: {
  gateway?: GateAuraGateway;
  health?: GateAuraHealth;
  servers?: GateAuraServer[];
} = {}) {
  useGateAuraStore.setState({
    configured: true,
    baseUrl: 'http://192.168.1.201:8790',
    profile: 'default',
    servers,
    gateway,
    health,
    selectedServerId: null,
    loading: false,
    sourceErrors: { targets: null, events: null },
  });
}

beforeEach(() => {
  setPanelState();
});

describe('GateAuraPanel — sidebar', () => {
  it('shows a dot-only probe status in the MCP list', () => {
    render(<GateAuraPanel />);

    // Dot only: the probe label stays as tooltip/a11y text and falls back to
    // the raw state when the test bundle has no GateAura translations.
    expect(screen.getByTitle('not_monitored')).toBeInTheDocument();
    expect(screen.queryByText('not_monitored')).not.toBeInTheDocument();
  });

  it('does not render Agent Bus overall status or endpoint URLs', () => {
    render(<GateAuraPanel />);

    expect(
      screen.queryByText('gateaura.gateway_connected'),
    ).not.toBeInTheDocument();
    expect(screen.queryByText(/192\.168\.1\.201:8790/)).not.toBeInTheDocument();
    expect(
      screen.queryByText(/192\.168\.1\.200:8788\/mcp/),
    ).not.toBeInTheDocument();
  });
});

describe('GateAuraOverview — main area', () => {
  it('shows the gateway online when both URLs answer, even if the Hermes MCP client failed', () => {
    setPanelState({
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
    });

    render(<GateAuraOverview />);

    expect(screen.getByText('gateaura.gateway_connected')).toBeInTheDocument();
    expect(
      screen.queryByText('gateaura.gateway_failed'),
    ).not.toBeInTheDocument();
  });

  it('reports a gateway failure with the URL and message', () => {
    setPanelState({
      health: makeHealth({
        gateway: {
          url: 'http://192.168.1.200:8788/mcp',
          state: 'failed',
          message: 'Connection refused',
          checkedAt: '2026-12-04T00:00:00.000Z',
        },
      }),
    });

    render(<GateAuraOverview />);

    expect(screen.getByText('gateaura.gateway_failed')).toBeInTheDocument();
    expect(screen.getByText('Connection refused')).toBeInTheDocument();
    expect(
      screen.getByText('http://192.168.1.200:8788/mcp'),
    ).toBeInTheDocument();
  });

  it('shows both configured endpoints and the gateway entry', () => {
    render(<GateAuraOverview />);

    // The Agent Bus URL appears in the topbar meta and in its card.
    expect(screen.getAllByText('http://192.168.1.201:8790').length).toBeGreaterThan(0);
    expect(
      screen.getByText('http://192.168.1.200:8788/mcp'),
    ).toBeInTheDocument();
    expect(
      screen.getByText('gateaura.already_installed'),
    ).toBeInTheDocument();
  });
});

describe('GateAuraDetail — target detail', () => {
  it('renders fields as cards and omits the recent-events section', () => {
    setPanelState({ gateway: makeGateway({ installed: false }) });
    useGateAuraStore.setState({
      selectedServerId: 'dev0',
      events: [
        {
          id: 'probe:1',
          serverId: 'dev0',
          source: 'probe',
          type: 'threshold_reached',
          severity: 'warning',
          ts: '2026-12-04T00:00:00.000Z',
          detail: 'boom',
        },
      ],
    });

    render(<GateAuraDetail />);

    expect(screen.getByText('gateaura.name')).toBeInTheDocument();
    expect(screen.getByText('gateaura.upstream_endpoint')).toBeInTheDocument();
    expect(screen.getByText('gateaura.probe_status')).toBeInTheDocument();
    expect(screen.getByText('not_monitored')).toBeInTheDocument();
    expect(
      screen.queryByText('gateaura.recent_events'),
    ).not.toBeInTheDocument();
    expect(screen.queryByText('threshold_reached')).not.toBeInTheDocument();
  });
});

describe('GateAuraHealthNotice — target detail', () => {
  it('renders the failed URL and message', () => {
    setPanelState({
      health: makeHealth({
        bus: {
          url: 'http://192.168.1.201:8790',
          state: 'failed',
          message: 'Connection refused',
          checkedAt: '2026-12-04T00:00:00.000Z',
        },
      }),
    });

    render(<GateAuraHealthNotice />);

    expect(screen.getByText('http://192.168.1.201:8790')).toBeInTheDocument();
    expect(screen.getByText('Connection refused')).toBeInTheDocument();
  });

  it('renders nothing when both URLs are healthy', () => {
    const { container } = render(<GateAuraHealthNotice />);

    expect(container).toBeEmptyDOMElement();
  });
});
