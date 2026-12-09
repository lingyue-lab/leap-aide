import { create } from 'zustand';
import { gateauraService } from '@/services/api';
import { wsManager } from '@/stores/wsManager';
import type {
  GateAuraGateway,
  GateAuraHealth,
  GateAuraServer,
  GateAuraSnapshot,
  GateAuraToolCall,
} from '@/types';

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
  gateway: GateAuraGateway;
  health: GateAuraHealth;
  events: GateAuraSnapshot['events'];
  sourceErrors: GateAuraSnapshot['sourceErrors'];
  fetchedAt: string | null;
  loading: boolean;
  error: string | null;
  selectedServerId: string | null;
  pendingSnapshot: GateAuraSnapshot | null;
  toolCalls: Record<string, GateAuraToolCall[]>;
  toolCallsLoading: boolean;
  toolCallsError: string | null;

  setGateAuraTabActive: (active: boolean) => void;
  init: () => void;
  loadSnapshot: () => Promise<void>;
  applySnapshot: (snapshot: GateAuraSnapshot, fromWs?: boolean) => void;
  selectServer: (serverId: string | null) => void;
  clearSelection: () => void;
  refresh: () => Promise<void>;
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
  gateway: EMPTY_GATEWAY,
  health: EMPTY_HEALTH,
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
    const selected = get().selectedServerId;
    const selectionStillExists = selected
      ? servers.some((server) => server.id === selected)
      : false;
    const pending = fromWs ? null : get().pendingSnapshot;

    set({
      configured: snapshot.configured,
      baseUrl: snapshot.baseUrl,
      profile: effectiveProfile,
      servers,
      gateway,
      health,
      events: snapshot.events ?? [],
      sourceErrors: snapshot.sourceErrors ?? { targets: null, events: null },
      fetchedAt: snapshot.fetchedAt ?? null,
      loading: false,
      error: null,
      selectedServerId: selectionStillExists ? selected : null,
      pendingSnapshot: null,
    });

    if (pending) {
      get().applySnapshot(pending, true);
    }
  },

  selectServer: (serverId) => {
    set({ selectedServerId: serverId, toolCallsError: null });
  },

  clearSelection: () => {
    set({ selectedServerId: null, toolCallsError: null });
  },

  refresh: async () => {
    try {
      await gateauraService.refresh();
    } catch (error) {
      set({ error: errorMessage(error) });
    }
    await get().loadSnapshot();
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
