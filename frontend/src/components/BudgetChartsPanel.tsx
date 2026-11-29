import React from "react";
import {
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  Legend,
  Line,
  LineChart,
  Pie,
  PieChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import type { ChartPayload } from "../types/sse";

const INSTITUTIONAL_PALETTE = ["#0F4C5C", "#B85D3B", "#C8963E", "#3F6E58"];

export const BudgetChartsPanel: React.FC<{ charts: ChartPayload[] }> = ({ charts }) => {
  return (
    <div
      style={{
        display: "grid",
        gridTemplateColumns: "repeat(auto-fit, minmax(320px, 1fr))",
        gap: 12,
        marginTop: 14,
        marginBottom: 14,
      }}
    >
      {charts.map((chart, cIdx) => (
        <div
          key={chart.chart_id}
          className="surface-card"
          style={{
            padding: "14px 16px",
            gridColumn: chart.type === "bar" ? "1 / -1" : undefined,
          }}
        >
          <div
            style={{
              fontSize: 13,
              fontWeight: 600,
              color: "var(--ink-primary)",
              marginBottom: 12,
              paddingBottom: 8,
              borderBottom: "1px solid var(--border-hairline)",
            }}
          >
            {chart.title}
          </div>
          <div style={{ width: "100%", height: 250 }}>
            <ResponsiveContainer>
              {chart.type === "bar" ? (
                <BarChart data={chart.data}>
                  <CartesianGrid strokeDasharray="3 3" stroke="#ECEAE4" />
                  <XAxis dataKey={chart.x_key} tick={{ fontSize: 12, fill: "#5E5D58" }} />
                  <YAxis tick={{ fontSize: 12, fill: "#5E5D58" }} />
                  <Tooltip
                    contentStyle={{
                      borderRadius: 8,
                      border: "1px solid #E6E4DD",
                      fontSize: 12,
                    }}
                  />
                  <Legend wrapperStyle={{ fontSize: 12 }} />
                  {chart.series.map((s, sIdx) => (
                    <Bar
                      key={s.dataKey}
                      dataKey={s.dataKey}
                      name={s.name}
                      fill={INSTITUTIONAL_PALETTE[(cIdx + sIdx) % INSTITUTIONAL_PALETTE.length]}
                      radius={[4, 4, 0, 0]}
                    />
                  ))}
                </BarChart>
              ) : chart.type === "line" ? (
                <LineChart data={chart.data}>
                  <CartesianGrid strokeDasharray="3 3" stroke="#ECEAE4" />
                  <XAxis dataKey={chart.x_key} tick={{ fontSize: 12, fill: "#5E5D58" }} />
                  <YAxis tick={{ fontSize: 12, fill: "#5E5D58" }} />
                  <Tooltip
                    contentStyle={{
                      borderRadius: 8,
                      border: "1px solid #E6E4DD",
                      fontSize: 12,
                    }}
                  />
                  <Legend wrapperStyle={{ fontSize: 12 }} />
                  {chart.series.map((s, sIdx) => (
                    <Line
                      key={s.dataKey}
                      type="monotone"
                      dataKey={s.dataKey}
                      name={s.name}
                      stroke={INSTITUTIONAL_PALETTE[(cIdx + sIdx) % INSTITUTIONAL_PALETTE.length]}
                      strokeWidth={2}
                      dot={{ r: 3 }}
                    />
                  ))}
                </LineChart>
              ) : (
                <PieChart>
                  <Pie
                    data={chart.data}
                    dataKey="value"
                    nameKey="name"
                    cx="50%"
                    cy="50%"
                    outerRadius={82}
                    innerRadius={42}
                    paddingAngle={2}
                    label
                  >
                    {chart.data.map((_, idx) => (
                      <Cell key={idx} fill={INSTITUTIONAL_PALETTE[idx % INSTITUTIONAL_PALETTE.length]} />
                    ))}
                  </Pie>
                  <Tooltip
                    contentStyle={{
                      borderRadius: 8,
                      border: "1px solid #E6E4DD",
                      fontSize: 12,
                    }}
                  />
                  <Legend wrapperStyle={{ fontSize: 12 }} />
                </PieChart>
              )}
            </ResponsiveContainer>
          </div>
        </div>
      ))}
    </div>
  );
};
