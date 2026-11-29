/**
 * Zustand 全局企业差旅协同与 SSE 状态管理仓库。
 *
 * 对应优化方案 D1 / D2 / D4 / C1：
 *   1. 登录态与当前会话 ID 持久化至 localStorage，刷新页面自动校验恢复；
 *   2. 支持多会话列表加载、新建会话、切换回放（含卡片/图表/挂起 HITL 恢复）与删除；
 *   3. 发票图片走 `/api/files/upload` 拿 `file_id`，仅将 `attachment_ids` 传入对话流；
 *   4. 接入消息点赞/点踩、断线 `Last-Event-ID` 续传，以及工作台差旅/报销/偏好视图数据。
 */

import { create } from "zustand";
import type {
  ChartPayload,
  ConversationSummary,
  ExpenseDraftRecord,
  HitlPayload,
  PolicyRuleRecord,
  TravelOrderRecord,
  TripOption,
  UploadedFileMeta,
  UserPreferenceRecord,
} from "../types/sse";

const STORAGE_SESSION_KEY = "pytravel_session_v1";
const STORAGE_CONV_KEY = "pytravel_active_conv_v1";

export interface ChatTimelineItem {
  id: string;
  dbId?: number;
  role: "user" | "assistant";
  content: string;
  attachmentIds?: string[];
  travelOptions?: TripOption[];
  charts?: ChartPayload[];
  suggestions?: string[];
  feedback?: 1 | -1 | null;
}

export interface UserSession {
  token: string;
  tenant_id: string;
  user_id: string;
  role: string;
  real_name: string;
  dept_name: string;
  rank_level: string;
}

export type WorkspaceTab = "chat" | "trips" | "expenses" | "preferences";

interface ChatStore {
  session: UserSession | null;
  hydrating: boolean;
  activeTab: WorkspaceTab;
  conversationId: string;
  conversations: ConversationSummary[];
  messages: ChatTimelineItem[];
  activeAgent: string | null;
  progressSteps: Array<{ step: string; status: string }>;
  pendingHitl: HitlPayload | null;
  isStreaming: boolean;
  lastEventId: string;
  errorBanner: string | null;

  // Workspace data
  trips: TravelOrderRecord[];
  managedTrips: TravelOrderRecord[];
  expenses: ExpenseDraftRecord[];
  preferences: UserPreferenceRecord[];
  policyRules: Record<string, PolicyRuleRecord | null>;
  workspaceLoading: boolean;

  setActiveTab: (tab: WorkspaceTab) => void;
  hydrateSession: () => Promise<void>;
  login: (username: string, tenantId?: string, password?: string) => Promise<void>;
  logout: () => Promise<void>;

  fetchConversations: () => Promise<void>;
  createNewConversation: () => void;
  selectConversation: (conversationId: string) => Promise<void>;
  deleteConversation: (conversationId: string) => Promise<void>;

  uploadFiles: (files: File[]) => Promise<UploadedFileMeta[]>;
  sendQuery: (
    query: string,
    extraSlots?: Record<string, unknown>,
    attachmentIds?: string[]
  ) => Promise<void>;
  reconnectEvents: () => Promise<void>;
  submitHitlDecision: (decision: "CONFIRMED" | "REJECTED", selectedOptionId?: string) => Promise<void>;
  submitFeedback: (localId: string, dbId: number, feedback: 1 | -1) => Promise<void>;
  cancelRun: () => Promise<void>;

  fetchWorkspaceData: () => Promise<void>;
  simulateOaDecision: (orderId: number, action: "APPROVED" | "REJECTED", convId?: string) => Promise<void>;
  upsertPreference: (prefKey: string, prefValue: string) => Promise<void>;
  deletePreference: (prefKey: string) => Promise<void>;
}

function makeNewConvId(): string {
  return `conv_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 7)}`;
}

function loadSavedSession(): UserSession | null {
  try {
    const raw = localStorage.getItem(STORAGE_SESSION_KEY);
    return raw ? (JSON.parse(raw) as UserSession) : null;
  } catch {
    return null;
  }
}

function saveSession(session: UserSession | null): void {
  try {
    if (session) localStorage.setItem(STORAGE_SESSION_KEY, JSON.stringify(session));
    else localStorage.removeItem(STORAGE_SESSION_KEY);
  } catch {
    // ignore storage quota errors
  }
}

