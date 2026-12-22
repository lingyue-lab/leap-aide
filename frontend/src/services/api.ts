// API 基础封装
const API_BASE = '';

export interface ApiError {
  message: string;
  status?: number;
}

export async function api<T>(
  endpoint: string,
  options?: RequestInit
): Promise<T> {
  const response = await fetch(`${API_BASE}${endpoint}`, {
    ...options,
    headers: {
      'Content-Type': 'application/json',
      ...options?.headers,
    },
    credentials: 'include',
  });

  if (!response.ok) {
    let message = `HTTP ${response.status}`;
    try {
      const error = await response.json();
      message = error.error || error.message || message;
    } catch {
      // Ignore JSON parse errors
    }
    const err = new Error(message) as Error & { status: number };
    err.status = response.status;
    throw err;
  }

  return response.json();
}

// Chat API 服务
export const chatService = {
  dispatchCommand: async (sessionId: string, message: string, signal?: AbortSignal) => {
    return api<{
      action: 'direct' | 'proceed';
      content?: string;
      session_update?: Record<string, unknown>;
      message?: string;
      mode?: string;
      original_msg?: string;
    }>('/api/chat/dispatch', {
      method: 'POST',
      body: JSON.stringify({ session_id: sessionId, message }),
      ...(signal ? { signal } : {}),
    });
  },

  startChat: async (sessionId: string, message: string, model: string, workspace?: string, attachments?: string[], mode?: string, signal?: AbortSignal, originalMsg?: string) => {
    // B.1 — backend may return the freshly created session inline so the
    // frontend can promote its welcome-state placeholder in a single
    // round-trip instead of GETting /api/session.  Optional for backwards
    // compatibility with older backend builds.
    return api<{
      stream_id?: string;
      queued?: boolean;
      steered?: boolean;
      steer_fallback?: string;
      queue_position?: number;
      queue_length?: number;
      session?: import('@/types').Session;
    }>('/api/chat/start', {
      method: 'POST',
      body: JSON.stringify({
        session_id: sessionId,
        message,
        model,
        workspace,
        attachments,
        ...(mode ? { mode } : {}),
        ...(originalMsg ? { original_msg: originalMsg } : {}),
      }),
      ...(signal ? { signal } : {}),
    });
  },

  createSessionStreamConnection: (sessionId: string): EventSource => {
    // Connects to the session-based SSE endpoint keyed by session_id.
    // Supports both main and subagent sessions with independent streams.
    const url = `/api/chat/session/stream/replay?session_id=${encodeURIComponent(sessionId)}`;
    return new EventSource(url, { withCredentials: true });
  },

  checkStreamStatus: async (streamId: string) => {
    return api<{ active: boolean; session_id?: string }>(
      `/api/chat/stream/status?stream_id=${encodeURIComponent(streamId)}`
    );
  },

  cancelStream: async (streamId: string) => {
    // Use GET with query param (routes.py line 1048-1053)
    return api(`/api/chat/cancel?stream_id=${encodeURIComponent(streamId)}`);
  },

  clearQueue: async (sessionId: string) => {
    return api(`/api/chat/queue?session_id=${encodeURIComponent(sessionId)}&action=clear`);
  },

  getGoalStatus: async (sessionId: string) => {
    return api<{ goal: string | null; status?: string; turns_used?: number; max_turns?: number; subgoals?: number; subgoal_texts?: string[]; paused_reason?: string }>(`/api/goal/status?session_id=${encodeURIComponent(sessionId)}`);
  },
};

