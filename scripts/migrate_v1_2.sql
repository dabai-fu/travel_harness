-- ==============================================================================
-- PyTravel-Harness v1.1 -> v1.2 在线增量数据库迁移脚本（100% 幂等，可重复执行）
-- 适用场景：服务器已有运行中的 PostgreSQL 16 数据卷（pgdata），不会重跑 init_db.sql。
-- ==============================================================================

ALTER TABLE chat_conversation
    ADD COLUMN IF NOT EXISTS summary_json JSONB NOT NULL DEFAULT '{}';

CREATE TABLE IF NOT EXISTS uploaded_file (
    id VARCHAR(64) PRIMARY KEY,
    tenant_id VARCHAR(64) NOT NULL,
    user_id VARCHAR(64) NOT NULL,
    conversation_id VARCHAR(64),
    filename VARCHAR(255) NOT NULL,
    mime_type VARCHAR(128) NOT NULL,
    size_bytes BIGINT NOT NULL,
    sha256 CHAR(64) NOT NULL,
    storage_provider VARCHAR(32) NOT NULL DEFAULT 'local',
    storage_key VARCHAR(512) NOT NULL,
    created_at TIMESTAMPTZ(3) NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_uploaded_file_tenant_user
    ON uploaded_file (tenant_id, user_id, created_at DESC);

ALTER TABLE uploaded_file ENABLE ROW LEVEL SECURITY;
ALTER TABLE uploaded_file FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON uploaded_file;
CREATE POLICY tenant_isolation ON uploaded_file
    USING (tenant_id = current_setting('app.tenant_id', true));

GRANT ALL PRIVILEGES ON TABLE uploaded_file TO pytravel_app;
