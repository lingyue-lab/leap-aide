// types/session.ts - 会话相关类型定义

export interface Personality {
  name: string;
  description: string;
}

export interface Session {
  session_id: string;
  title: string;
  workspace?: string;
  model?: string;
  /** True when the backend has no persisted WebUI model identity
   *  (state.db model__webui is NULL). The user must pick a model again. */
  model_invalid?: boolean;
  reasoning_effort?: string | null;  // 'minimal'|'low'|'medium'|'high'|'xhigh'|'none'|null
  messages: Message[];
  created_at: number;
  updated_at?: number;
  tool_calls?: ToolCall[];
  active_stream_id?: string | null;
  pending_user_message?: string | null;
  pending_original_message?: string | null;
  pending_user_message_ts?: number | null;
  pending_attachments?: string[];
  pinned?: boolean;
  input_tokens?: number;
  output_tokens?: number;
  estimated_cost?: number | null;
  skills?: string[] | null;
  personality?: string | null;
  service_tier?: string | null;
  message_count?: number;
  last_seen_msg_count?: number | null;
  // Compression lineage (v1 — WebUI-native sessions only)
  _parent_session_id?: string | null;
  _compression_segment_count?: number;
  _lineage_root_id?: string | null;
  _lineage_tip_id?: string | null;
  compression_anchor_visible_idx?: number | null;
  compression_anchor_message_key?: string | null;
  _readonly?: boolean;
  is_subagent_session?: boolean;
  // Persistent compressor data — restores ContextUsageIndicator after page refresh
  context_length?: number;
  last_prompt_tokens?: number;
  threshold_tokens?: number;
  last_compression_time?: number;  // epoch seconds — set by backend on compression
  auto_compress_disabled?: boolean;  // set when auto-compress is ineffective
}

export interface SessionListItem {
  session_id: string;
  title: string;
  created_at: number;
  updated_at?: number;
  pinned?: boolean;
  workspace?: string;
  skills?: string[] | null;
  personality?: string | null;
  reasoning_effort?: string | null;
  service_tier?: string | null;
  message_count?: number;
  last_seen_msg_count?: number | null;
  // Compact identity/usage fields returned by GET /api/sessions — enough to
  // optimistically build a Session stub on selectSession (ms-level topbar
  // switch) before GET /api/session returns the full payload.
  model?: string;
  model_invalid?: boolean;
  context_length?: number;
  last_prompt_tokens?: number;
  threshold_tokens?: number;
  last_compression_time?: number;
  input_tokens?: number;
  output_tokens?: number;
  estimated_cost?: number | null;
  // Gateway session fields (non-WebUI sessions from agent state.db)
  source_tag?: string;
  is_cli_session?: boolean;
  is_subagent_session?: boolean;
  user_id?: string;
  // Active stream indicator — non-null means a backend stream is running for this session
  active_stream_id?: string | null;
  // Compression chain metadata (v1 — WebUI-native sessions only)
  _compression_segment_count?: number;
  _lineage_root_id?: string | null;
  _lineage_tip_id?: string | null;
  _parent_session_id?: string | null;
  _readonly?: boolean;
  _compaction_n?: number;
  // Delegate children (subagent sessions)
  _has_delegate_children?: boolean;
  _delegate_children_count?: number;
  _delegate_running_count?: number;
  // Search result fields
  match_type?: 'title' | 'content';
  match_message_id?: number;
  match_snippet?: string;
}

export interface DelegateChildSession {
  id: string;
  title: string;
  model?: string;
  started_at: number;
  ended_at?: number;
  message_count?: number;
  /** True while the child has a live stream (polled from /children/status). */
  streaming?: boolean;
}

// types/message.ts - 消息相关类型定义