// Session API 服务
export const sessionService = {
  getSessions: async () => {
    return api<{ sessions: Array<{ session_id: string; title: string; created_at: number; pinned?: boolean }> }>(
      '/api/sessions'
    );
  },

  getSession: async (sessionId: string) => {
    return api<{ session: import('@/types').Session }>(
      `/api/session?session_id=${encodeURIComponent(sessionId)}`
    );
  },

  createSession: async () => {
    return api<{ session: import('@/types').Session }>('/api/session', {
      method: 'POST',
    });
  },

  renameSession: async (sessionId: string, title: string) => {
    return api('/api/session/rename', {
      method: 'POST',
      body: JSON.stringify({ session_id: sessionId, title }),
    });
  },

  deleteSession: async (sessionId: string) => {
    return api('/api/session/delete', {
      method: 'POST',
      body: JSON.stringify({ session_id: sessionId }),
    });
  },

  pinSession: async (sessionId: string, pinned: boolean) => {
    return api('/api/session/pin', {
      method: 'POST',
      body: JSON.stringify({ session_id: sessionId, pinned }),
    });
  },

  clearSession: async (sessionId: string) => {
    return api('/api/session/clear', {
      method: 'POST',
      body: JSON.stringify({ session_id: sessionId }),
    });
  },

  updateModel: async (sessionId: string, model: string, reasoningEffort?: string | null) => {
    return api<{ session: import('@/types').Session }>('/api/session/update', {
      method: 'POST',
      body: JSON.stringify({ session_id: sessionId, model, reasoning_effort: reasoningEffort }),
    });
  },

  markSessionSeen: async (sessionId: string, msgCount: number) => {
    return api<{ ok: boolean }>('/api/session/seen', {
      method: 'POST',
      body: JSON.stringify({ session_id: sessionId, msg_count: msgCount }),
    });
  },

  compressSession: async (sessionId: string, focusTopic?: string) => {
    return api<{ ok: boolean; session: import('@/types').Session; summary?: object }>(
      '/api/session/compress',
      {
        method: 'POST',
        body: JSON.stringify({
          session_id: sessionId,
          ...(focusTopic ? { focus_topic: focusTopic } : {}),
        }),
      }
    );
  },

  clearHistory: async (sessionId: string, keepLast = 0) => {
    return api<{ ok: boolean; session_id: string; kept: number }>(
      '/api/session/clear',
      {
        method: 'POST',
        body: JSON.stringify({ session_id: sessionId, keep_last: keepLast }),
      }
    );
  },

  clearDelegates: async (sessionId: string, keepCount = 0) => {
    return api<{ ok: boolean; deleted: number }>(
      '/api/session/clear-delegates',
      {
        method: 'POST',
        body: JSON.stringify({ session_id: sessionId, keep_count: keepCount }),
      }
    );
  },
};

// Workspace API 服务
export const workspaceService = {
  listDir: async (path: string) => {
    return api<import('@/types').DirEntry>(
      `/api/workspace/list?path=${encodeURIComponent(path)}`
    );
  },

  readFile: async (path: string) => {
    const response = await fetch(
      `/api/workspace/file?path=${encodeURIComponent(path)}`,
      { credentials: 'include' }
    );
    if (!response.ok) throw new Error('Failed to read file');
    return response.text();
  },

  saveFile: async (path: string, content: string) => {
    return api('/api/workspace/file', {
      method: 'POST',
      body: JSON.stringify({ path, content }),
    });
  },

  createFile: async (path: string, isDir: boolean = false) => {
    return api('/api/workspace/new', {
      method: 'POST',
      body: JSON.stringify({ path, is_dir: isDir }),
    });
  },

  moveFile: async (src: string, dst: string) => {
    return api('/api/workspace/move', {
      method: 'POST',
      body: JSON.stringify({ src, dst }),
    });
  },

  deleteFile: async (path: string) => {
    return api('/api/workspace/delete', {
      method: 'POST',
      body: JSON.stringify({ path }),
    });
  },

  getInfo: async (path: string) => {
    return api<import('@/types').WorkspaceInfo>(
      `/api/workspace/info?path=${encodeURIComponent(path)}`
    );
  },
};

