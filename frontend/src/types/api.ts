export type ToolStatus = "running" | "ok" | "error" | "cancelled" | "interrupted";

export interface ToolCallRecord {
  tool_use_id: string;
  tool_name: string;
  tool_input: Record<string, unknown>;
  status: ToolStatus | string;
  duration_ms: number | null;
  error: string | null;
  result_preview: string;
  agent?: string;
  is_subagent?: boolean;
  parent_tool_use_id?: string | null;
}

export interface ApiChatMessage {
  role: "user" | "assistant" | string;
  text: string;
  tool_calls: ToolCallRecord[];
  created_at?: string;
}

export interface UsageTurn {
  turn?: number;
  timestamp?: string;
  cycles?: number | null;
  input_tokens: number;
  output_tokens: number;
  total_tokens?: number;
  cache_read_tokens?: number;
  context_size?: number | null;
}

export interface UsageTotals {
  turn_count?: number;
  input_tokens: number;
  output_tokens: number;
  total_tokens: number;
  subagent_tokens?: number;
  cache_read_tokens?: number;
  cache_write_tokens?: number;
  latest_context_size: number | null;
}

export interface UsageSummary {
  totals?: UsageTotals;
  turns?: UsageTurn[];
}

export interface SessionSummary {
  session_id: string;
  updated_at?: string;
  message_count: number;
  turn_count?: number;
  total_tokens: number;
  preview: string;
}

export interface HealthResponse {
  status: string;
  model_id: string;
  api_key_configured: boolean;
}

export interface SessionsResponse {
  sessions: SessionSummary[];
}

export interface CreateSessionResponse {
  session_id: string;
}

export interface SessionMessagesResponse {
  session_id: string;
  messages: ApiChatMessage[];
  usage: UsageSummary | null;
}

export interface SlashCommandInfo {
  name: string;
  arg_hint: string;
  description: string;
}

export interface CommandsResponse {
  commands: SlashCommandInfo[];
  kb_slugs: string[];
  exercise_slugs: string[];
}

export interface SlashCommandResult {
  command?: string;
  title: string;
  markdown: string;
  status: "ok" | "error";
  action?: "none" | "switch_session" | "new_session" | null;
  target_session_id?: string | null;
  refresh_sessions?: boolean;
}

export interface ChatTurnFooter {
  input_tokens: number;
  output_tokens: number;
  context_size: number | null;
}

export type TimelineItem =
  | {
      id: string;
      kind: "user";
      text: string;
    }
  | {
      id: string;
      kind: "assistant";
      text: string;
      tool_calls: ToolCallRecord[];
      thinking?: boolean;
      footer?: ChatTurnFooter;
      notice?: {
        text: string;
        isError: boolean;
      };
    }
  | {
      id: string;
      kind: "command";
      title: string;
      markdown: string;
      status: "ok" | "error";
    };