export interface Message {
  id?: number;  // state.db rowid
  role: 'user' | 'assistant' | 'tool';
  content: string | ContentBlock[];
  timestamp?: number;
  timestamp__webui?: number;        // WebUI display timestamp captured during streaming (Unix seconds)
  _live?: boolean;
  /** Estimated output tokens generated so far in the current turn (live estimate, not provider usage). */
  _live_tokens?: number;
  attachments?: string[];
  reasoning?: string;
  tool_call_id?: string;
  tool_name?: string;
  tool_calls?: ToolCallMessage[];
  _compression?: CompressionRecord;  // Attached by streamManager on 'compressed' SSE event
  _queued?: boolean;               // True when message is waiting in the busy-mode queue
  _queue_position?: number;        // 1-based position in the queue
  _steered?: boolean;              // True when message was injected via steer mode
  original_content__webui?: string;  // User's original input when expanded via skill command (WebUI-only)
}

/** Tracks a message waiting in the session's busy-mode queue. */
export interface QueuedMessage {
  position: number;      // 1-based position in queue
  text: string;          // user message text
  attachments?: string[];
}

export interface ToolCallMessage {
  id?: string;
  call_id?: string;
  type?: string;
  function?: {
    name?: string;
    arguments?: string | Record<string, unknown>;
  };
}

export interface ContentBlock {
  type: 'text' | 'image' | 'tool_use' | 'tool_result' | 'thinking' | 'reasoning';
  text?: string;
  thinking?: string;
  reasoning?: string;
  source?: { type: string; media_type: string; data: string };
  name?: string;
  input?: Record<string, unknown>;
  content?: string;
  id?: string;  // tool_call_id for tool_use blocks
}

export interface ToolCall {
  name: string;
  preview: string;
  args: Record<string, unknown>;
  snippet: string;
  done: boolean;
  tid: string;
  is_error?: boolean;
  duration?: number;
}

// types/workspace.ts - 工作区相关类型定义

export interface FileNode {
  name: string;
  path: string;
  is_dir: boolean;
  size?: number;
  modified?: string;
}

export interface Workspace {
  name: string;
  path: string;
  display_name?: string;
  external?: boolean;
  builtin?: boolean;
}

export interface DirEntry {
  entries: FileNode[];
  path: string;
  git?: { branch?: string; modified?: number };
}

export interface GitCommit {
  hash: string;
  author: string;
  date: string;
  message: string;
}

export interface WorkspaceInfo {
  path: string;
  created: string | null;
  total_size: number;
  file_count: number;
  dir_count: number;
  git?: {
    branch: string;
    dirty: number;
    modified: number;
    untracked: number;
    ahead: number;
    behind: number;
    is_git: boolean;
    log: GitCommit[];
  };
}

// types/settings.ts - Settings type definitions

export type SendKey = 'enter' | 'ctrl+enter';
export type Theme = 'system' | 'dark' | 'light';
export type FontSize = 'small' | 'medium' | 'large';

export interface Settings {
  model: string;
  send_key: SendKey;
  theme: Theme;
  language: string;
  font_size: FontSize;
  sound_enabled: boolean;
  notifications_enabled: boolean;
  show_cli_sessions: boolean;
  show_messaging_sessions: boolean;
  show_cron_sessions: boolean;
  check_for_updates: boolean;
  auto_compress_threshold?: string;       // Path 1 — auto-compress by message count
  auto_compress_token_threshold?: string;  // Path 3 — auto-compress by token % of context
  auto_compress_poor_ratio?: string;       // quality gate: remaining ratio > this → "poor" compression
  auto_compress_disable_after?: string;    // quality gate: consecutive poor compressions before disabling auto-compress
  max_compaction_snapshots?: string;       // max archived compaction snapshots to retain
  last_seen_cron_ts?: number;  // DEPRECATED — replaced by last_seen_cron_ts_map
  last_seen_cron_ts_map?: Record<string, number>;  // per-job {job_id: epoch_seconds}
  default_mode?: 'manual' | 'smart' | 'yolo';
  busy_input_mode?: 'interrupt' | 'queue' | 'steer' | 'reject';  // behavior when sending while agent is running
  session_poll_interval_sec?: string;  // frontend session polling interval in seconds
  approval_timeout_sec?: string;        // Approval card auto-dismiss timeout (backend default: 60s)
  clarify_timeout_sec?: string;         // Clarify card auto-dismiss timeout (backend default: 600s)
  observer_tab_cleanup?: 'session' | 'none';  // Chrome tab cleanup after agent session ends
  session_ttl?: string;  // login cookie TTL in seconds (default 86400 = 24h)
  redact_session_view?: boolean;  // redact credentials in the session view, GET /api/session (issue #132)
}

