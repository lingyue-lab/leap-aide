import { create } from 'zustand';
import { gateauraService } from '@/services/api';
import { wsManager } from '@/stores/wsManager';
import type {
  GateAuraA2AAgent,
  GateAuraA2AInbound,
  GateAuraGateway,
  GateAuraHealth,
  GateAuraServer,
  GateAuraSnapshot,
  GateAuraToolCall,
} from '@/types';

const EMPTY_A2A_INBOUND: GateAuraA2AInbound = {
  enabled: false,
  autoRegister: true,
  topology: 'sidecar',
  agentName: '',
  port: 9900,
  publicUrl: '',
  hasToken: false,
  cardState: 'unknown',
  cardMessage: '',
  registrationState: 'idle',
  errorCode: '',
  errorMessage: '',
  checkedAt: '',
  registeredAt: '',
};

const EMPTY_GATEWAY: GateAuraGateway = {
  configured: false,
  serverName: 'agent_bus',
  url: '',
  host: '',
  installed: false,
  installedByProfile: {},
  state: 'idle',
  message: '',
  hermesStatus: null,
};

const EMPTY_HEALTH: GateAuraHealth = {
  bus: { url: '', state: 'unknown', message: '', checkedAt: '' },
  gateway: { url: '', state: 'unknown', message: '', checkedAt: '' },
};

interface GateAuraState {
  gateauraTabActive: boolean;
  initialized: boolean;
  configured: boolean;
  baseUrl: string;
  profile: string | null;
  servers: GateAuraServer[];
  a2aAgents: GateAuraA2AAgent[];
  a2aInbound: GateAuraA2AInbound;
  gateway: GateAuraGateway;
  health: GateAuraHealth;
  events: GateAuraSnapshot['events'];
  sourceErrors: GateAuraSnapshot['sourceErrors'];
  fetchedAt: string | null;
  loading: boolean;
  error: string | null;
  selectedServerId: string | null;
  selectedA2AAgentId: string | null;
  a2aActionBusy: boolean;
  a2aActionError: string | null;
  pendingSnapshot: GateAuraSnapshot | null;
  toolCalls: Record<string, GateAuraToolCall[]>;
  toolCallsLoading: boolean;
  toolCallsError: string | null;

  setGateAuraTabActive: (active: boolean) => void;
  init: () => void;
  loadSnapshot: () => Promise<void>;
  applySnapshot: (snapshot: GateAuraSnapshot, fromWs?: boolean) => void;
  selectServer: (serverId: string | null) => void;
  selectA2AAgent: (agentId: string | null) => void;
  clearSelection: () => void;
  refresh: () => Promise<void>;
  registerA2A: () => Promise<void>;
  unregisterA2A: () => Promise<void>;
  saveA2AAgentToken: (agentId: string, token: string) => Promise<void>;
  loadToolCalls: (serverId: string, force?: boolean) => Promise<void>;
}

function errorMessage(error: unknown): string {
  if (error && typeof error === 'object' && 'message' in error) {
    return String((error as { message?: unknown }).message ?? error);
  }
  return String(error);
}

const toolCallsInflight = new Set<string>();

