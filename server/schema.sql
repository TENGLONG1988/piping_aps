-- APS 云端后端：PostgreSQL 行级权限（RLS）显式定义
-- 契约见 spec/cloud-contract.json，角色 viewer / operator / planner / admin。
-- 部署到带后端应用时执行本脚本；本地开发用 SQLite，接口契约一致。

CREATE TYPE aps_role AS ENUM ('viewer', 'operator', 'planner', 'admin');

CREATE TABLE aps_user_role (
  user_id TEXT PRIMARY KEY,
  role aps_role NOT NULL DEFAULT 'viewer',
  workshop TEXT NOT NULL DEFAULT 'ws_carbon'
);

-- 会话级上下文：由内置身份认证在请求进入时注入
-- SET LOCAL aps.user_id = '<当前登录用户>';
-- SET LOCAL aps.workshop = '<当前车间>';
CREATE OR REPLACE FUNCTION aps_current_role() RETURNS aps_role AS $$
  SELECT COALESCE((SELECT role FROM aps_user_role WHERE user_id = current_setting('aps.user_id', true)), 'viewer'::aps_role);
$$ LANGUAGE sql STABLE;
CREATE OR REPLACE FUNCTION aps_current_workshop() RETURNS TEXT AS $$
  SELECT COALESCE(NULLIF(current_setting('aps.workshop', true), ''), 'ws_carbon');
$$ LANGUAGE sql STABLE;

-- 八张业务表均带 workshop / batch，按车间隔离
ALTER TABLE batches       ENABLE ROW LEVEL SECURITY;
ALTER TABLE detail_rows    ENABLE ROW LEVEL SECURITY;
ALTER TABLE reports        ENABLE ROW LEVEL SECURITY;
ALTER TABLE remnants       ENABLE ROW LEVEL SECURITY;
ALTER TABLE params         ENABLE ROW LEVEL SECURITY;
ALTER TABLE imports        ENABLE ROW LEVEL SECURITY;
ALTER TABLE events         ENABLE ROW LEVEL SECURITY;
ALTER TABLE stage_runs     ENABLE ROW LEVEL SECURITY;

-- 读取：viewer 及以上可读本车间数据
CREATE POLICY p_read ON batches    FOR SELECT USING (workshop = aps_current_workshop());
CREATE POLICY p_read ON detail_rows FOR SELECT USING (batch IN (SELECT id FROM batches WHERE workshop = aps_current_workshop()));
CREATE POLICY p_read ON reports    FOR SELECT USING (batch IN (SELECT id FROM batches WHERE workshop = aps_current_workshop()));
CREATE POLICY p_read ON remnants   FOR SELECT USING (batch IN (SELECT id FROM batches WHERE workshop = aps_current_workshop()));
CREATE POLICY p_read ON params     FOR SELECT USING (workshop = aps_current_workshop());
CREATE POLICY p_read ON imports    FOR SELECT USING (batch IN (SELECT id FROM batches WHERE workshop = aps_current_workshop()));
CREATE POLICY p_read ON events     FOR SELECT USING (batch IN (SELECT id FROM batches WHERE workshop = aps_current_workshop()));
CREATE POLICY p_read ON stage_runs FOR SELECT USING (batch IN (SELECT id FROM batches WHERE workshop = aps_current_workshop()));

-- 写入：operator 可报工与登记余料入库编号
CREATE POLICY p_report ON reports FOR INSERT WITH CHECK (
  aps_current_role() IN ('operator','planner','admin') AND
  batch IN (SELECT id FROM batches WHERE workshop = aps_current_workshop()));
CREATE POLICY p_report_upd ON reports FOR UPDATE USING (
  aps_current_role() IN ('operator','planner','admin'));
CREATE POLICY p_remnant ON remnants FOR INSERT WITH CHECK (
  aps_current_role() IN ('operator','planner','admin') AND
  batch IN (SELECT id FROM batches WHERE workshop = aps_current_workshop()));
CREATE POLICY p_remnant_upd ON remnants FOR UPDATE USING (
  aps_current_role() IN ('operator','planner','admin'));

-- 写入：planner 可导入、触发计算、改参数、记事件
CREATE POLICY p_import ON imports FOR INSERT WITH CHECK (aps_current_role() IN ('planner','admin'));
CREATE POLICY p_event ON events FOR INSERT WITH CHECK (aps_current_role() IN ('planner','admin'));
CREATE POLICY p_stage ON stage_runs FOR INSERT WITH CHECK (aps_current_role() IN ('planner','admin'));
CREATE POLICY p_param ON params FOR INSERT WITH CHECK (aps_current_role() IN ('planner','admin') AND workshop = aps_current_workshop());
CREATE POLICY p_param_upd ON params FOR UPDATE USING (aps_current_role() IN ('planner','admin'));
CREATE POLICY p_batch ON batches FOR INSERT WITH CHECK (aps_current_role() IN ('planner','admin'));

-- admin 全量放行（含口径版本管理与角色授权）
CREATE POLICY p_admin ON batches    FOR ALL USING (aps_current_role() = 'admin');
CREATE POLICY p_admin ON params     FOR ALL USING (aps_current_role() = 'admin');
CREATE POLICY p_admin ON stage_runs FOR ALL USING (aps_current_role() = 'admin');
