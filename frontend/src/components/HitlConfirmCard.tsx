import React, { useState } from "react";
import { Button, Space } from "antd";
import { Check, ClockCountdown, ShieldCheck, X } from "@phosphor-icons/react";
import type { HitlPayload } from "../types/sse";
import { TravelOptionCards } from "./TravelOptionCards";

interface Props {
  hitl: HitlPayload;
  onConfirm: (decision: "CONFIRMED" | "REJECTED", selectedOptionId?: string) => Promise<void>;
  onSimulateOa?: (orderId: number, action: "APPROVED" | "REJECTED") => Promise<void>;
}

export const HitlConfirmCard: React.FC<Props> = ({ hitl, onConfirm, onSimulateOa }) => {
  const defaultOptId = hitl.options?.[2]?.option_id || hitl.options?.[0]?.option_id;
  const [selectedOptId, setSelectedOptId] = useState<string | undefined>(defaultOptId);
  const [submitting, setSubmitting] = useState(false);

  const isOaWebhookWait = hitl.waiting_for === "OA_APPROVAL_WEBHOOK";

  const handleAction = async (decision: "CONFIRMED" | "REJECTED") => {
    setSubmitting(true);
    try {
      await onConfirm(decision, selectedOptId);
    } finally {
      setSubmitting(false);
    }
  };

  const handleSimOa = async (action: "APPROVED" | "REJECTED") => {
    if (!onSimulateOa || !hitl.travel_order_id) return;
    setSubmitting(true);
    try {
      await onSimulateOa(hitl.travel_order_id, action);
    } finally {
      setSubmitting(false);
    }
  };

  if (isOaWebhookWait) {
    return (
      <div
        className="surface-card"
        style={{
          marginTop: 14,
          padding: "16px 18px",
          borderColor: "#DFC98B",
          background: "#FCFBF7",
        }}
      >
        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: 10 }}>
          <Space size={8}>
            <ClockCountdown size={18} color="#8A5A00" />
            <span style={{ fontSize: 14, fontWeight: 600 }}>等待企业 OA 主管异步审批回调</span>
          </Space>
          <span className="badge-pill badge-amber">OA_APPROVAL_WEBHOOK</span>
        </div>

        <p style={{ margin: "0 0 12px", fontSize: 13, color: "var(--ink-secondary)", lineHeight: 1.6 }}>
          出差申请单已挂起保存至断点检查点，等待外部 OA 回调{" "}
          <code className="mono-text">/api/webhook/oa-approval</code> 唤醒后自动复核途牛实时价格并下单。
          {hitl.oa_external_id && (
            <span>
              {" "}
              OA 单号：<strong className="mono-text">{hitl.oa_external_id}</strong>
            </span>
          )}
        </p>

        {onSimulateOa && hitl.travel_order_id && (
          <Space>
            <Button
              type="primary"
              loading={submitting}
              onClick={() => handleSimOa("APPROVED")}
              icon={<Check size={14} />}
              style={{ background: "var(--ink-primary)", borderColor: "var(--ink-primary)" }}
            >
              演示：模拟主管 OA 审批通过
            </Button>
            <Button
              danger
              loading={submitting}
              onClick={() => handleSimOa("REJECTED")}
              icon={<X size={14} />}
            >
              演示：模拟主管驳回
            </Button>
          </Space>
        )}
      </div>
    );
  }

  return (
    <div
      className="surface-card"
      style={{
        marginTop: 14,
        padding: "16px 18px",
        borderColor: "#DFC98B",
        background: "#FCFBF7",
      }}
    >
      <div
        style={{
          display: "flex",
          flexWrap: "wrap",
          justifyContent: "space-between",
          alignItems: "center",
          gap: 8,
          marginBottom: 10,
        }}
      >
        <Space size={8}>
          <ShieldCheck size={18} color="#0F4C5C" />
          <span style={{ fontSize: 14.5, fontWeight: 600, color: "var(--ink-primary)" }}>
            {hitl.title}
          </span>
        </Space>
        <span className="badge-pill badge-amber">HITL 授权确认</span>
      </div>

      <div
        style={{
          padding: "10px 12px",
          borderRadius: 6,
          background: "#FFFFFF",
          border: "1px solid var(--border-hairline)",
          fontSize: 13,
          color: "var(--ink-secondary)",
          lineHeight: 1.6,
          marginBottom: 12,
        }}
      >
        {hitl.description}
      </div>

      {hitl.options && hitl.options.length > 0 && (
        <TravelOptionCards
          options={hitl.options}
          selectedId={selectedOptId}
          onSelect={setSelectedOptId}
        />
      )}

      <div
        style={{
          display: "grid",
          gridTemplateColumns: "repeat(auto-fit, minmax(220px, 1fr))",
          gap: 8,
          padding: "10px 12px",
          borderRadius: 6,
          background: "#F5F3EC",
          fontSize: 12,
          marginBottom: 14,
        }}
      >
        <div>
          <span style={{ color: "var(--ink-muted)" }}>受控执行工具：</span>
          <span className="mono-text" style={{ fontWeight: 600, color: "var(--ink-primary)" }}>
            {hitl.tool_name}
          </span>
        </div>
        <div>
          <span style={{ color: "var(--ink-muted)" }}>防篡改指纹 (action_hash)：</span>
          <span className="tabular-nums" style={{ fontWeight: 600, color: "var(--ink-primary)" }}>
            {hitl.action_hash.slice(0, 16)}...
          </span>
        </div>
      </div>

      <Space>
        <Button
          type="primary"
          loading={submitting}
          onClick={() => handleAction("CONFIRMED")}
          icon={<Check size={14} />}
          className="tactile-btn"
          style={{
            background: "var(--ink-primary)",
            borderColor: "var(--ink-primary)",
            fontWeight: 500,
          }}
        >
          确认并执行
        </Button>
        <Button
          loading={submitting}
          onClick={() => handleAction("REJECTED")}
          icon={<X size={14} />}
          className="tactile-btn"
        >
          拒绝 / 取消
        </Button>
      </Space>
    </div>
  );
};
