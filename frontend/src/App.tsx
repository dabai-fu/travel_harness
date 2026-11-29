import React, { useEffect, useRef, useState } from "react";
import {
  Alert,
  Button,
  ConfigProvider,
  Drawer,
  Dropdown,
  Input,
  Space,
  Switch,
  Tooltip,
  message,
} from "antd";
import {
  ArrowClockwise,
  CaretDown,
  ChartBar,
  ChatTeardropText,
  Check,
  Copy,
  FileText,
  List,
  PaperPlaneRight,
  Paperclip,
  Plus,
  Receipt,
  SignOut,
  SlidersHorizontal,
  Stop,
  SuitcaseRolling,
  ThumbsDown,
  ThumbsUp,
  Trash,
  UserCircle,
  X,
} from "@phosphor-icons/react";
import { BudgetChartsPanel } from "./components/BudgetChartsPanel";
import { HitlConfirmCard } from "./components/HitlConfirmCard";
import { DEMO_ACCOUNTS, LoginPortal } from "./components/LoginPortal";
import { MarkdownMessage } from "./components/MarkdownMessage";
import { TravelOptionCards } from "./components/TravelOptionCards";
import {
  ExpensesLedgerView,
  PreferencesPolicyView,
  TripsLedgerView,
} from "./components/WorkspaceViews";
import { useChatStore, type WorkspaceTab } from "./store/chatStore";
import type { UploadedFileMeta } from "./types/sse";

const STARTER_ACTIONS = [
  {
    tag: "行程协同",
    title: "规划上海至北京 3 天差旅方案",
    desc: "比价生成最省钱 / 最省时 / 最合规 / 最舒适 4 套方案，并走 OA 审批与途牛预订",
    query: "下周二从上海去北京出差3天，住国贸附近，帮我规划并预订",
  },
  {
    tag: "政策问答",
    title: "查询当前职级差标与目的地天气",
    desc: "结构化读取个人职级住宿/餐补上限，结合租户制度 RAG 与实时天气",
    query: "帮我查一下北京和上海的差旅政策、住宿限额和近期天气",
  },
  {
    tag: "报销草拟",
    title: "上传出差发票生成 ERP 报销草稿",
    desc: "识别机票/酒店水单/打车票，自动关联行程并检测软超标风险",
    query: "请帮我识别发票并整理成 ERP 报销单草稿",
  },
  {
    tag: "预算归因",
    title: "部门季度差旅预算执行与超支归因",
    desc: "沙箱并行精算量价效应、临期订票溢价与高频城市协议降本空间",
    query: "分析一下2026年第四季度差旅预算执行与超支归因",
  },
];

const NAV_ITEMS: Array<{ key: WorkspaceTab; label: string; icon: React.ReactNode }> = [
  { key: "chat", label: "协同对话", icon: <ChatTeardropText size={16} /> },
  { key: "trips", label: "差旅与审批", icon: <SuitcaseRolling size={16} /> },
  { key: "expenses", label: "报销草稿", icon: <Receipt size={16} /> },
  { key: "preferences", label: "偏好与差标", icon: <SlidersHorizontal size={16} /> },
];