// types/approval.ts - 审批相关类型定义

export interface ApprovalRequest {
  approval_id?: string;
  command?: string;
  description?: string;
  pattern_keys?: string[];
  pattern_key?: string;
  _session_id?: string;
}

export interface ApprovalResponse {
  session_id: string;
  choice: 'once' | 'session' | 'always' | 'deny';
  approval_id?: string | null;
}

export interface SessionApprovedResponse {
  session_approved: string[];
  permanent_approved: string[];
}

export interface RevokeRequest {
  session_id: string;
  pattern_key: string;
}

// types/clarify.ts - 澄清问题相关类型定义

export interface ClarifyRequest {
  question?: string;
  description?: string;
  choices_offered?: string[];
  choices?: string[];
  _session_id?: string;
  clarify_id?: string;
}

export interface ClarifyResponse {
  session_id: string;
  response: string;
}

// types/api.ts - API 响应类型定义

export interface ApiResponse<T> {
  ok: boolean;
  message?: string;
  data?: T;
}

export interface StreamStatusResponse {
  active: boolean;
  session_id?: string;
}

export interface ModelsResponse {
  groups: ModelGroup[];
  default_model?: string;
  /**
   * Whether the configured default appears in the catalog. `null`/undefined
   * means unknown (config-only response, in-flight build, or old disk
   * snapshot) — only an explicit `false` should trigger an unavailable hint.
   */
  default_model_available?: boolean | null;
  /**
   * Whether the default model's provider has a configured API key. `null`
   * when unknown or when the provider does not authenticate with a key
   * (local/OAuth). Only an explicit `false` means the key is missing.
   */
  default_model_provider_has_key?: boolean | null;
  active_provider?: string;
  // Present only when the backend degraded (cold build still in flight or
  // failed): the groups may be stale/partial, so consumers should keep
  // polling instead of treating this as the final catalog.
  building?: boolean;
  config_only?: boolean;
}

export interface ModelGroup {
  provider: string;
  /** Canonical provider id used in `@provider:model` identities. */
  provider_id?: string;
  models: Model[];
}

/**
 * Availability of a single model id (GET /api/models/availability).
 *
 * The catalog only reports the configured default's availability, so an
 * existing session asks the backend about the model its conversation
 * actually uses — a conversation must never silently switch models when its
 * provider stops offering them.
 */
export interface ModelAvailability {
  model: string;
  /** Provider that serves the model ("" when it cannot be determined). */
  provider: string;
  /**
   * Whether the model's provider still offers it. `null` means unknown (no
   * catalog to compare against) — only an explicit `false` is a failure.
   */
  available: boolean | null;
  /**
   * Whether the model's provider has a configured API key. `null` when
   * unknown or when the provider does not authenticate with a key
   * (local/OAuth). Only an explicit `false` means the key is missing.
   */
  provider_has_key: boolean | null;
}

export interface Model {
  id: string;
  label: string;
  supportsExtendedThinking?: boolean;
  /** Injected configured default that the provider no longer offers. */
  unavailable?: boolean;
}

export interface Provider {
  id: string;
  display_name: string;
  has_key: boolean;
  configurable: boolean;
  is_oauth: boolean;
  key_source: 'env_file' | 'env_var' | 'config_yaml' | 'oauth' | 'none';
  auth_error?: string | null;
  /** Last verification result for a saved key (background probe / save-time validation). */
  key_status?: 'ok' | 'auth' | 'network' | 'skipped' | null;
  /** Unix timestamp (seconds) of that result, or null when never checked. */
  key_checked_at?: number | null;
  models: Array<{ id: string; label: string }>;
}

export interface UsageInfo {
  input_tokens?: number;
  output_tokens?: number;
  estimated_cost?: number | null;
  context_length?: number;
  last_prompt_tokens?: number;
  threshold_tokens?: number;
}