// Settings API service
export const settingsService = {
  getSettings: async () => {
    return api<import('@/types').Settings>('/api/settings');
  },

  saveSettings: async (settings: Partial<import('@/types').Settings>) => {
    return api('/api/settings', {
      method: 'POST',
      body: JSON.stringify(settings),
    });
  },

  /**
   * Persist the default model to the active profile's config.yaml.
   * The backend resolves the WebUI `@provider:model` form before writing;
   * never write that form to config.yaml directly.
   */
  setDefaultModel: async (model: string) => {
    return api<{ ok: boolean; model: string }>('/api/default-model', {
      method: 'POST',
      body: JSON.stringify({ model }),
    });
  },
};

// Models API 服务
export const modelsService = {
  getModels: async (init?: RequestInit) => {
    return api<import('@/types').ModelsResponse>('/api/models', init);
  },
  /**
   * Availability of a single model id.  The catalog only reports the
   * configured default's availability; a conversation that runs another
   * model needs its own verdict so the UI can warn instead of silently
   * switching to a different model.
   */
  getModelAvailability: async (model: string) => {
    return api<import('@/types').ModelAvailability>(
      `/api/models/availability?model=${encodeURIComponent(model)}`,
    );
  },
};

// Config file API 服务
export const configFileService = {
  getRaw: async (): Promise<string> => {
    const res = await fetch('/api/config/raw', { credentials: 'include' });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    return res.text();
  },
  saveRaw: async (content: string): Promise<void> => {
    const res = await fetch('/api/config/raw', {
      method: 'POST',
      credentials: 'include',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ content }),
    });
    const data = await res.json();
    if (!data.ok) throw new Error(data.error || 'Save failed');
  },
};

// Providers API 服务
export const providersService = {
  getProviders: async (): Promise<{ providers: import('@/types').Provider[]; active_provider: string | null }> => {
    return api('/api/providers');
  },

  setKey: async (
    provider: string,
    apiKey: string
  ): Promise<{
    ok: boolean;
    error?: string;
    /** Non-blocking notice: the key was saved but could not be verified. */
    warning?: string;
    /** True when a live model-list fetch actually ran for this save. */
    validated?: boolean;
    /** Model count returned by the verification fetch (when validated + ok). */
    models_count?: number;
  }> => {
    return api('/api/providers', {
      method: 'POST',
      body: JSON.stringify({ provider, api_key: apiKey }),
    });
  },

  deleteKey: async (provider: string): Promise<{ ok: boolean; error?: string }> => {
    return api('/api/providers/delete', {
      method: 'POST',
      body: JSON.stringify({ provider }),
    });
  },
};

// Approval API 服务
export const approvalService = {
  getPending: async (sessionId: string) => {
    return api<{ pending?: import('@/types').ApprovalRequest; pending_count?: number }>(
      `/api/approval/pending?session_id=${encodeURIComponent(sessionId)}`
    );
  },

  respond: async (sessionId: string, choice: 'once' | 'session' | 'always' | 'deny', approvalId?: string | null) => {
    // `applied` is false when the backend had no entry left to resolve —
    // the respond was a no-op on an approval that had already died.
    // The field is optional so older backends (no `applied` key) still
    // type-check; callers treat a missing value as "applied".
    return api<{ ok: boolean; applied?: boolean }>('/api/approval/respond', {
      method: 'POST',
      body: JSON.stringify({
        session_id: sessionId,
        choice,
        approval_id: approvalId,
      }),
    });
  },

  getSessionApproved: async (sessionId: string) => {
    return api<import('@/types').SessionApprovedResponse>(
      `/api/approval/session-approved?session_id=${encodeURIComponent(sessionId)}`
    );
  },

  revoke: async (sessionId: string, patternKey: string) => {
    return api<{ ok: boolean; revoked: string }>('/api/approval/revoke', {
      method: 'POST',
      body: JSON.stringify({
        session_id: sessionId,
        pattern_key: patternKey,
      }),
    });
  },
};

