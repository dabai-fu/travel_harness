import React, { useState } from "react";
import { Alert, Button, Input, Segmented, Select } from "antd";
import { ArrowRight, Buildings, LockKey, ShieldCheck, UserCircle } from "@phosphor-icons/react";

export const DEMO_ACCOUNTS = [
  {
    username: "alice",
    tenantId: "T001",
    name: "林小雨",
    roleLabel: "普通员工",
    meta: "P6 · 华东业务交付部 · 星云科技",
  },
  {
    username: "mgr_east",
    tenantId: "T001",
    name: "陈志远",
    roleLabel: "部门主管",
    meta: "P8 · 华东业务交付部 · 星云科技",
  },
  {
    username: "vp_rd",
    tenantId: "T001",
    name: "王建国",
    roleLabel: "研发总监",
    meta: "P9 · 研发中心(含子部门) · 星云科技",
  },
  {
    username: "finance_bp",
    tenantId: "T001",
    name: "苏静",
    roleLabel: "财务 BP",
    meta: "FINANCE_ADMIN · 全公司预算 · 星云科技",
  },
];

interface Props {
  onLogin: (username: string, tenantId: string, password: string) => Promise<void>;
}

export const LoginPortal: React.FC<Props> = ({ onLogin }) => {
  const [mode, setMode] = useState<"quick" | "password">("quick");
  const [selectedDemo, setSelectedDemo] = useState("alice");
  const [tenantId, setTenantId] = useState("T001");
  const [username, setUsername] = useState("alice");
  const [password, setPassword] = useState("123456");
  const [submitting, setSubmitting] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const handleQuickLogin = async () => {
    setErrorMsg(null);
    setSubmitting(true);
    try {
      await onLogin(selectedDemo, "T001", "123456");
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "登录失败");
    } finally {
      setSubmitting(false);
    }
  };

  const handleCredentialLogin = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!username.trim()) {
      setErrorMsg("请输入企业账号");
      return;
    }
    setErrorMsg(null);
    setSubmitting(true);
    try {
      await onLogin(username.trim(), tenantId, password);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "登录失败");
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div
      style={{
        minHeight: "100dvh",
        display: "grid",
        gridTemplateColumns: "repeat(auto-fit, minmax(340px, 1fr))",
        background: "var(--bg-canvas)",
      }}
    >
      {/* Left Architectural Dark Slate Context Column */}
      <div
        className="login-blueprint-bg desktop-only"
        style={{
          padding: "56px 48px",
          color: "#F4F3EF",
          display: "flex",
          flexDirection: "column",
          justifyContent: "space-between",
          borderRight: "1px solid #26272B",
        }}
      >
        <div>
          <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
            <div
              style={{
                width: 30,
                height: 30,
                borderRadius: 6,
                background: "#F4F3EF",
                color: "#141517",
                display: "flex",
                alignItems: "center",
                justifyContent: "center",
                fontWeight: 700,
                fontSize: 14,
              }}
            >
              PT
            </div>
            <span style={{ fontSize: 15, fontWeight: 600, letterSpacing: "0.01em" }}>
              PyTravel Workspace
            </span>
          </div>

          <h1
            style={{
              marginTop: 56,
              marginBottom: 16,
              fontSize: 34,
              fontWeight: 600,
              lineHeight: 1.2,
              letterSpacing: "-0.025em",
              color: "#FFFFFF",
              maxWidth: 440,
            }}
          >
            企业差旅协同与费控归因工作台
          </h1>
          <p
            style={{
              fontSize: 14,
              lineHeight: 1.7,
              color: "#A3A3A0",
              maxWidth: 440,
            }}
          >
            将行程规划、差标校验、人工拍板确认、OA 异步审批与财务沙箱精算收敛于同一条可审计工作流。
          </p>
        </div>

        <div
          style={{
            display: "grid",
            gridTemplateColumns: "1fr 1fr",
            gap: 16,
            borderTop: "1px solid rgba(255,255,255,0.1)",
            paddingTop: 24,
          }}
        >
          <div>
            <div className="tabular-nums" style={{ fontSize: 12, color: "#8C8D92", marginBottom: 4 }}>
              ISOLATION
            </div>
            <div style={{ fontSize: 13, color: "#E5E5E0", fontWeight: 500 }}>
              PG RLS + 部门树隔离
            </div>
          </div>
          <div>
            <div className="tabular-nums" style={{ fontSize: 12, color: "#8C8D92", marginBottom: 4 }}>
              SAFEGUARD
            </div>
            <div style={{ fontSize: 13, color: "#E5E5E0", fontWeight: 500 }}>
              HITL 双重哈希防篡改
            </div>
          </div>
          <div>
            <div className="tabular-nums" style={{ fontSize: 12, color: "#8C8D92", marginBottom: 4 }}>
              PRECISION
            </div>
            <div style={{ fontSize: 13, color: "#E5E5E0", fontWeight: 500 }}>
              沙箱 Decimal 零幻觉校验
            </div>
          </div>
          <div>
            <div className="tabular-nums" style={{ fontSize: 12, color: "#8C8D92", marginBottom: 4 }}>
              STORAGE
            </div>
            <div style={{ fontSize: 13, color: "#E5E5E0", fontWeight: 500 }}>
              持久对象存储 + 签名直读
            </div>
          </div>
        </div>
      </div>

      {/* Right Clean Auth Form Column */}
      <div
        style={{
          display: "flex",
          alignItems: "center",
          justifyContent: "center",
          padding: "32px 24px",
        }}
      >
        <div
          className="surface-card"
          style={{
            width: "100%",
            maxWidth: 440,
            padding: "32px 28px",
          }}
        >
          <div style={{ marginBottom: 20 }}>
            <div style={{ fontSize: 12, fontWeight: 500, color: "var(--accent-teal)", marginBottom: 6 }}>
              多租户身份认证
            </div>
            <h2 style={{ margin: 0, fontSize: 20, fontWeight: 600, letterSpacing: "-0.015em" }}>
              进入企业协同工作台
            </h2>
          </div>

          <Segmented
            block
            value={mode}
            onChange={(v) => {
              setMode(v as "quick" | "password");
              setErrorMsg(null);
            }}
            options={[
              { label: "体验角色直连", value: "quick" },
              { label: "企业账号登录", value: "password" },
            ]}
            style={{ marginBottom: 20 }}
          />

          {errorMsg && (
            <Alert type="error" showIcon message={errorMsg} style={{ marginBottom: 16 }} />
          )}

          {mode === "quick" ? (
            <div>
              <div style={{ fontSize: 12, fontWeight: 500, color: "var(--ink-secondary)", marginBottom: 8 }}>
                选择角色身份（星云科技 T001，点击直接登录）
              </div>
              <div style={{ display: "flex", flexDirection: "column", gap: 8, marginBottom: 20 }}>
                {DEMO_ACCOUNTS.map((acc) => {
                  const active = selectedDemo === acc.username;
                  return (
                    <button
                      key={acc.username}
                      type="button"
                      onClick={() => setSelectedDemo(acc.username)}
                      className="tactile-btn"
                      style={{
                        textAlign: "left",
                        padding: "11px 12px",
                        borderRadius: 8,
                        border: active ? "1px solid var(--accent-teal)" : "1px solid var(--border-hairline)",
                        background: active ? "var(--accent-teal-soft)" : "var(--bg-surface)",
                        cursor: "pointer",
                        display: "flex",
                        justifyContent: "space-between",
                        alignItems: "center",
                      }}
                    >
                      <div>
                        <div style={{ fontSize: 13.5, fontWeight: 600, color: "var(--ink-primary)" }}>
                          {acc.name}
                          <span
                            className="badge-pill badge-neutral"
                            style={{ marginLeft: 8, fontSize: 11 }}
                          >
                            {acc.roleLabel}
                          </span>
                        </div>
                        <div style={{ fontSize: 12, color: "var(--ink-secondary)", marginTop: 2 }}>
                          {acc.meta}
                        </div>
                      </div>
                      <UserCircle
                        size={18}
                        weight={active ? "fill" : "regular"}
                        color={active ? "#0F4C5C" : "#8C8A82"}
                      />
                    </button>
                  );
                })}
              </div>

              <Button
                type="primary"
                size="large"
                block
                loading={submitting}
                onClick={handleQuickLogin}
                icon={<ArrowRight size={16} weight="regular" />}
                iconPosition="end"
                style={{
                  background: "var(--ink-primary)",
                  borderColor: "var(--ink-primary)",
                  height: 42,
                  fontWeight: 500,
                }}
              >
                进入工作台
              </Button>
            </div>
          ) : (
            <form onSubmit={handleCredentialLogin}>
              <div style={{ marginBottom: 14 }}>
                <label
                  htmlFor="login-tenant"
                  style={{ display: "block", fontSize: 12.5, fontWeight: 500, color: "var(--ink-secondary)", marginBottom: 6 }}
                >
                  所属企业租户
                </label>
                <Select
                  id="login-tenant"
                  value={tenantId}
                  onChange={setTenantId}
                  style={{ width: "100%" }}
                  size="large"
                  options={[
                    { label: "T001 · 星云科技有限公司", value: "T001" },
                    { label: "T002 · 远航智能制造集团", value: "T002" },
                  ]}
                  suffixIcon={<Buildings size={15} />}
                />
              </div>

              <div style={{ marginBottom: 14 }}>
                <label
                  htmlFor="login-username"
                  style={{ display: "block", fontSize: 12.5, fontWeight: 500, color: "var(--ink-secondary)", marginBottom: 6 }}
                >
                  企业账号
                </label>
                <Input
                  id="login-username"
                  size="large"
                  value={username}
                  onChange={(e) => setUsername(e.target.value)}
                  placeholder="例如 alice / mgr_east / carol"
                  prefix={<UserCircle size={16} color="#8C8A82" />}
                />
              </div>

              <div style={{ marginBottom: 20 }}>
                <label
                  htmlFor="login-password"
                  style={{ display: "block", fontSize: 12.5, fontWeight: 500, color: "var(--ink-secondary)", marginBottom: 6 }}
                >
                  登录密码
                </label>
                <Input.Password
                  id="login-password"
                  size="large"
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  placeholder="演示环境默认密码 123456"
                  prefix={<LockKey size={16} color="#8C8A82" />}
                />
              </div>

              <Button
                type="primary"
                htmlType="submit"
                size="large"
                block
                loading={submitting}
                style={{
                  background: "var(--ink-primary)",
                  borderColor: "var(--ink-primary)",
                  height: 42,
                  fontWeight: 500,
                }}
              >
                验证并登录
              </Button>
            </form>
          )}

          <div
            style={{
              marginTop: 18,
              paddingTop: 14,
              borderTop: "1px solid var(--border-hairline)",
              display: "flex",
              alignItems: "center",
              gap: 6,
              fontSize: 12,
              color: "var(--ink-muted)",
            }}
          >
            <ShieldCheck size={15} weight="regular" />
            <span>JWT 滑动会话与租户行级安全隔离自动生效</span>
          </div>
        </div>
      </div>
    </div>
  );
};