function loadSavedConvId(): string {
  try {
    return localStorage.getItem(STORAGE_CONV_KEY) || makeNewConvId();
  } catch {
    return makeNewConvId();
  }
}

function saveConvId(convId: string): void {
  try {
    localStorage.setItem(STORAGE_CONV_KEY, convId);
  } catch {
    // ignore
  }
}

function parseSseFrames(buffer: string): { frames: Array<{ id?: string; event: string; data: string }>; rest: string } {
  const chunks = buffer.split("\n\n");
  const rest = chunks.pop() ?? "";
  const frames: Array<{ id?: string; event: string; data: string }> = [];

  for (const raw of chunks) {
    if (!raw.trim()) continue;
    let id: string | undefined;
    let event = "message";
    const dataLines: string[] = [];
    for (const line of raw.split("\n")) {
      if (line.startsWith("id:")) id = line.slice(3).trim();
      else if (line.startsWith("event:")) event = line.slice(6).trim();
      else if (line.startsWith("data:")) dataLines.push(line.slice(5).trim());
    }
    frames.push({ id, event, data: dataLines.join("\n") });
  }
  return { frames, rest };
}

export const useChatStore = create<ChatStore>((set, get) => {
  const consumeSseStream = async (resp: Response, botMsgId: string) => {
    if (!resp.body) {
      set({ isStreaming: false, errorBanner: "SSE 事件流不可用" });
      return;
    }
    const reader = resp.body.getReader();
    const decoder = new TextDecoder("utf-8");
    let buf = "";

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += decoder.decode(value, { stream: true });
      const { frames, rest } = parseSseFrames(buf);
      buf = rest;

      for (const f of frames) {
        if (f.id) set({ lastEventId: f.id });
        let payload: Record<string, unknown> = {};
        try {
          payload = JSON.parse(f.data);
        } catch {
          continue;
        }

        if (f.event === "agent_switch") {
          set({ activeAgent: String(payload.to || "") });
        } else if (f.event === "progress") {
          set((s) => ({
            progressSteps: [...s.progressSteps, { step: String(payload.step), status: String(payload.status) }],
          }));
        } else if (f.event === "travel_cards") {
          set((s) => ({
            messages: s.messages.map((m) =>
              m.id === botMsgId ? { ...m, travelOptions: payload.options as TripOption[] } : m
            ),
          }));
        } else if (f.event === "chart_data") {
          set((s) => ({
            messages: s.messages.map((m) =>
              m.id === botMsgId ? { ...m, charts: payload.charts as ChartPayload[] } : m
            ),
          }));
        } else if (f.event === "hitl_form") {
          set({ pendingHitl: payload as unknown as HitlPayload });
        } else if (f.event === "message") {
          const delta = String(payload.delta || "");
          set((s) => ({
            messages: s.messages.map((m) => (m.id === botMsgId ? { ...m, content: m.content + delta } : m)),
          }));
        } else if (f.event === "suggestions") {
          set((s) => ({
            messages: s.messages.map((m) =>
              m.id === botMsgId ? { ...m, suggestions: payload.questions as string[] } : m
            ),
          }));
        } else if (f.event === "error") {
          set({ errorBanner: String(payload.message || "执行出错"), isStreaming: false });
        } else if (f.event === "done") {
          const dbId = typeof payload.message_id === "number" ? payload.message_id : undefined;
          if (dbId) {
            set((s) => ({
              messages: s.messages.map((m) => (m.id === botMsgId ? { ...m, dbId } : m)),
              isStreaming: false,
            }));
          } else {
            set({ isStreaming: false });
          }
        } else if (f.event === "interrupted") {
          set({ isStreaming: false });
        }
      }
    }
    set({ isStreaming: false });
  };

  const authHeaders = (): Record<string, string> => {
    const token = get().session?.token;
    return token ? { Authorization: `Bearer ${token}` } : {};
  };

  return {
    session: loadSavedSession(),
    hydrating: true,
    activeTab: "chat",
    conversationId: loadSavedConvId(),
    conversations: [],
    messages: [],
    activeAgent: null,
    progressSteps: [],
    pendingHitl: null,
    isStreaming: false,
    lastEventId: "0-0",
    errorBanner: null,

    trips: [],
    managedTrips: [],
    expenses: [],
    preferences: [],
    policyRules: {},
    workspaceLoading: false,

    setActiveTab: (tab) => {
      set({ activeTab: tab });
      if (tab !== "chat") {
        void get().fetchWorkspaceData();
      }
    },

    hydrateSession: async () => {
      const saved = loadSavedSession();
      if (!saved) {
        set({ hydrating: false });
        return;
      }
      try {
        const resp = await fetch("/api/auth/me", {
          headers: { Authorization: `Bearer ${saved.token}` },
        });
        if (!resp.ok) {
          saveSession(null);
          set({ session: null, hydrating: false });
          return;
        }
        const me = await resp.json();
        const updatedSession: UserSession = {
          ...saved,
          tenant_id: me.tenant_id,
          user_id: me.user_id,
          role: me.role,
          real_name: me.real_name,
          dept_name: me.dept_name,
          rank_level: me.rank_level,
        };
        saveSession(updatedSession);
        set({ session: updatedSession, hydrating: false });
        await get().fetchConversations();
        const cid = get().conversationId;
        const exists = get().conversations.some((c) => c.id === cid);
        if (exists) {
          await get().selectConversation(cid);
        }
      } catch {
        set({ hydrating: false });
      }
    },

    login: async (username: string, tenantId = "T001", password = "123456") => {
      const resp = await fetch("/api/auth/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ tenant_id: tenantId, username, password }),
      });
      if (!resp.ok) {
        const err = await resp.json().catch(() => ({}));
        throw new Error(err.detail || "账号、租户或密码不正确");
      }
      const data = await resp.json();
      const newSession: UserSession = {
        token: data.access_token,
        tenant_id: data.tenant_id,
        user_id: data.user_id,
        role: data.role,
        real_name: data.real_name,
        dept_name: data.dept_name,
        rank_level: data.rank_level,
      };
      const newConv = makeNewConvId();
      saveSession(newSession);
      saveConvId(newConv);
      set({
        session: newSession,
        conversationId: newConv,
        conversations: [],
        messages: [],
        pendingHitl: null,
        activeAgent: null,
        progressSteps: [],
        errorBanner: null,
        activeTab: "chat",
      });
      await get().fetchConversations();
      await get().fetchWorkspaceData();
    },

    logout: async () => {
      const token = get().session?.token;
      if (token) {
        await fetch("/api/auth/logout", {
          method: "POST",
          headers: { Authorization: `Bearer ${token}` },
        }).catch(() => {});
      }
      saveSession(null);
      set({
        session: null,
        conversations: [],
        messages: [],
        pendingHitl: null,
        activeAgent: null,
        progressSteps: [],
        errorBanner: null,
      });
    },

    fetchConversations: async () => {
      const { session } = get();
      if (!session) return;
      const resp = await fetch("/api/chat/conversations", {
        headers: authHeaders(),
      });
      if (resp.status === 401) {
        saveSession(null);
        set({ session: null });
        return;
      }
      if (resp.ok) {
        const list = (await resp.json()) as ConversationSummary[];
        set({ conversations: list });
      }
    },

    createNewConversation: () => {
      const nextId = makeNewConvId();
      saveConvId(nextId);
      set({
        activeTab: "chat",
        conversationId: nextId,
        messages: [],
        pendingHitl: null,
        activeAgent: null,
        progressSteps: [],
        lastEventId: "0-0",
        errorBanner: null,
      });
    },

    selectConversation: async (conversationId: string) => {
      const { session } = get();
      if (!session) return;
      saveConvId(conversationId);
      set({
        activeTab: "chat",
        conversationId,
        errorBanner: null,
        progressSteps: [],
      });

      const resp = await fetch(`/api/chat/conversations/${encodeURIComponent(conversationId)}/state`, {
        headers: authHeaders(),
      });
      if (!resp.ok) return;
      const data = await resp.json();
      const rawMsgs = (data.messages || []) as Array<Record<string, unknown>>;
      const mapped: ChatTimelineItem[] = rawMsgs.map((m) => {
        const extra = (m.extra_json || {}) as Record<string, unknown>;
        return {
          id: `db_${m.id}`,
          dbId: Number(m.id),
          role: m.role as "user" | "assistant",
          content: String(m.content || ""),
          attachmentIds: Array.isArray(extra.attachment_ids) ? (extra.attachment_ids as string[]) : undefined,
          travelOptions: Array.isArray(extra.travel_options) ? (extra.travel_options as TripOption[]) : undefined,
          charts: Array.isArray(extra.chart_payloads) ? (extra.chart_payloads as ChartPayload[]) : undefined,
          feedback: (m.feedback as 1 | -1 | null) ?? null,
        };
      });
      set({
        messages: mapped,
        activeAgent: data.active_subgraph || null,
        pendingHitl: (data.pending_hitl as HitlPayload) || null,
      });
    },

    deleteConversation: async (conversationId: string) => {
      const { session, conversationId: currentId } = get();
      if (!session) return;
      const resp = await fetch(`/api/chat/conversations/${encodeURIComponent(conversationId)}`, {
        method: "DELETE",
        headers: authHeaders(),
      });
      if (!resp.ok) return;
      set((s) => ({
        conversations: s.conversations.filter((c) => c.id !== conversationId),
      }));
      if (currentId === conversationId) {
        get().createNewConversation();
      }
    },

    uploadFiles: async (files: File[]) => {
      const { session, conversationId } = get();
      if (!session || files.length === 0) return [];
      const uploaded: UploadedFileMeta[] = [];
      for (const file of files) {
        const form = new FormData();
        form.append("file", file);
        form.append("conversation_id", conversationId);
        const resp = await fetch("/api/files/upload", {
          method: "POST",
          headers: authHeaders(),
          body: form,
        });
        if (!resp.ok) {
          const err = await resp.json().catch(() => ({}));
          throw new Error(err.detail || `上传文件 ${file.name} 失败`);
        }
        uploaded.push((await resp.json()) as UploadedFileMeta);
      }
      return uploaded;
    },

    sendQuery: async (query: string, extraSlots: Record<string, unknown> = {}, attachmentIds: string[] = []) => {
      const { session, conversationId } = get();
      if (!session) return;

      const userMsgId = `u_${Date.now()}`;
      const botMsgId = `a_${Date.now() + 1}`;
      set((s) => ({
        activeTab: "chat",
        isStreaming: true,
        errorBanner: null,
        pendingHitl: null,
        progressSteps: [],
        messages: [
          ...s.messages,
          { id: userMsgId, role: "user", content: query, attachmentIds: attachmentIds.length ? attachmentIds : undefined },
          { id: botMsgId, role: "assistant", content: "" },
        ],
      }));

      try {
        const resp = await fetch("/api/chat/stream", {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            ...authHeaders(),
          },
          body: JSON.stringify({
            conversation_id: conversationId,
            query,
            attachment_ids: attachmentIds,
            extra_slots: extraSlots,
          }),
        });

        if (resp.status === 401) {
          saveSession(null);
          set({ session: null, isStreaming: false });
          return;
        }
        await consumeSseStream(resp, botMsgId);
        await get().fetchConversations();
      } catch (err) {
        set({
          isStreaming: false,
          errorBanner: err instanceof Error ? err.message : "网络请求中断，可点击重试或刷新续传",
        });
      }
    },

    reconnectEvents: async () => {
      const { session, conversationId, lastEventId } = get();
      if (!session) return;
      const botMsgId = `rec_${Date.now()}`;
      set((s) => ({
        isStreaming: true,
        messages: [...s.messages, { id: botMsgId, role: "assistant", content: "" }],
      }));
      const resp = await fetch(`/api/chat/events/${encodeURIComponent(conversationId)}`, {
        headers: {
          ...authHeaders(),
          "Last-Event-ID": lastEventId || "0-0",
        },
      });
      await consumeSseStream(resp, botMsgId);
    },

    submitHitlDecision: async (decision: "CONFIRMED" | "REJECTED", selectedOptionId?: string) => {
      const { session, conversationId, pendingHitl } = get();
      if (!session || !pendingHitl) return;

      const resp = await fetch("/api/chat/resume", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          ...authHeaders(),
        },
        body: JSON.stringify({
          conversation_id: conversationId,
          interrupt_id: pendingHitl.interrupt_id,
          action_hash: pendingHitl.action_hash,
          decision,
          selected_option_id: selectedOptionId,
        }),
      });
      const data = await resp.json();
      if (!resp.ok) {
        set({ errorBanner: data.detail || "HITL 确认恢复失败" });
        return;
      }

      if (data.status === "interrupted" && data.pending_hitl) {
        set({ pendingHitl: data.pending_hitl as HitlPayload });
      } else {
        set((s) => ({
          pendingHitl: null,
          messages: [
            ...s.messages,
            {
              id: `res_${Date.now()}`,
              dbId: typeof data.message_id === "number" ? data.message_id : undefined,
              role: "assistant",
              content: String(data.final_answer || "操作已确认并执行完成。"),
            },
          ],
        }));
      }
      await get().fetchWorkspaceData();
    },

    submitFeedback: async (localId: string, dbId: number, feedback: 1 | -1) => {
      const { session } = get();
      if (!session) return;
      const resp = await fetch(`/api/chat/messages/${dbId}/feedback`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          ...authHeaders(),
        },
        body: JSON.stringify({ feedback }),
      });
      if (resp.ok) {
        set((s) => ({
          messages: s.messages.map((m) => (m.id === localId ? { ...m, feedback } : m)),
        }));
      }
    },

    cancelRun: async () => {
      const { session, conversationId } = get();
      if (!session) return;
      await fetch("/api/chat/cancel", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          ...authHeaders(),
        },
        body: JSON.stringify({ conversation_id: conversationId }),
      });
      set({ isStreaming: false });
    },

    fetchWorkspaceData: async () => {
      const { session } = get();
      if (!session) return;
      set({ workspaceLoading: true });
      try {
        const headers = authHeaders();
        const requests: Promise<Response>[] = [
          fetch("/api/workspace/overview", { headers }),
          fetch("/api/workspace/trips?scope=mine", { headers }),
          fetch("/api/workspace/expenses", { headers }),
          fetch("/api/workspace/preferences", { headers }),
        ];
        if (session.role !== "EMPLOYEE") {
          requests.push(fetch("/api/workspace/trips?scope=managed", { headers }));
        }
        const resps = await Promise.all(requests);
        const [ovResp, tripsResp, expResp, prefResp, managedResp] = resps;

        const updates: Partial<ChatStore> = { workspaceLoading: false };
        if (ovResp?.ok) {
          const ov = await ovResp.json();
          updates.policyRules = ov.policy_rules || {};
        }
        if (tripsResp?.ok) updates.trips = await tripsResp.json();
        if (expResp?.ok) updates.expenses = await expResp.json();
        if (prefResp?.ok) updates.preferences = await prefResp.json();
        if (managedResp?.ok) updates.managedTrips = await managedResp.json();
        set(updates);
      } catch {
        set({ workspaceLoading: false });
      }
    },

    simulateOaDecision: async (orderId: number, action: "APPROVED" | "REJECTED", convId?: string) => {
      const { session, conversationId } = get();
      if (!session) return;
      const targetConv = convId ?? conversationId;
      const resp = await fetch(`/api/workspace/trips/${orderId}/simulate-oa`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          ...authHeaders(),
        },
        body: JSON.stringify({ action, conversation_id: targetConv }),
      });
      if (!resp.ok) {
        const err = await resp.json().catch(() => ({}));
        throw new Error(err.detail || "模拟 OA 审批失败");
      }
      const data = await resp.json();
      if (data.graph_result?.status === "completed" || data.graph_result?.status === "interrupted") {
        await get().selectConversation(targetConv);
      }
      await get().fetchWorkspaceData();
    },

    upsertPreference: async (prefKey: string, prefValue: string) => {
      const { session } = get();
      if (!session) return;
      const resp = await fetch("/api/workspace/preferences", {
        method: "PUT",
        headers: {
          "Content-Type": "application/json",
          ...authHeaders(),
        },
        body: JSON.stringify({ pref_key: prefKey, pref_value: prefValue }),
      });
      if (resp.ok) {
        await get().fetchWorkspaceData();
      }
    },

    deletePreference: async (prefKey: string) => {
      const { session } = get();
      if (!session) return;
      const resp = await fetch(`/api/workspace/preferences/${encodeURIComponent(prefKey)}`, {
        method: "DELETE",
        headers: authHeaders(),
      });
      if (resp.ok) {
        await get().fetchWorkspaceData();
      }
    },
  };
});