// Clarify API 服务
export const clarifyService = {
  getPending: async (sessionId: string) => {
    return api<{ pending?: import('@/types').ClarifyRequest }>(
      `/api/clarify/pending?session_id=${encodeURIComponent(sessionId)}`
    );
  },

  respond: async (sessionId: string, response: string, clarifyId?: string | null) => {
    return api('/api/clarify/respond', {
      method: 'POST',
      body: JSON.stringify({
        session_id: sessionId,
        response,
        clarify_id: clarifyId,
      }),
    });
  },
};

// Personality API 服务
export const personalityService = {
  getAll: async () => {
    const result = await api<{ personalities: import('@/types').Personality[] }>('/api/personalities');
    return result.personalities;
  },

  set: async (sessionId: string, name: string) => {
    return api<{ ok: boolean; personality: string | null; prompt: string }>('/api/personality/set', {
      method: 'POST',
      body: JSON.stringify({
        session_id: sessionId,
        name,
      }),
    });
  },
};

// Cron/Tasks API 服务
export const cronService = {
  list: async () => {
    return api<{ jobs: import('@/types').CronJob[] }>('/api/crons');
  },

  create: async (job: import('@/types').CronCreateRequest) => {
    return api<{ ok: boolean; job: import('@/types').CronJob }>('/api/crons/create', {
      method: 'POST',
      body: JSON.stringify(job),
    });
  },

  update: async (jobId: string, updates: Record<string, unknown>) => {
    return api('/api/crons/update', {
      method: 'POST',
      body: JSON.stringify({ job_id: jobId, ...updates }),
    });
  },

  delete: async (jobId: string) => {
    return api('/api/crons/delete', {
      method: 'POST',
      body: JSON.stringify({ job_id: jobId }),
    });
  },

  run: async (jobId: string) => {
    return api('/api/crons/run', {
      method: 'POST',
      body: JSON.stringify({ job_id: jobId }),
    });
  },

  pause: async (jobId: string) => {
    return api('/api/crons/pause', {
      method: 'POST',
      body: JSON.stringify({ job_id: jobId }),
    });
  },

  resume: async (jobId: string) => {
    return api('/api/crons/resume', {
      method: 'POST',
      body: JSON.stringify({ job_id: jobId }),
    });
  },

  getOutput: async (jobId: string) => {
    return api<{ output: string }>('/api/crons/output', {
      method: 'POST',
      body: JSON.stringify({ id: jobId }),
    });
  },
};

// Toolsets API service
export const toolsetsService = {
  list: async () => {
    return api<{ toolsets: Record<string, Record<string, unknown>> }>('/api/toolsets');
  },
};

