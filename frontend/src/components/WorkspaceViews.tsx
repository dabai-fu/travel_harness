import React, { useState } from "react";
import { Button, Input, Select, Space, Table, message } from "antd";
import {
  ArrowClockwise,
  Check,
  Plus,
  Receipt,
  SlidersHorizontal,
  SuitcaseRolling,
  Trash,
  X,
} from "@phosphor-icons/react";
import { useChatStore } from "../store/chatStore";

const STATUS_BADGE: Record<string, string> = {
  APPROVED: "badge-green",
  CONFIRMED: "badge-green",
  COMPLETED: "badge-green",
  PUSHED_TO_ERP: "badge-green",
  SUBMITTED: "badge-amber",
  PENDING: "badge-amber",
  DRAFT: "badge-neutral",
  REJECTED: "badge-red",
  FAILED: "badge-red",
  CANCELLED: "badge-neutral",
};

export const TripsLedgerView: React.FC = () => {
  const { session, trips, managedTrips, workspaceLoading, fetchWorkspaceData, simulateOaDecision } =
    useChatStore();
  const [scope, setScope] = useState<"mine" | "managed">("mine");
  const [busyOrderId, setBusyOrderId] = useState<number | null>(null);

  const rows = scope === "managed" && session?.role !== "EMPLOYEE" ? managedTrips : trips;

  const handleSimOa = async (orderId: number, action: "APPROVED" | "REJECTED") => {
    setBusyOrderId(orderId);
    try {
      await simulateOaDecision(orderId, action);
      message.success(`已处理差旅单审批 (${action})`);
    } catch (err) {
      message.error(err instanceof Error ? err.message : "操作失败");
    } finally {
      setBusyOrderId(null);
    }
  };

  return (
    <div style={{ maxWidth: 1020, margin: "0 auto", padding: "24px 20px" }}>
      <div
        style={{
          display: "flex",
          flexWrap: "wrap",
          justifyContent: "space-between",
          alignItems: "center",
          gap: 12,
          marginBottom: 18,
        }}
      >
        <div>
          <h2 style={{ margin: 0, fontSize: 20, fontWeight: 600, letterSpacing: "-0.015em" }}>
            差旅申请与途牛预订台账
          </h2>
          <p style={{ margin: "4px 0 0", fontSize: 13, color: "var(--ink-secondary)" }}>
            展示 OA 出差审批单与分段幂等预订回执（去程 / 酒店 / 返程）
          </p>
        </div>

        <Space>
          {session && session.role !== "EMPLOYEE" && (
            <Select
              value={scope}
              onChange={(v) => setScope(v)}
              style={{ width: 150 }}
              options={[
                { label: "我的差旅单", value: "mine" },
                { label: "管辖部门单据", value: "managed" },
              ]}
            />
          )}
          <Button
            icon={<ArrowClockwise size={15} />}
            loading={workspaceLoading}
            onClick={() => void fetchWorkspaceData()}
          >
            刷新
          </Button>
        </Space>
      </div>

      {rows.length === 0 ? (
        <div className="surface-card" style={{ padding: "48px 24px", textAlign: "center" }}>
          <SuitcaseRolling size={34} weight="duotone" color="#8C8A82" />
          <div style={{ marginTop: 10, fontSize: 14, fontWeight: 500 }}>暂无差旅申请记录</div>
          <div style={{ marginTop: 4, fontSize: 12.5, color: "var(--ink-secondary)" }}>
            在协同对话中发起行程规划并确认预订后，单据会实时归档于此。
          </div>
        </div>
      ) : (
        <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
          {rows.map((order) => (
            <div key={order.id} className="surface-card" style={{ padding: "14px 16px" }}>
              <div
                style={{
                  display: "flex",
                  flexWrap: "wrap",
                  justifyContent: "space-between",
                  alignItems: "center",
                  gap: 10,
                }}
              >
                <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
                  <span className="mono-text" style={{ fontSize: 13, fontWeight: 600 }}>
                    {order.order_no}
                  </span>
                  <span className={`badge-pill ${STATUS_BADGE[order.status] || "badge-neutral"}`}>
                    {order.status}
                  </span>
                  <span style={{ fontSize: 13.5, fontWeight: 500 }}>
                    {order.origin_city} → {order.dest_city}
                  </span>
                  <span className="tabular-nums" style={{ fontSize: 12.5, color: "var(--ink-secondary)" }}>
                    {order.start_date} ~ {order.end_date}
                  </span>
                </div>

                <Space>
                  <span className="tabular-nums" style={{ fontSize: 14.5, fontWeight: 600 }}>
                    ¥{Number(order.estimated_amount).toFixed(2)}
                  </span>
                  {order.status === "SUBMITTED" && (
                    <>
                      <Button
                        size="small"
                        type="primary"
                        loading={busyOrderId === order.id}
                        icon={<Check size={13} />}
                        onClick={() => void handleSimOa(order.id, "APPROVED")}
                        style={{ background: "var(--ink-primary)", borderColor: "var(--ink-primary)" }}
                      >
                        模拟审批通过
                      </Button>
                      <Button
                        size="small"
                        danger
                        loading={busyOrderId === order.id}
                        icon={<X size={13} />}
                        onClick={() => void handleSimOa(order.id, "REJECTED")}
                      >
                        驳回
                      </Button>
                    </>
                  )}
                </Space>
              </div>

              {order.bookings && order.bookings.length > 0 && (
                <div
                  style={{
                    marginTop: 10,
                    paddingTop: 10,
                    borderTop: "1px solid var(--border-hairline)",
                    display: "grid",
                    gridTemplateColumns: "repeat(auto-fit, minmax(220px, 1fr))",
                    gap: 8,
                  }}
                >
                  {order.bookings.map((bk) => (
                    <div
                      key={bk.id}
                      style={{
                        padding: "8px 10px",
                        borderRadius: 6,
                        background: "var(--bg-subtle)",
                        border: "1px solid var(--border-hairline)",
                        fontSize: 12,
                      }}
                    >
                      <div style={{ display: "flex", justifyContent: "space-between", marginBottom: 4 }}>
                        <span style={{ fontWeight: 600 }}>
                          段 {bk.segment_no} · {bk.category}
                        </span>
                        <span className={`badge-pill ${STATUS_BADGE[bk.booking_status] || "badge-neutral"}`}>
                          {bk.booking_status}
                        </span>
                      </div>
                      <div style={{ color: "var(--ink-primary)" }}>{bk.vendor_name}</div>
                      <div
                        className="tabular-nums"
                        style={{ color: "var(--ink-secondary)", marginTop: 2 }}
                      >
                        ¥{Number(bk.amount).toFixed(2)} · {bk.external_order_no || "待回写"}
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  );
};

export const ExpensesLedgerView: React.FC = () => {
  const { expenses, workspaceLoading, fetchWorkspaceData } = useChatStore();

  return (
    <div style={{ maxWidth: 1020, margin: "0 auto", padding: "24px 20px" }}>
      <div
        style={{
          display: "flex",
          justifyContent: "space-between",
          alignItems: "center",
          marginBottom: 18,
        }}
      >
        <div>
          <h2 style={{ margin: 0, fontSize: 20, fontWeight: 600, letterSpacing: "-0.015em" }}>
            报销单草稿箱
          </h2>
          <p style={{ margin: "4px 0 0", fontSize: 13, color: "var(--ink-secondary)" }}>
            由多模态识票与持久附件流水线自动生成并推送至企业费控 ERP
          </p>
        </div>
        <Button
          icon={<ArrowClockwise size={15} />}
          loading={workspaceLoading}
          onClick={() => void fetchWorkspaceData()}
        >
          刷新
        </Button>
      </div>

      {expenses.length === 0 ? (
        <div className="surface-card" style={{ padding: "48px 24px", textAlign: "center" }}>
          <Receipt size={34} weight="duotone" color="#8C8A82" />
          <div style={{ marginTop: 10, fontSize: 14, fontWeight: 500 }}>暂无报销草稿</div>
          <div style={{ marginTop: 4, fontSize: 12.5, color: "var(--ink-secondary)" }}>
            在协同对话中上传发票图片并确认草拟后，草稿记录会出现在这里。
          </div>
        </div>
      ) : (
        <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
          {expenses.map((exp) => (
            <div key={exp.id} className="surface-card" style={{ padding: "14px 16px" }}>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                <Space size={10}>
                  <span className="mono-text" style={{ fontSize: 13, fontWeight: 600 }}>
                    {exp.draft_no}
                  </span>
                  <span className={`badge-pill ${STATUS_BADGE[exp.status] || "badge-neutral"}`}>
                    {exp.status}
                  </span>
                  {exp.erp_external_id && (
                    <span className="mono-text" style={{ fontSize: 12, color: "var(--ink-secondary)" }}>
                      ERP: {exp.erp_external_id}
                    </span>
                  )}
                </Space>
                <span className="tabular-nums" style={{ fontSize: 15, fontWeight: 600 }}>
                  ¥{Number(exp.total_amount).toFixed(2)}
                </span>
              </div>

              {exp.invoices_json && exp.invoices_json.length > 0 && (
                <div style={{ marginTop: 10 }}>
                  <Table
                    size="small"
                    pagination={false}
                    rowKey={(r) => `${r.invoice_no}_${r.merchant}`}
                    dataSource={exp.invoices_json}
                    columns={[
                      { title: "票号", dataIndex: "invoice_no", className: "mono-text" },
                      { title: "类别", dataIndex: "category" },
                      { title: "商户/行程", dataIndex: "merchant" },
                      {
                        title: "金额",
                        dataIndex: "amount",
                        align: "right",
                        render: (val: number) => (
                          <span className="tabular-nums">¥{Number(val).toFixed(2)}</span>
                        ),
                      },
                    ]}
                  />
                </div>
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  );
};

export const PreferencesPolicyView: React.FC = () => {
  const { session, preferences, policyRules, upsertPreference, deletePreference } = useChatStore();
  const [prefKey, setPrefKey] = useState("HOTEL_BRAND");
  const [prefVal, setPrefVal] = useState("");
  const [saving, setSaving] = useState(false);

  const handleAdd = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!prefVal.trim()) return;
    setSaving(true);
    try {
      await upsertPreference(prefKey, prefVal.trim());
      setPrefVal("");
      message.success("已保存显式偏好，将优先注入行程规划");
    } finally {
      setSaving(false);
    }
  };

  const t1 = policyRules?.TIER_1;
  const t2 = policyRules?.TIER_2;

  return (
    <div style={{ maxWidth: 1020, margin: "0 auto", padding: "24px 20px" }}>
      <div style={{ marginBottom: 18 }}>
        <h2 style={{ margin: 0, fontSize: 20, fontWeight: 600, letterSpacing: "-0.015em" }}>
          出行偏好记忆与差旅标准
        </h2>
        <p style={{ margin: "4px 0 0", fontSize: 13, color: "var(--ink-secondary)" }}>
          显式设置的偏好（EXPLICIT）受保护，不会被后台 AI 自动推断覆盖
        </p>
      </div>

      {/* Policy Rules Summary */}
      <div
        style={{
          display: "grid",
          gridTemplateColumns: "repeat(auto-fit, minmax(280px, 1fr))",
          gap: 12,
          marginBottom: 18,
        }}
      >
        {[
          { title: `一线城市差标 (${session?.rank_level || ""})`, rule: t1 },
          { title: `二线城市差标 (${session?.rank_level || ""})`, rule: t2 },
        ].map(({ title, rule }) => (
          <div key={title} className="surface-card" style={{ padding: "14px 16px" }}>
            <div style={{ fontSize: 13.5, fontWeight: 600, marginBottom: 10 }}>{title}</div>
            {rule ? (
              <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 8, fontSize: 12.5 }}>
                <div>
                  <span style={{ color: "var(--ink-secondary)" }}>航班舱位：</span>
                  <strong className="mono-text">{rule.flight_cabin}</strong>
                </div>
                <div>
                  <span style={{ color: "var(--ink-secondary)" }}>高铁席别：</span>
                  <strong className="mono-text">{rule.train_seat}</strong>
                </div>
                <div>
                  <span style={{ color: "var(--ink-secondary)" }}>住宿上限：</span>
                  <strong className="tabular-nums">¥{rule.hotel_limit_per_night}/晚</strong>
                </div>
                <div>
                  <span style={{ color: "var(--ink-secondary)" }}>餐补/交通：</span>
                  <strong className="tabular-nums">
                    ¥{rule.meal_allowance_per_day}+¥{rule.local_transport_per_day}/天
                  </strong>
                </div>
              </div>
            ) : (
              <div style={{ fontSize: 12.5, color: "var(--ink-muted)" }}>加载中</div>
            )}
          </div>
        ))}
      </div>

      {/* Add Explicit Preference Form */}
      <div className="surface-card" style={{ padding: "16px", marginBottom: 14 }}>
        <div style={{ fontSize: 13.5, fontWeight: 600, marginBottom: 12 }}>添加或更新显式出行偏好</div>
        <form
          onSubmit={handleAdd}
          style={{
            display: "grid",
            gridTemplateColumns: "200px 1fr auto",
            gap: 10,
            alignItems: "end",
          }}
        >
          <div>
            <label
              htmlFor="pref-key-select"
              style={{ display: "block", fontSize: 12, color: "var(--ink-secondary)", marginBottom: 4 }}
            >
              偏好维度
            </label>
            <Select
              id="pref-key-select"
              value={prefKey}
              onChange={setPrefKey}
              style={{ width: "100%" }}
              options={[
                { label: "酒店品牌 (HOTEL_BRAND)", value: "HOTEL_BRAND" },
                { label: "航司偏好 (AIRLINE)", value: "AIRLINE" },
                { label: "红眼限制 (RED_EYE)", value: "RED_EYE" },
                { label: "高铁席位 (TRAIN_SEAT)", value: "TRAIN_SEAT" },
                { label: "常去商圈 (DEST_AREA)", value: "DEST_AREA" },
              ]}
            />
          </div>
          <div>
            <label
              htmlFor="pref-value-input"
              style={{ display: "block", fontSize: 12, color: "var(--ink-secondary)", marginBottom: 4 }}
            >
              偏好内容
            </label>
            <Input
              id="pref-value-input"
              value={prefVal}
              onChange={(e) => setPrefVal(e.target.value)}
              placeholder="例如：全季酒店,亚朵酒店 或 拒绝"
            />
          </div>
          <Button
            type="primary"
            htmlType="submit"
            loading={saving}
            icon={<Plus size={14} />}
            style={{ background: "var(--ink-primary)", borderColor: "var(--ink-primary)" }}
          >
            保存偏好
          </Button>
        </form>
      </div>

      {/* Preference Table */}
      <div className="surface-card" style={{ padding: "14px 16px" }}>
        {preferences.length === 0 ? (
          <div style={{ padding: "28px 12px", textAlign: "center" }}>
            <SlidersHorizontal size={28} weight="duotone" color="#8C8A82" />
            <div style={{ marginTop: 8, fontSize: 13, color: "var(--ink-secondary)" }}>
              尚未记录个人出行偏好，在对话中表达习惯或上方手动添加后将自动生效。
            </div>
          </div>
        ) : (
          <Table
            size="small"
            pagination={false}
            rowKey="pref_key"
            dataSource={preferences}
            columns={[
              { title: "维度", dataIndex: "pref_key", className: "mono-text" },
              { title: "偏好值", dataIndex: "pref_value" },
              {
                title: "来源",
                dataIndex: "source",
                render: (src: string) => (
                  <span className={`badge-pill ${src === "EXPLICIT" ? "badge-teal" : "badge-neutral"}`}>
                    {src === "EXPLICIT" ? "用户显式" : "AI 提炼"}
                  </span>
                ),
              },
              {
                title: "置信度",
                dataIndex: "confidence",
                render: (c: number) => (
                  <span className="tabular-nums">{(Number(c) * 100).toFixed(0)}%</span>
                ),
              },
              {
                title: "操作",
                align: "right",
                render: (_: unknown, record: { pref_key: string }) => (
                  <Button
                    type="text"
                    size="small"
                    danger
                    icon={<Trash size={14} />}
                    onClick={() => void deletePreference(record.pref_key)}
                  />
                ),
              },
            ]}
          />
        )}
      </div>
    </div>
  );
};