export const useGateAuraStore = create<GateAuraState>((set, get) => ({
  gateauraTabActive: false,
  initialized: false,
  configured: false,
  baseUrl: '',
  profile: null,
  servers: [],
  a2aAgents: [],
  a2aInbound: EMPTY_A2A_INBOUND,
  gateway: EMPTY_GATEWAY,
  health: EMPTY_HEALTH,
  events: [],
  sourceErrors: { targets: null, events: null, a2aAgents: null },
  fetchedAt: null,
  loading: false,
  error: null,
  selectedServerId: null,
  selectedA2AAgentId: null,
  a2aActionBusy: false,
  a2aActionError: null,
  pendingSnapshot: null,
  toolCalls: {},
  toolCallsLoading: false,
  toolCallsError: null,

  setGateAuraTabActive: (active) => {
    set({ gateauraTabActive: active });
    if (active) {
      get().init();
      void get().loadSnapshot();
    }
  },

  init: () => {
    if (get().initialized) return;
    set({ initialized: true });
    wsManager.addNotifyListener((event, data) => {
      if (event === 'gateaura_snapshot') {
        get().applySnapshot(data as GateAuraSnapshot, true);
      }
    });
  },

  loadSnapshot: async () => {
    set({ loading: true, error: null });
    try {
      const snapshot = await gateauraService.snapshot();
      get().applySnapshot(snapshot, false);
    } catch (error) {
      set({ loading: false, error: errorMessage(error) });
    }
  },

  applySnapshot: (snapshot, fromWs = false) => {
    const currentProfile = get().profile;
    const profile = snapshot.profile ?? currentProfile;

    // A WS frame can arrive before the first REST snapshot tells us which
    // profile this client is on. Keep it until the profile is known.
    if (fromWs && !profile) {
      set({ pendingSnapshot: snapshot });
      return;
    }

    const effectiveProfile = profile ?? 'default';
    const gateway: GateAuraGateway = {
      ...(snapshot.gateway ?? EMPTY_GATEWAY),
      installed: Boolean(
        snapshot.gateway?.installedByProfile?.[effectiveProfile] ??
          snapshot.gateway?.installed ??
          false,
      ),
    };
    const health = snapshot.health ?? EMPTY_HEALTH;
    const servers = snapshot.servers ?? [];
    const a2aAgents = snapshot.a2aAgents ?? [];
    const a2aInbound = snapshot.a2aInbound ?? EMPTY_A2A_INBOUND;
    const selected = get().selectedServerId;
    const selectionStillExists = selected
      ? servers.some((server) => server.id === selected)
      : false;
    const selectedA2A = get().selectedA2AAgentId;
    const a2aSelectionStillExists = selectedA2A
      ? a2aAgents.some((agent) => agent.id === selectedA2A)
      : false;
    const pending = fromWs ? null : get().pendingSnapshot;

    set({
      configured: snapshot.configured,
      baseUrl: snapshot.baseUrl,
      profile: effectiveProfile,
      servers,
      a2aAgents,
      a2aInbound,
      gateway,
      health,
      events: snapshot.events ?? [],
      sourceErrors: snapshot.sourceErrors ?? { targets: null, events: null, a2aAgents: null },
      fetchedAt: snapshot.fetchedAt ?? null,
      loading: false,
      error: null,
      selectedServerId: selectionStillExists ? selected : null,
      selectedA2AAgentId: a2aSelectionStillExists ? selectedA2A : null,
      pendingSnapshot: null,
    });

    if (pending) {
      get().applySnapshot(pending, true);
    }
  },

  selectServer: (serverId) => {
    set({ selectedServerId: serverId, selectedA2AAgentId: null, toolCallsError: null });
  },

  selectA2AAgent: (agentId) => {
    set({ selectedA2AAgentId: agentId, selectedServerId: null, toolCallsError: null });
  },

  clearSelection: () => {
    set({ selectedServerId: null, selectedA2AAgentId: null, toolCallsError: null });
  },

  refresh: async () => {
    try {
      await gateauraService.refresh();
    } catch (error) {
      set({ error: errorMessage(error) });
    }
    await get().loadSnapshot();
  },

  registerA2A: async () => {
    set({ a2aActionBusy: true, a2aActionError: null });
    try {
      const response = await gateauraService.registerA2A();
      set({ a2aInbound: response.a2aInbound, a2aActionBusy: false });
    } catch (error) {
      set({ a2aActionBusy: false, a2aActionError: errorMessage(error) });
    }
    await get().loadSnapshot();
  },

  unregisterA2A: async () => {
    set({ a2aActionBusy: true, a2aActionError: null });
    try {
      const response = await gateauraService.unregisterA2A();
      set({ a2aInbound: response.a2aInbound, a2aActionBusy: false });
    } catch (error) {
      set({ a2aActionBusy: false, a2aActionError: errorMessage(error) });
    }
    await get().loadSnapshot();
  },

  saveA2AAgentToken: async (agentId, token) => {
    set({ a2aActionBusy: true, a2aActionError: null });
    try {
      const response = await gateauraService.setA2AAgentToken(agentId, token);
      set((state) => ({
        a2aAgents: state.a2aAgents.map((item) =>
          item.id === agentId
            ? { ...item, hasLocalToken: response.hasLocalToken }
            : item,
        ),
        a2aActionBusy: false,
      }));
    } catch (error) {
      set({ a2aActionBusy: false, a2aActionError: errorMessage(error) });
      throw error;
    }
  },

  loadToolCalls: async (serverId, force = false) => {
    if (!force && get().toolCalls[serverId]) return;
    if (toolCallsInflight.has(serverId)) return;
    toolCallsInflight.add(serverId);
    set({ toolCallsLoading: true, toolCallsError: null });
    try {
      const response = await gateauraService.toolCalls(serverId);
      set((state) => ({
        toolCalls: { ...state.toolCalls, [serverId]: response.items },
        toolCallsLoading: false,
      }));
    } catch (error) {
      set({ toolCallsLoading: false, toolCallsError: errorMessage(error) });
    } finally {
      toolCallsInflight.delete(serverId);
    }
  },
}));