// Skills API 服务
export const skillsService = {
  list: async () => {
    return api<{ skills: import('@/types').Skill[] }>('/api/skills');
  },

  getContent: async (name: string, file?: string) => {
    const params = new URLSearchParams({ name });
    if (file) params.append('file', file);
    return api<{ content: string; linked_files?: Record<string, string> }>(
      `/api/skills/content?${params.toString()}`
    );
  },

  save: async (name: string, content: string, category?: string) => {
    return api('/api/skills/save', {
      method: 'POST',
      body: JSON.stringify({ name, content, category }),
    });
  },

  delete: async (name: string) => {
    return api('/api/skills/delete', {
      method: 'POST',
      body: JSON.stringify({ name }),
    });
  },

  getFiles: async (name: string) => {
    return api<{ tree: import('@/types').SkillFileNode[]; skill_dir: string }>(
      `/api/skills/files?${new URLSearchParams({ name })}`
    );
  },

  saveFile: async (name: string, filePath: string, content: string) => {
    return api<{ ok: boolean }>(
      `/api/skills/content`,
      {
        method: 'POST',
        body: JSON.stringify({ name, file: filePath, content }),
      }
    );
  },

  deleteFile: async (name: string, filePath: string) => {
    return api<{ ok: boolean }>('/api/skills/file/delete', {
      method: 'POST',
      body: JSON.stringify({ name, file: filePath }),
    });
  },

  createFile: async (name: string, filePath: string, content?: string, isDir?: boolean) => {
    return api<{ ok: boolean; path: string; is_dir: boolean }>('/api/skills/file/create', {
      method: 'POST',
      body: JSON.stringify({ name, file: filePath, content: content || '', is_dir: isDir || false }),
    });
  },

  renameFile: async (name: string, oldPath: string, newPath: string) => {
    return api<{ ok: boolean; old_path: string; new_path: string }>('/api/skills/file/rename', {
      method: 'POST',
      body: JSON.stringify({ name, old_file: oldPath, new_file: newPath }),
    });
  },

  importDir: async (
    skillName: string,
    category: string | undefined,
    files: { path: string; file: File }[],
    overwrite = false
  ): Promise<{ ok?: boolean; name?: string; file_count?: number; conflict?: boolean }> => {
    const formData = new FormData();
    formData.append('skill_name', skillName);
    if (category) formData.append('category', category);
    formData.append('overwrite', overwrite ? 'true' : 'false');
    files.forEach(({ path, file }, i) => {
      formData.append(`file_${i}`, file);
      formData.append(`path_${i}`, path);
    });
    const response = await fetch('/api/skills/import', {
      method: 'POST',
      body: formData,
      credentials: 'include',
    });
    const data = await response.json().catch(() => ({}));
    if (response.status === 409 && data.conflict) {
      return { conflict: true, name: data.name };
    }
    if (!response.ok) {
      throw { message: data.message || `HTTP ${response.status}`, status: response.status };
    }
    return data;
  },
};

// Slash-command API 服务
export const slashCommandsService = {
  list: async () => {
    return api<import('@/types').SlashCommandsResponse>('/api/slash-commands');
  },
};

// GateAura panel API 服务
export const gateauraService = {
  snapshot: async () =>
    api<import('@/types').GateAuraSnapshot>('/api/gateaura/snapshot'),

  refresh: async () =>
    api<{ status: string }>('/api/gateaura/refresh', { method: 'POST' }),

  toolCalls: async (serverId: string, limit = 30) =>
    api<import('@/types').GateAuraToolCallsResponse>(
      `/api/gateaura/servers/${encodeURIComponent(serverId)}/tool-calls?limit=${limit}`,
    ),

  registerA2A: async () =>
    api<import('@/types').GateAuraA2AActionResponse>('/api/gateaura/a2a/register', {
      method: 'POST',
    }),

  unregisterA2A: async () =>
    api<import('@/types').GateAuraA2AActionResponse>('/api/gateaura/a2a/unregister', {
      method: 'POST',
    }),

  setA2AAgentToken: async (agentId: string, token: string) =>
    api<{ ok: boolean; agentId: string; hasLocalToken: boolean }>(
      `/api/gateaura/a2a/agents/${encodeURIComponent(agentId)}/token`,
      { method: 'POST', body: JSON.stringify({ token }) },
    ),
};

// Memory API 服务
export const memoryService = {
  get: async (): Promise<import('@/types').MemoryData> => {
    const raw = await api<{
      memory: string;
      user: string;
      memory_mtime: number | null;
      user_mtime: number | null;
    }>('/api/memory');
    return {
      user_memory: {
        section: 'memory',
        content: raw.user ?? '',
        updated_at: raw.user_mtime ?? undefined,
      },
      project_memory: {
        section: 'project',
        content: raw.memory ?? '',
        updated_at: raw.memory_mtime ?? undefined,
      },
    };
  },

  write: async (section: 'memory' | 'project', content: string) => {
    // backend uses 'memory' for MEMORY.md and 'user' for USER.md
    const backendSection = section === 'project' ? 'memory' : 'user';
    return api('/api/memory/write', {
      method: 'POST',
      body: JSON.stringify({ section: backendSection, content }),
    });
  },
};