export default function App() {
  const {
    session,
    hydrating,
    activeTab,
    conversationId,
    conversations,
    messages,
    activeAgent,
    progressSteps,
    pendingHitl,
    isStreaming,
    errorBanner,
    setActiveTab,
    hydrateSession,
    login,
    logout,
    createNewConversation,
    selectConversation,
    deleteConversation,
    uploadFiles,
    sendQuery,
    reconnectEvents,
    submitHitlDecision,
    submitFeedback,
    cancelRun,
    simulateOaDecision,
  } = useChatStore();

  const [inputText, setInputText] = useState("");
  const [uploadedFiles, setUploadedFiles] = useState<UploadedFileMeta[]>([]);
  const [uploading, setUploading] = useState(false);
  const [requireAsyncOa, setRequireAsyncOa] = useState(false);
  const [mobileNavOpen, setMobileNavOpen] = useState(false);
  const [copiedId, setCopiedId] = useState<string | null>(null);
  const [traceExpanded, setTraceExpanded] = useState(false);

  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const scrollWrapRef = useRef<HTMLDivElement | null>(null);
  const nearBottomRef = useRef(true);

  useEffect(() => {
    void hydrateSession();
  }, [hydrateSession]);

  useEffect(() => {
    const el = scrollWrapRef.current;
    if (el && nearBottomRef.current) {
      el.scrollTo({ top: el.scrollHeight, behavior: "smooth" });
    }
  }, [messages, pendingHitl, progressSteps]);

  const handleScroll = () => {
    const el = scrollWrapRef.current;
    if (!el) return;
    nearBottomRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 120;
  };

  const handleFileChange = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const files = Array.from(e.target.files || []);
    e.target.value = "";
    if (files.length === 0) return;
    setUploading(true);
    try {
      const saved = await uploadFiles(files);
      setUploadedFiles((prev) => [...prev, ...saved]);
      message.success(`已安全上传 ${saved.length} 份凭证至持久存储`);
    } catch (err) {
      message.error(err instanceof Error ? err.message : "上传失败");
    } finally {
      setUploading(false);
    }
  };

  const handleSend = async (presetText?: string) => {
    const q = (presetText ?? inputText).trim();
    if (!q || isStreaming) return;
    if (!presetText) setInputText("");

    const attIds = uploadedFiles.map((f) => f.file_id);
    setUploadedFiles([]);
    const extraSlots: Record<string, unknown> = {};
    if (requireAsyncOa) {
      extraSlots.auto_approve_oa = false;
    }
    nearBottomRef.current = true;
    await sendQuery(q, extraSlots, attIds);
  };

  const handleCopy = async (id: string, text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopiedId(id);
      setTimeout(() => setCopiedId((prev) => (prev === id ? null : prev)), 1500);
    } catch {
      message.warning("当前浏览器不允许剪贴板写入");
    }
  };

  const renderSidebarBody = (onNavigate?: () => void) => (
    <div
      style={{
        display: "flex",
        flexDirection: "column",
        height: "100%",
        background: "var(--bg-rail)",
        padding: "14px 12px",
      }}
    >
      {/* Brand Header */}
      <div
        style={{
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          padding: "4px 6px 14px",
        }}
      >
        <div style={{ display: "flex", alignItems: "center", gap: 9 }}>
          <div
            style={{
              width: 26,
              height: 26,
              borderRadius: 6,
              background: "var(--ink-primary)",
              color: "#FFFFFF",
              display: "flex",
              alignItems: "center",
              justifyContent: "center",
              fontSize: 12,
              fontWeight: 700,
            }}
          >
            PT
          </div>
          <div>
            <div style={{ fontSize: 13.5, fontWeight: 600, lineHeight: 1.2 }}>PyTravel</div>
            <div style={{ fontSize: 11, color: "var(--ink-muted)" }}>{session?.tenant_id} 企业工作台</div>
          </div>
        </div>
      </div>

      {/* New Conversation Button */}
      <button
        type="button"
        onClick={() => {
          createNewConversation();
          onNavigate?.();
        }}
        className="tactile-btn"
        style={{
          width: "100%",
          padding: "9px 12px",
          borderRadius: 7,
          border: "1px solid var(--border-strong)",
          background: "var(--bg-surface)",
          color: "var(--ink-primary)",
          fontSize: 13,
          fontWeight: 500,
          display: "flex",
          alignItems: "center",
          justifyContent: "center",
          gap: 7,
          cursor: "pointer",
          marginBottom: 14,
        }}
      >
        <Plus size={15} weight="bold" />
        <span>新建协同会话</span>
      </button>

      {/* Workspace Navigation */}
      <div style={{ display: "flex", flexDirection: "column", gap: 2, marginBottom: 16 }}>
        {NAV_ITEMS.map((item) => {
          const active = activeTab === item.key;
          return (
            <button
              key={item.key}
              type="button"
              onClick={() => {
                setActiveTab(item.key);
                onNavigate?.();
              }}
              style={{
                display: "flex",
                alignItems: "center",
                gap: 9,
                padding: "8px 10px",
                borderRadius: 6,
                border: "none",
                background: active ? "var(--bg-surface)" : "transparent",
                color: active ? "var(--ink-primary)" : "var(--ink-secondary)",
                fontWeight: active ? 600 : 400,
                fontSize: 13,
                cursor: "pointer",
                textAlign: "left",
                boxShadow: active ? "0 1px 2px rgba(20,20,19,0.04)" : undefined,
              }}
            >
              {item.icon}
              <span>{item.label}</span>
            </button>
          );
        })}
      </div>

      {/* Conversation History List */}
      <div
        style={{
          fontSize: 11,
          fontWeight: 600,
          color: "var(--ink-muted)",
          padding: "0 8px 6px",
          letterSpacing: "0.04em",
        }}
      >
        历史会话 ({conversations.length})
      </div>
      <div style={{ flex: 1, overflowY: "auto", display: "flex", flexDirection: "column", gap: 2 }}>
        {conversations.length === 0 ? (
          <div style={{ padding: "12px 10px", fontSize: 12, color: "var(--ink-muted)" }}>
            暂无历史会话记录
          </div>
        ) : (
          conversations.map((conv) => {
            const isCurrent = activeTab === "chat" && conv.id === conversationId;
            return (
              <div
                key={conv.id}
                className={`conv-item ${isCurrent ? "active" : ""}`}
                onClick={() => {
                  void selectConversation(conv.id);
                  onNavigate?.();
                }}
              >
                <span
                  style={{
                    overflow: "hidden",
                    textOverflow: "ellipsis",
                    whiteSpace: "nowrap",
                    flex: 1,
                  }}
                >
                  {conv.title || "新对话"}
                </span>
                <button
                  type="button"
                  aria-label="删除会话"
                  className="conv-del-btn"
                  onClick={(e) => {
                    e.stopPropagation();
                    void deleteConversation(conv.id);
                  }}
                  style={{
                    border: "none",
                    background: "transparent",
                    padding: 2,
                    cursor: "pointer",
                    color: "var(--ink-muted)",
                    display: "flex",
                    alignItems: "center",
                  }}
                >
                  <Trash size={14} />
                </button>
              </div>
            );
          })
        )}
      </div>

      {/* Bottom User Identity & Role Switcher */}
      {session && (
        <div
          style={{
            marginTop: 12,
            paddingTop: 12,
            borderTop: "1px solid var(--border-hairline)",
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
            gap: 8,
          }}
        >
          <Dropdown
            trigger={["click"]}
            menu={{
              items: DEMO_ACCOUNTS.map((acc) => ({
                key: acc.username,
                label: (
                  <div>
                    <div style={{ fontWeight: 500, fontSize: 13 }}>
                      {acc.name} · {acc.roleLabel}
                    </div>
                    <div style={{ fontSize: 11, color: "#6E6D68" }}>{acc.meta}</div>
                  </div>
                ),
                onClick: () => void login(acc.username, acc.tenantId, "123456"),
              })),
            }}
          >
            <button
              type="button"
              style={{
                flex: 1,
                minWidth: 0,
                display: "flex",
                alignItems: "center",
                gap: 8,
                border: "none",
                background: "transparent",
                padding: "4px 6px",
                borderRadius: 6,
                cursor: "pointer",
                textAlign: "left",
              }}
            >
              <UserCircle size={24} weight="duotone" color="#0F4C5C" />
              <div style={{ flex: 1, minWidth: 0 }}>
                <div
                  style={{
                    fontSize: 12.5,
                    fontWeight: 600,
                    color: "var(--ink-primary)",
                    overflow: "hidden",
                    textOverflow: "ellipsis",
                    whiteSpace: "nowrap",
                  }}
                >
                  {session.real_name} · {session.rank_level}
                </div>
                <div
                  style={{
                    fontSize: 11,
                    color: "var(--ink-secondary)",
                    overflow: "hidden",
                    textOverflow: "ellipsis",
                    whiteSpace: "nowrap",
                  }}
                >
                  {session.dept_name}
                </div>
              </div>
              <CaretDown size={13} color="#8C8A82" />
            </button>
          </Dropdown>

          <Tooltip title="退出登录">
            <Button
              type="text"
              size="small"
              icon={<SignOut size={16} color="#5E5D58" />}
              onClick={() => void logout()}
            />
          </Tooltip>
        </div>
      )}
    </div>
  );

  return (
    <ConfigProvider
      theme={{
        token: {
          colorPrimary: "#141413",
          borderRadius: 6,
          colorBgContainer: "#FFFFFF",
          colorBorder: "#E6E4DD",
          fontFamily:
            '"PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif',
        },
      }}
    >
      {hydrating ? (
        <div
          style={{
            minHeight: "100dvh",
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
            background: "var(--bg-canvas)",
            color: "var(--ink-secondary)",
            fontSize: 13.5,
          }}
        >
          正在恢复企业工作台会话...
        </div>
      ) : !session ? (
        <LoginPortal onLogin={login} />
      ) : (
        <div
          style={{
            minHeight: "100dvh",
            height: "100dvh",
            display: "flex",
            background: "var(--bg-canvas)",
            overflow: "hidden",
          }}
        >
          {/* Desktop Left Rail */}
          <aside
            className="desktop-only"
            style={{
              width: 260,
              flexShrink: 0,
              borderRight: "1px solid var(--border-hairline)",
              height: "100dvh",
            }}
          >
            {renderSidebarBody()}
          </aside>

          {/* Mobile Drawer Sidebar */}
          <Drawer
            placement="left"
            open={mobileNavOpen}
            onClose={() => setMobileNavOpen(false)}
            width={268}
            styles={{ body: { padding: 0 } }}
          >
            {renderSidebarBody(() => setMobileNavOpen(false))}
          </Drawer>

          {/* Main Workspace Area */}
          <main
            style={{
              flex: 1,
              minWidth: 0,
              display: "flex",
              flexDirection: "column",
              height: "100dvh",
            }}
          >
            {/* Top Utility Bar */}
            <header
              style={{
                height: 54,
                flexShrink: 0,
                background: "rgba(247, 246, 243, 0.9)",
                backdropFilter: "blur(8px)",
                borderBottom: "1px solid var(--border-hairline)",
                display: "flex",
                alignItems: "center",
                justifyContent: "space-between",
                padding: "0 20px",
                gap: 12,
              }}
            >
              <div style={{ display: "flex", alignItems: "center", gap: 10, minWidth: 0 }}>
                <Button
                  type="text"
                  size="small"
                  className="mobile-only"
                  icon={<List size={18} />}
                  onClick={() => setMobileNavOpen(true)}
                />
                <span
                  style={{
                    fontSize: 14,
                    fontWeight: 600,
                    overflow: "hidden",
                    textOverflow: "ellipsis",
                    whiteSpace: "nowrap",
                  }}
                >
                  {activeTab === "chat"
                    ? conversations.find((c) => c.id === conversationId)?.title || "新建协同会话"
                    : NAV_ITEMS.find((n) => n.key === activeTab)?.label}
                </span>
                <span className="badge-pill badge-neutral mono-text">{session.role}</span>
              </div>

              <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
                {activeAgent && activeTab === "chat" && (
                  <span className="badge-pill badge-teal mono-text">{activeAgent}</span>
                )}
                {activeTab === "chat" && messages.length > 0 && (
                  <Tooltip title="从断点或断线处续传事件流">
                    <Button
                      size="small"
                      type="text"
                      icon={<ArrowClockwise size={15} />}
                      onClick={() => void reconnectEvents()}
                      disabled={isStreaming}
                    >
                      续传
                    </Button>
                  </Tooltip>
                )}
              </div>
            </header>

            {activeTab === "trips" ? (
              <div style={{ flex: 1, overflowY: "auto" }}>
                <TripsLedgerView />
              </div>
            ) : activeTab === "expenses" ? (
              <div style={{ flex: 1, overflowY: "auto" }}>
                <ExpensesLedgerView />
              </div>
            ) : activeTab === "preferences" ? (
              <div style={{ flex: 1, overflowY: "auto" }}>
                <PreferencesPolicyView />
              </div>
            ) : (
              <>
                {/* Scrollable Chat Thread */}
                <div
                  ref={scrollWrapRef}
                  onScroll={handleScroll}
                  style={{ flex: 1, overflowY: "auto", padding: "20px 18px 16px" }}
                >
                  <div style={{ maxWidth: 880, margin: "0 auto" }}>
                    {errorBanner && (
                      <Alert
                        type="error"
                        showIcon
                        closable
                        message={errorBanner}
                        style={{ marginBottom: 14 }}
                      />
                    )}

                    {/* Execution Steps Bar (Collapsible) */}
                    {progressSteps.length > 0 && (
                      <div
                        className="surface-card"
                        style={{ padding: "8px 12px", marginBottom: 14, background: "var(--bg-subtle)" }}
                      >
                        <button
                          type="button"
                          onClick={() => setTraceExpanded((v) => !v)}
                          style={{
                            width: "100%",
                            display: "flex",
                            justifyContent: "space-between",
                            alignItems: "center",
                            border: "none",
                            background: "transparent",
                            padding: 0,
                            cursor: "pointer",
                            fontSize: 12,
                            color: "var(--ink-secondary)",
                          }}
                        >
                          <span style={{ display: "flex", alignItems: "center", gap: 6 }}>
                            <ChartBar size={14} color="#0F4C5C" />
                            <span>
                              执行轨迹：{progressSteps[progressSteps.length - 1]?.step}（共{" "}
                              {progressSteps.length} 步）
                            </span>
                          </span>
                          <span>{traceExpanded ? "收起" : "展开"}</span>
                        </button>
                        {traceExpanded && (
                          <div style={{ display: "flex", flexWrap: "wrap", gap: 6, marginTop: 8 }}>
                            {progressSteps.map((p, idx) => (
                              <span
                                key={idx}
                                className={`badge-pill ${p.status === "done" ? "badge-green" : "badge-teal"}`}
                              >
                                {p.step}
                              </span>
                            ))}
                          </div>
                        )}
                      </div>
                    )}

                    {/* Empty State: Structured 2x2 Action Grid */}
                    {messages.length === 0 ? (
                      <div style={{ padding: "28px 0 16px" }}>
                        <div style={{ marginBottom: 24 }}>
                          <div
                            style={{
                              fontSize: 12,
                              fontWeight: 500,
                              color: "var(--accent-teal)",
                              marginBottom: 6,
                            }}
                          >
                            {session.real_name} · {session.dept_name}
                          </div>
                          <h1
                            style={{
                              margin: 0,
                              fontSize: 26,
                              fontWeight: 600,
                              letterSpacing: "-0.02em",
                              lineHeight: 1.3,
                            }}
                          >
                            需要处理哪项差旅或费控任务？
                          </h1>
                          <p style={{ margin: "8px 0 0", fontSize: 13.5, color: "var(--ink-secondary)" }}>
                            支持多轮上下文衔接、持久化发票上传识票、HITL 人工授权确认与部门预算归因精算。
                          </p>
                        </div>

                        <div
                          style={{
                            display: "grid",
                            gridTemplateColumns: "repeat(auto-fit, minmax(300px, 1fr))",
                            gap: 12,
                          }}
                        >
                          {STARTER_ACTIONS.map((item) => (
                            <button
                              key={item.title}
                              type="button"
                              onClick={() => void handleSend(item.query)}
                              className="surface-card surface-card-hover tactile-btn"
                              style={{
                                padding: "16px",
                                textAlign: "left",
                                cursor: "pointer",
                                display: "flex",
                                flexDirection: "column",
                                justifyContent: "space-between",
                                gap: 10,
                              }}
                            >
                              <div>
                                <span className="badge-pill badge-neutral" style={{ marginBottom: 8 }}>
                                  {item.tag}
                                </span>
                                <div style={{ fontSize: 14, fontWeight: 600, color: "var(--ink-primary)" }}>
                                  {item.title}
                                </div>
                                <div
                                  style={{
                                    fontSize: 12.5,
                                    color: "var(--ink-secondary)",
                                    marginTop: 5,
                                    lineHeight: 1.55,
                                  }}
                                >
                                  {item.desc}
                                </div>
                              </div>
                            </button>
                          ))}
                        </div>
                      </div>
                    ) : (
                      <div style={{ display: "flex", flexDirection: "column", gap: 18 }}>
                        {messages.map((m) => (
                          <div
                            key={m.id}
                            style={{
                              display: "flex",
                              flexDirection: "column",
                              alignItems: m.role === "user" ? "flex-end" : "stretch",
                            }}
                          >
                            {m.role === "user" ? (
                              <div
                                style={{
                                  maxWidth: "82%",
                                  padding: "11px 15px",
                                  borderRadius: 10,
                                  background: "var(--bg-user-turn)",
                                  border: "1px solid #E2DFD7",
                                  color: "var(--ink-primary)",
                                  fontSize: 14,
                                  lineHeight: 1.6,
                                }}
                              >
                                <div style={{ whiteSpace: "pre-wrap" }}>{m.content}</div>
                                {m.attachmentIds && m.attachmentIds.length > 0 && (
                                  <div style={{ display: "flex", flexWrap: "wrap", gap: 6, marginTop: 8 }}>
                                    {m.attachmentIds.map((fid) => (
                                      <span key={fid} className="badge-pill badge-teal mono-text">
                                        <FileText size={12} />
                                        <span>{fid}</span>
                                      </span>
                                    ))}
                                  </div>
                                )}
                              </div>
                            ) : (
                              <div
                                className="surface-card"
                                style={{
                                  padding: "16px 18px",
                                }}
                              >
                                {m.content ? (
                                  <MarkdownMessage content={m.content} />
                                ) : isStreaming ? (
                                  <span style={{ fontSize: 13.5, color: "var(--ink-secondary)" }}>
                                    正在协同调度专家子图处理...
                                  </span>
                                ) : null}

                                {m.travelOptions && <TravelOptionCards options={m.travelOptions} />}
                                {m.charts && <BudgetChartsPanel charts={m.charts} />}

                                {m.content && (
                                  <div
                                    style={{
                                      display: "flex",
                                      alignItems: "center",
                                      gap: 6,
                                      marginTop: 12,
                                      paddingTop: 8,
                                      borderTop: "1px solid var(--border-hairline)",
                                    }}
                                  >
                                    <Button
                                      type="text"
                                      size="small"
                                      icon={copiedId === m.id ? <Check size={14} color="#2B5930" /> : <Copy size={14} />}
                                      onClick={() => void handleCopy(m.id, m.content)}
                                    >
                                      {copiedId === m.id ? "已复制" : "复制"}
                                    </Button>

                                    {m.dbId && (
                                      <>
                                        <Button
                                          type="text"
                                          size="small"
                                          icon={
                                            <ThumbsUp
                                              size={14}
                                              weight={m.feedback === 1 ? "fill" : "regular"}
                                              color={m.feedback === 1 ? "#0F4C5C" : undefined}
                                            />
                                          }
                                          onClick={() => void submitFeedback(m.id, m.dbId!, 1)}
                                        />
                                        <Button
                                          type="text"
                                          size="small"
                                          icon={
                                            <ThumbsDown
                                              size={14}
                                              weight={m.feedback === -1 ? "fill" : "regular"}
                                              color={m.feedback === -1 ? "#9F2F2D" : undefined}
                                            />
                                          }
                                          onClick={() => void submitFeedback(m.id, m.dbId!, -1)}
                                        />
                                      </>
                                    )}
                                  </div>
                                )}

                                {m.suggestions && m.suggestions.length > 0 && (
                                  <div style={{ display: "flex", flexWrap: "wrap", gap: 6, marginTop: 10 }}>
                                    {m.suggestions.map((q) => (
                                      <button
                                        key={q}
                                        type="button"
                                        onClick={() => void handleSend(q)}
                                        className="tactile-btn"
                                        style={{
                                          padding: "5px 10px",
                                          borderRadius: 6,
                                          border: "1px solid var(--border-hairline)",
                                          background: "var(--bg-subtle)",
                                          color: "var(--ink-secondary)",
                                          fontSize: 12,
                                          cursor: "pointer",
                                        }}
                                      >
                                        {q}
                                      </button>
                                    ))}
                                  </div>
                                )}
                              </div>
                            )}
                          </div>
                        ))}
                      </div>
                    )}

                    {pendingHitl && (
                      <HitlConfirmCard
                        hitl={pendingHitl}
                        onConfirm={submitHitlDecision}
                        onSimulateOa={(oid, act) => simulateOaDecision(oid, act, conversationId)}
                      />
                    )}
                  </div>
                </div>

                {/* Sticky Bottom Composer */}
                <div
                  style={{
                    flexShrink: 0,
                    padding: "10px 18px 16px",
                    background: "var(--bg-canvas)",
                    borderTop: "1px solid var(--border-hairline)",
                  }}
                >
                  <div style={{ maxWidth: 880, margin: "0 auto" }}>
                    <input
                      ref={fileInputRef}
                      type="file"
                      accept="image/*,.pdf"
                      multiple
                      style={{ display: "none" }}
                      onChange={handleFileChange}
                    />

                    {uploadedFiles.length > 0 && (
                      <div style={{ display: "flex", flexWrap: "wrap", gap: 8, marginBottom: 8 }}>
                        {uploadedFiles.map((att) => (
                          <div
                            key={att.file_id}
                            className="surface-card"
                            style={{
                              padding: "4px 8px",
                              display: "inline-flex",
                              alignItems: "center",
                              gap: 8,
                              fontSize: 12,
                            }}
                          >
                            {att.mime_type.startsWith("image/") ? (
                              <img
                                src={att.preview_url}
                                alt={att.filename}
                                style={{ width: 22, height: 22, borderRadius: 4, objectFit: "cover" }}
                              />
                            ) : (
                              <FileText size={16} color="#0F4C5C" />
                            )}
                            <span>{att.filename}</span>
                            <span className="mono-text" style={{ color: "var(--ink-muted)", fontSize: 11 }}>
                              {att.file_id}
                            </span>
                            <button
                              type="button"
                              aria-label="移除附件"
                              onClick={() =>
                                setUploadedFiles((prev) => prev.filter((x) => x.file_id !== att.file_id))
                              }
                              style={{
                                border: "none",
                                background: "transparent",
                                padding: 0,
                                cursor: "pointer",
                                display: "flex",
                                color: "var(--ink-muted)",
                              }}
                            >
                              <X size={13} />
                            </button>
                          </div>
                        ))}
                      </div>
                    )}

                    <div
                      className="surface-card"
                      style={{
                        padding: "10px 12px",
                        display: "flex",
                        flexDirection: "column",
                        gap: 8,
                      }}
                    >
                      <Input.TextArea
                        value={inputText}
                        onChange={(e) => setInputText(e.target.value)}
                        autoSize={{ minRows: 1, maxRows: 4 }}
                        variant="borderless"
                        placeholder="输入差旅规划、政策查询、报销草拟或预算归因需求（Enter 发送，Shift+Enter 换行）..."
                        disabled={isStreaming}
                        onPressEnter={(e) => {
                          if (!e.shiftKey) {
                            e.preventDefault();
                            void handleSend();
                          }
                        }}
                        style={{ padding: "2px 4px", fontSize: 14, resize: "none" }}
                      />

                      <div
                        style={{
                          display: "flex",
                          flexWrap: "wrap",
                          justifyContent: "space-between",
                          alignItems: "center",
                          gap: 8,
                          paddingTop: 4,
                          borderTop: "1px solid var(--border-hairline)",
                        }}
                      >
                        <Space size={12} wrap>
                          <Button
                            size="small"
                            type="text"
                            loading={uploading}
                            icon={<Paperclip size={15} />}
                            onClick={() => fileInputRef.current?.click()}
                            disabled={isStreaming}
                          >
                            上传发票凭证
                          </Button>
                          <Tooltip title="开启后出差单将挂起等待主管 OA 审批回调，可在卡片或台账中模拟审批唤醒">
                            <span
                              style={{
                                display: "inline-flex",
                                alignItems: "center",
                                gap: 6,
                                fontSize: 12,
                                color: "var(--ink-secondary)",
                              }}
                            >
                              <Switch
                                size="small"
                                checked={requireAsyncOa}
                                onChange={setRequireAsyncOa}
                              />
                              <span>主管异步 OA 审批</span>
                            </span>
                          </Tooltip>
                        </Space>

                        {isStreaming ? (
                          <Button
                            danger
                            size="small"
                            icon={<Stop size={14} weight="fill" />}
                            onClick={() => void cancelRun()}
                          >
                            停止生成
                          </Button>
                        ) : (
                          <Button
                            type="primary"
                            size="small"
                            icon={<PaperPlaneRight size={14} weight="fill" />}
                            onClick={() => void handleSend()}
                            disabled={!inputText.trim() && uploadedFiles.length === 0}
                            className="tactile-btn"
                            style={{
                              background: "var(--ink-primary)",
                              borderColor: "var(--ink-primary)",
                              paddingInline: 14,
                              height: 30,
                            }}
                          >
                            发送
                          </Button>
                        )}
                      </div>
                    </div>
                  </div>
                </div>
              </>
            )}
          </main>
        </div>
      )}
    </ConfigProvider>
  );
}
