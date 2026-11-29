import React from "react";
import { AirplaneTakeoff, Bed, CheckCircle, Train, WarningCircle } from "@phosphor-icons/react";
import type { TripOption } from "../types/sse";

interface Props {
  options: TripOption[];
  selectedId?: string;
  onSelect?: (optionId: string) => void;
}

const LABEL_BADGE_CLASS: Record<string, string> = {
  最省钱: "badge-green",
  最省时: "badge-teal",
  最合规: "badge-amber",
  最舒适: "badge-neutral",
};

export const TravelOptionCards: React.FC<Props> = ({ options, selectedId, onSelect }) => {
  return (
    <div
      style={{
        display: "grid",
        gridTemplateColumns: "repeat(auto-fit, minmax(300px, 1fr))",
        gap: 12,
        marginTop: 12,
        marginBottom: 12,
      }}
    >
      {options.map((opt) => {
        const isSelected = selectedId === opt.option_id;
        const badgeClass = LABEL_BADGE_CLASS[opt.label] || "badge-neutral";
        const OutIcon = opt.outbound.category === "TRAIN" ? Train : AirplaneTakeoff;
        const InIcon = opt.inbound.category === "TRAIN" ? Train : AirplaneTakeoff;

        return (
          <div
            key={opt.option_id}
            onClick={() => onSelect?.(opt.option_id)}
            role={onSelect ? "button" : undefined}
            tabIndex={onSelect ? 0 : undefined}
            onKeyDown={(e) => {
              if (onSelect && (e.key === "Enter" || e.key === " ")) {
                e.preventDefault();
                onSelect(opt.option_id);
              }
            }}
            className="surface-card surface-card-hover tactile-btn"
            style={{
              padding: "14px 16px",
              cursor: onSelect ? "pointer" : "default",
              borderColor: isSelected ? "var(--accent-teal)" : "var(--border-hairline)",
              boxShadow: isSelected ? "0 0 0 1px var(--accent-teal)" : undefined,
              background: isSelected ? "#F7FAFB" : "var(--bg-surface)",
              display: "flex",
              flexDirection: "column",
              justifyContent: "space-between",
              gap: 10,
            }}
          >
            <div>
              {/* Header: Label Pill + Price */}
              <div
                style={{
                  display: "flex",
                  justifyContent: "space-between",
                  alignItems: "center",
                  paddingBottom: 10,
                  borderBottom: "1px solid var(--border-hairline)",
                }}
              >
                <span className={`badge-pill ${badgeClass}`}>{opt.label}</span>
                <span className="tabular-nums" style={{ fontSize: 16, fontWeight: 600, color: "var(--ink-primary)" }}>
                  ¥{opt.total_price.toFixed(2)}
                </span>
              </div>

              {/* Legs & Hotel */}
              <div style={{ display: "flex", flexDirection: "column", gap: 8, marginTop: 10, fontSize: 12.5 }}>
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
                  <div style={{ display: "flex", alignItems: "center", gap: 6, color: "var(--ink-primary)" }}>
                    <OutIcon size={15} color="#5E5D58" />
                    <span style={{ fontWeight: 500 }}>{opt.outbound.carrier_or_train_no}</span>
                    <span className="tabular-nums" style={{ color: "var(--ink-secondary)" }}>
                      {opt.outbound.depart_time}-{opt.outbound.arrive_time}
                    </span>
                  </div>
                  <span className="tabular-nums" style={{ color: "var(--ink-secondary)" }}>
                    ¥{opt.outbound.price}
                  </span>
                </div>

                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
                  <div style={{ display: "flex", alignItems: "center", gap: 6, color: "var(--ink-primary)" }}>
                    <Bed size={15} color="#5E5D58" />
                    <span style={{ fontWeight: 500 }}>{opt.hotel.hotel_name}</span>
                    <span style={{ color: "var(--ink-secondary)" }}>{opt.hotel.nights}晚</span>
                  </div>
                  <span className="tabular-nums" style={{ color: "var(--ink-secondary)" }}>
                    ¥{opt.hotel.total_price}
                  </span>
                </div>

                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
                  <div style={{ display: "flex", alignItems: "center", gap: 6, color: "var(--ink-primary)" }}>
                    <InIcon size={15} color="#5E5D58" />
                    <span style={{ fontWeight: 500 }}>{opt.inbound.carrier_or_train_no}</span>
                    <span className="tabular-nums" style={{ color: "var(--ink-secondary)" }}>
                      {opt.inbound.depart_time}-{opt.inbound.arrive_time}
                    </span>
                  </div>
                  <span className="tabular-nums" style={{ color: "var(--ink-secondary)" }}>
                    ¥{opt.inbound.price}
                  </span>
                </div>
              </div>
            </div>

            {/* Footer: Compliance Indicator */}
            <div style={{ paddingTop: 8, borderTop: "1px dashed var(--border-hairline)" }}>
              <span className={`badge-pill ${opt.is_policy_compliant ? "badge-green" : "badge-amber"}`}>
                {opt.is_policy_compliant ? (
                  <CheckCircle size={13} weight="fill" />
                ) : (
                  <WarningCircle size={13} weight="fill" />
                )}
                <span>{opt.is_policy_compliant ? "差标 100% 合规" : opt.compliance_notes[0] || "需超标说明"}</span>
              </span>
            </div>
          </div>
        );
      })}
    </div>
  );
};