// ============================================================
// Compression-related types
// ============================================================

/** Represents a single compression event in a chat session. */
export interface CompressionRecord {
  compression_time: number;
  messages_before: number;
  messages_after: number;
  approx_tokens_before: number;
  approx_tokens_after: number;
  summary_text?: string | null;
  trigger: 'auto' | 'manual';
}

/** Represents one segment in a compression chain (for sidebar display). */
export interface CompressionChainSegment {
  session_id: string;
  title: string;
  message_count: number;
  created_at: number;
  is_active: boolean;
  parent_session_id?: string | null;
}

// types/nav.ts - 导航相关类型定义

export type NavPanel = 'chat' | 'tasks' | 'skills' | 'gateaura' | 'memory' | 'workspaces' | 'terminal' | 'browser-desktop' | 'settings';

// GateAura panel types (see backend/app/api/gateaura.py)
export type GateAuraTransport = 'mcp' | 'sse' | 'stdio' | 'openapi' | 'unknown';
export type GateAuraProbeState =
  | 'healthy'
  | 'unhealthy'
  | 'unknown'
  | 'not_monitored'
  | 'unprobeable';
export type GateAuraHermesStatus =
  | 'connected'
  | 'connecting'
  | 'failed'
  | 'disabled'
  | 'configured'
  | 'unknown';
export type GateAuraGatewayState =
  | 'idle'
  | 'queued'
  | 'running'
  | 'succeeded'
  | 'failed';
export type GateAuraUrlHealthState = 'ok' | 'failed' | 'unknown';

export interface GateAuraUrlHealth {
  url: string;
  state: GateAuraUrlHealthState;
  message: string;
  checkedAt: string;
}

export interface GateAuraHealth {
  /** AGENT_BUS_BASE_URL reachability. */
  bus: GateAuraUrlHealth;
  /** AGENT_BUS_GATEWAY_BASE_URL reachability. */
  gateway: GateAuraUrlHealth;
}

export interface GateAuraProbe {
  state: GateAuraProbeState;
  protocolEra: string;
  lastCheckedAt: string;
  consecutiveFailures: number;
  lastError: string;
  reason: string;
}

export interface GateAuraHermesRuntime {
  status: GateAuraHermesStatus;
  connected: boolean;
  disabled: boolean;
  tools: number;
  error: string;
}

export interface GateAuraServer {
  id: string;
  type: GateAuraTransport;
  typeLabel: string;
  endpoint: string;
  probe: GateAuraProbe;
}

export interface GateAuraGateway {
  configured: boolean;
  serverName: string;
  url: string;
  host: string;
  installed: boolean;
  installedByProfile: Record<string, boolean>;
  state: GateAuraGatewayState;
  message: string;
  hermesStatus: GateAuraHermesRuntime | null;
}

export type GateAuraEventSource = 'probe' | 'action';
export type GateAuraEventSeverity = 'info' | 'warning' | 'error' | 'success';

export interface GateAuraEvent {
  id: string;
  serverId: string;
  source: GateAuraEventSource;
  type: string;
  severity: GateAuraEventSeverity;
  ts: string;
  detail: string;
  consecutiveFailures?: number;
}

export type GateAuraA2ARegistrationState =
  | 'idle'
  | 'registered'
  | 'unregistered'
  | 'disabled'
  | 'failed';

export interface GateAuraA2AAuth {
  type: 'none' | 'bearer' | string;
  hasToken: boolean;
}

export interface GateAuraA2ACard {
  name: string;
  version: string;
  description: string;
}

export interface GateAuraA2AProbe {
  state: GateAuraProbeState | string;
  lastCheckedAt: string;
  consecutiveFailures: number;
  lastError: string;
}

export interface GateAuraA2AAgent {
  id: string;
  url: string;
  agentCardUrl: string;
  description: string;
  auth: GateAuraA2AAuth;
  hasLocalToken?: boolean;
  card: GateAuraA2ACard | null;
  probe: GateAuraA2AProbe;
  owner: { channel: string; mine: boolean };
  tags: string[];
  metadata: Record<string, unknown>;
  createdAt: string;
  updatedAt: string;
}

export interface GateAuraA2AInbound {
  enabled: boolean;
  autoRegister: boolean;
  topology: 'sidecar' | 'mono' | string;
  agentName: string;
  port: number;
  publicUrl: string;
  hasToken: boolean;
  cardState: GateAuraUrlHealthState;
  cardMessage: string;
  registrationState: GateAuraA2ARegistrationState;
  errorCode: string;
  errorMessage: string;
  checkedAt: string;
  registeredAt: string;
}

export interface GateAuraA2AActionResponse {
  ok: boolean;
  a2aInbound: GateAuraA2AInbound;
}

export interface GateAuraSnapshot {
  configured: boolean;
  baseUrl: string;
  profile: string | null;
  servers: GateAuraServer[];
  a2aAgents: GateAuraA2AAgent[];
  a2aInbound: GateAuraA2AInbound;
  gateway: GateAuraGateway;
  health: GateAuraHealth;
  events: GateAuraEvent[];
  sourceErrors: { targets: string | null; events: string | null; a2aAgents?: string | null };
  fetchedAt: string | null;
  loading: boolean;
}

export interface GateAuraToolCall {
  id: number;
  sessionId: string;
  toolName: string;
  ts: number;
  input: string;
  content: string;
  preview: string;
}

export interface GateAuraToolCallsResponse {
  serverId: string;
  installed: boolean;
  items: GateAuraToolCall[];
}

export interface NavTab {
  panel: NavPanel;
  label: string;
  titleKey: string;
  icon: React.ReactNode;
}

// types/cron.ts - 定时任务相关类型定义

export interface CronSchedule {
  kind: string;
  minutes: number;
  display: string;
}

export interface CronJob {
  id: string;
  name?: string;
  schedule: string | CronSchedule;
  prompt: string;
  model?: string;
  deliver: 'local' | 'discord' | 'telegram';
  skills?: string[];
  enabled: boolean;
  created_at?: number;
  last_run?: number;
  last_run_at?: string | number;
  next_run_at?: string | number | null;
  last_output?: string;
  last_status?: string;
  error?: string;
  // Extended fields
  workdir?: string;
  script?: string;
  no_agent?: boolean;
  context_from?: string[];
  enabled_toolsets?: string[];
  repeat?: { times: number | null; completed: number };
  /** Pinned provider stored alongside the bare model (null when unpinned). */
  provider?: string | null;
}

export interface CronCreateRequest {
  name?: string;
  schedule: string;
  prompt: string;
  model?: string;
  deliver: 'local' | 'discord' | 'telegram';
  skills?: string[];
  workdir?: string;
  context_from?: string[];
  enabled_toolsets?: string[];
  repeat?: number;
}

export interface CronCompletion {
  job_id: string;
  name: string;
  status: string;
  completed_at: number;
  has_new?: boolean;
}

// types/skill.ts - 技能相关类型定义

export interface Skill {
  name: string;
  dir_name?: string;
  label: string;
  description?: string;
  category?: string;
  content?: string;
  created_at?: number;
  updated_at?: number;
}

export interface SkillFileNode {
  name: string;
  path: string;    // 相对于 skill 目录的路径
  is_dir: boolean;
  size?: number;
  children?: SkillFileNode[];
}

export interface SlashCommand {
  name: string;
  slug?: string;
  description: string;
  category?: string;
  type: 'builtin' | 'skill' | 'plugin';
  args_hint?: string;
  subcommands?: string[];
  dir_name?: string;
}

export interface SlashCommandsResponse {
  builtin: SlashCommand[];
  skills: SlashCommand[];
  plugins: SlashCommand[];
}

// types/memory.ts - 记忆相关类型定义

export interface MemorySection {
  section: 'memory' | 'project';
  content: string;
  updated_at?: number;
}

export interface MemoryData {
  user_memory?: MemorySection;
  project_memory?: MemorySection;
}

