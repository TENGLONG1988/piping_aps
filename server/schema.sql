-- APS 云端后端：PostgreSQL 行级权限（RLS）显式定义
-- 与 server/auth.py 角色枚举严格一致：admin / editor / viewer / pending
-- 覆盖全站 26 张业务与系统表（对应 server/app.py, auth.py, energy.py, exc.py, plan.py, project.py, project_demand.py）
-- 部署到 PostgreSQL 时执行本脚本；本地开发用 SQLite，接口契约与鉴权语义一致。

CREATE TYPE aps_role AS ENUM ('admin', 'editor', 'viewer', 'pending');

CREATE TABLE IF NOT EXISTS aps_user_role (
  user_id TEXT PRIMARY KEY,
  role aps_role NOT NULL DEFAULT 'viewer',
  workshop TEXT NOT NULL DEFAULT 'ws_carbon'
);

-- 会话级上下文：由内置身份认证在请求进入时注入
-- SET LOCAL aps.user_id = '<当前登录用户>';
-- SET LOCAL aps.workshop = '<当前车间>';
CREATE OR REPLACE FUNCTION aps_current_role() RETURNS aps_role AS $$
  SELECT COALESCE((SELECT role FROM aps_user_role WHERE user_id = current_setting('aps.user_id', true)), 'pending'::aps_role);
$$ LANGUAGE sql STABLE;

CREATE OR REPLACE FUNCTION aps_current_workshop() RETURNS TEXT AS $$
  SELECT COALESCE(NULLIF(current_setting('aps.workshop', true), ''), 'ws_carbon');
$$ LANGUAGE sql STABLE;

-- ============================================================================
-- 1. 排产与车间作业域（9 张表：按车间隔离）
-- ============================================================================
ALTER TABLE batches        ENABLE ROW LEVEL SECURITY;
ALTER TABLE detail_rows    ENABLE ROW LEVEL SECURITY;
ALTER TABLE reports        ENABLE ROW LEVEL SECURITY;
ALTER TABLE remnants       ENABLE ROW LEVEL SECURITY;
ALTER TABLE params         ENABLE ROW LEVEL SECURITY;
ALTER TABLE imports        ENABLE ROW LEVEL SECURITY;
ALTER TABLE events         ENABLE ROW LEVEL SECURITY;
ALTER TABLE stage_runs     ENABLE ROW LEVEL SECURITY;
ALTER TABLE app_layout     ENABLE ROW LEVEL SECURITY;

-- 已登录用户（viewer / editor / admin）可读本车间数据
CREATE POLICY p_read ON batches     FOR SELECT USING (aps_current_role() IN ('viewer','editor','admin') AND workshop = aps_current_workshop());
CREATE POLICY p_read ON detail_rows FOR SELECT USING (aps_current_role() IN ('viewer','editor','admin') AND batch IN (SELECT id FROM batches WHERE workshop = aps_current_workshop()));
CREATE POLICY p_read ON reports     FOR SELECT USING (aps_current_role() IN ('viewer','editor','admin') AND batch IN (SELECT id FROM batches WHERE workshop = aps_current_workshop()));
CREATE POLICY p_read ON remnants    FOR SELECT USING (aps_current_role() IN ('viewer','editor','admin') AND batch IN (SELECT id FROM batches WHERE workshop = aps_current_workshop()));
CREATE POLICY p_read ON params      FOR SELECT USING (aps_current_role() IN ('viewer','editor','admin') AND workshop = aps_current_workshop());
CREATE POLICY p_read ON imports     FOR SELECT USING (aps_current_role() IN ('viewer','editor','admin') AND batch IN (SELECT id FROM batches WHERE workshop = aps_current_workshop()));
CREATE POLICY p_read ON events      FOR SELECT USING (aps_current_role() IN ('viewer','editor','admin') AND batch IN (SELECT id FROM batches WHERE workshop = aps_current_workshop()));
CREATE POLICY p_read ON stage_runs  FOR SELECT USING (aps_current_role() IN ('viewer','editor','admin') AND batch IN (SELECT id FROM batches WHERE workshop = aps_current_workshop()));
CREATE POLICY p_read ON app_layout  FOR SELECT USING (aps_current_role() IN ('viewer','editor','admin'));

-- editor / admin 可写入作业与排产表
CREATE POLICY p_write ON reports    FOR ALL USING (aps_current_role() IN ('editor','admin') AND batch IN (SELECT id FROM batches WHERE workshop = aps_current_workshop()));
CREATE POLICY p_write ON remnants   FOR ALL USING (aps_current_role() IN ('editor','admin') AND batch IN (SELECT id FROM batches WHERE workshop = aps_current_workshop()));
CREATE POLICY p_write ON imports    FOR ALL USING (aps_current_role() IN ('editor','admin') AND batch IN (SELECT id FROM batches WHERE workshop = aps_current_workshop()));
CREATE POLICY p_write ON events     FOR ALL USING (aps_current_role() IN ('editor','admin') AND batch IN (SELECT id FROM batches WHERE workshop = aps_current_workshop()));
CREATE POLICY p_write ON stage_runs FOR ALL USING (aps_current_role() IN ('editor','admin') AND batch IN (SELECT id FROM batches WHERE workshop = aps_current_workshop()));
CREATE POLICY p_write ON params     FOR ALL USING (aps_current_role() IN ('editor','admin') AND workshop = aps_current_workshop());
CREATE POLICY p_write ON batches    FOR ALL USING (aps_current_role() IN ('editor','admin') AND workshop = aps_current_workshop());
CREATE POLICY p_write ON detail_rows FOR ALL USING (aps_current_role() IN ('editor','admin') AND batch IN (SELECT id FROM batches WHERE workshop = aps_current_workshop()));
CREATE POLICY p_admin ON app_layout FOR ALL USING (aps_current_role() = 'admin');

-- ============================================================================
-- 2. 认证与会话域（2 张表：仅本人读取、管理员管理）
-- ============================================================================
ALTER TABLE auth_users     ENABLE ROW LEVEL SECURITY;
ALTER TABLE auth_sessions  ENABLE ROW LEVEL SECURITY;

CREATE POLICY p_self_read  ON auth_users    FOR SELECT USING (email = current_setting('aps.user_id', true) OR aps_current_role() = 'admin');
CREATE POLICY p_admin_all  ON auth_users    FOR ALL    USING (aps_current_role() = 'admin');
CREATE POLICY p_self_sess  ON auth_sessions FOR ALL    USING (email = current_setting('aps.user_id', true) OR aps_current_role() = 'admin');

-- ============================================================================
-- 3. 异常管理域（4 张表）
-- ============================================================================
ALTER TABLE exceptions     ENABLE ROW LEVEL SECURITY;
ALTER TABLE exc_rules      ENABLE ROW LEVEL SECURITY;
ALTER TABLE project_rules  ENABLE ROW LEVEL SECURITY;
ALTER TABLE exc_changes    ENABLE ROW LEVEL SECURITY;

CREATE POLICY p_read  ON exceptions    FOR SELECT USING (aps_current_role() IN ('viewer','editor','admin'));
CREATE POLICY p_write ON exceptions    FOR ALL    USING (aps_current_role() IN ('editor','admin'));
CREATE POLICY p_read  ON exc_rules     FOR SELECT USING (aps_current_role() IN ('viewer','editor','admin'));
CREATE POLICY p_admin ON exc_rules     FOR ALL    USING (aps_current_role() = 'admin');
CREATE POLICY p_read  ON project_rules FOR SELECT USING (aps_current_role() IN ('viewer','editor','admin'));
CREATE POLICY p_admin ON project_rules FOR ALL    USING (aps_current_role() = 'admin');
CREATE POLICY p_read  ON exc_changes   FOR SELECT USING (aps_current_role() IN ('viewer','editor','admin'));
CREATE POLICY p_write ON exc_changes   FOR INSERT WITH CHECK (aps_current_role() IN ('editor','admin'));

-- ============================================================================
-- 4. 计划管理域（3 张表）
-- ============================================================================
ALTER TABLE plan_items        ENABLE ROW LEVEL SECURITY;
ALTER TABLE weekly_plan_items ENABLE ROW LEVEL SECURITY;
ALTER TABLE weekly_audit_logs ENABLE ROW LEVEL SECURITY;

CREATE POLICY p_read  ON plan_items        FOR SELECT USING (aps_current_role() IN ('viewer','editor','admin'));
CREATE POLICY p_write ON plan_items        FOR ALL    USING (aps_current_role() IN ('editor','admin'));
CREATE POLICY p_read  ON weekly_plan_items FOR SELECT USING (aps_current_role() IN ('viewer','editor','admin'));
CREATE POLICY p_write ON weekly_plan_items FOR ALL    USING (aps_current_role() IN ('editor','admin'));
CREATE POLICY p_read  ON weekly_audit_logs FOR SELECT USING (aps_current_role() IN ('viewer','editor','admin'));
CREATE POLICY p_write ON weekly_audit_logs FOR INSERT WITH CHECK (aps_current_role() IN ('editor','admin'));

-- ============================================================================
-- 5. 能源管理域（1 张表）
-- ============================================================================
ALTER TABLE energy_records ENABLE ROW LEVEL SECURITY;

CREATE POLICY p_read  ON energy_records FOR SELECT USING (aps_current_role() IN ('viewer','editor','admin'));
CREATE POLICY p_write ON energy_records FOR ALL    USING (aps_current_role() IN ('editor','admin'));

-- ============================================================================
-- 6. 项目看板与需求计划域（9 张表）
-- ============================================================================
ALTER TABLE project_configs            ENABLE ROW LEVEL SECURITY;
ALTER TABLE project_import_batches     ENABLE ROW LEVEL SECURITY;
ALTER TABLE project_spools             ENABLE ROW LEVEL SECURITY;
ALTER TABLE project_spool_changes      ENABLE ROW LEVEL SECURITY;
ALTER TABLE project_import_snapshots   ENABLE ROW LEVEL SECURITY;
ALTER TABLE project_anomalies          ENABLE ROW LEVEL SECURITY;
ALTER TABLE project_anomaly_snapshots  ENABLE ROW LEVEL SECURITY;
ALTER TABLE project_demand_plans       ENABLE ROW LEVEL SECURITY;
ALTER TABLE project_demand_batches     ENABLE ROW LEVEL SECURITY;

CREATE POLICY p_read  ON project_configs           FOR SELECT USING (aps_current_role() IN ('viewer','editor','admin'));
CREATE POLICY p_admin ON project_configs           FOR ALL    USING (aps_current_role() = 'admin');
CREATE POLICY p_read  ON project_import_batches    FOR SELECT USING (aps_current_role() IN ('viewer','editor','admin'));
CREATE POLICY p_write ON project_import_batches    FOR ALL    USING (aps_current_role() IN ('editor','admin'));
CREATE POLICY p_read  ON project_spools            FOR SELECT USING (aps_current_role() IN ('viewer','editor','admin'));
CREATE POLICY p_write ON project_spools            FOR ALL    USING (aps_current_role() IN ('editor','admin'));
CREATE POLICY p_read  ON project_spool_changes     FOR SELECT USING (aps_current_role() IN ('viewer','editor','admin'));
CREATE POLICY p_write ON project_spool_changes     FOR INSERT WITH CHECK (aps_current_role() IN ('editor','admin'));
CREATE POLICY p_read  ON project_import_snapshots  FOR SELECT USING (aps_current_role() IN ('viewer','editor','admin'));
CREATE POLICY p_write ON project_import_snapshots  FOR ALL    USING (aps_current_role() IN ('editor','admin'));
CREATE POLICY p_read  ON project_anomalies         FOR SELECT USING (aps_current_role() IN ('viewer','editor','admin'));
CREATE POLICY p_write ON project_anomalies         FOR ALL    USING (aps_current_role() IN ('editor','admin'));
CREATE POLICY p_read  ON project_anomaly_snapshots FOR SELECT USING (aps_current_role() IN ('viewer','editor','admin'));
CREATE POLICY p_write ON project_anomaly_snapshots FOR ALL    USING (aps_current_role() IN ('editor','admin'));
CREATE POLICY p_read  ON project_demand_plans      FOR SELECT USING (aps_current_role() IN ('viewer','editor','admin'));
CREATE POLICY p_write ON project_demand_plans      FOR ALL    USING (aps_current_role() IN ('editor','admin'));
CREATE POLICY p_read  ON project_demand_batches    FOR SELECT USING (aps_current_role() IN ('viewer','editor','admin'));
CREATE POLICY p_write ON project_demand_batches    FOR ALL    USING (aps_current_role() IN ('editor','admin'));

-- ============================================================================
-- 7. 计划排程输入设置域（4 张表）
-- ============================================================================
ALTER TABLE aps_sched_policy       ENABLE ROW LEVEL SECURITY;
ALTER TABLE aps_sched_workcenters  ENABLE ROW LEVEL SECURITY;
ALTER TABLE aps_sched_calendars    ENABLE ROW LEVEL SECURITY;
ALTER TABLE aps_kitting_shortages  ENABLE ROW LEVEL SECURITY;

CREATE POLICY p_read  ON aps_sched_policy      FOR SELECT USING (aps_current_role() IN ('viewer','editor','admin'));
CREATE POLICY p_write ON aps_sched_policy      FOR ALL    USING (aps_current_role() IN ('editor','admin'));
CREATE POLICY p_read  ON aps_sched_workcenters FOR SELECT USING (aps_current_role() IN ('viewer','editor','admin'));
CREATE POLICY p_write ON aps_sched_workcenters FOR ALL    USING (aps_current_role() IN ('editor','admin'));
CREATE POLICY p_read  ON aps_sched_calendars   FOR SELECT USING (aps_current_role() IN ('viewer','editor','admin'));
CREATE POLICY p_write ON aps_sched_calendars   FOR ALL    USING (aps_current_role() IN ('editor','admin'));
CREATE POLICY p_read  ON aps_kitting_shortages FOR SELECT USING (aps_current_role() IN ('viewer','editor','admin'));
CREATE POLICY p_write ON aps_kitting_shortages FOR ALL    USING (aps_current_role() IN ('editor','admin'));

-- ============================================================================
-- 8. 下料段套料工作台域（4 张表）
-- ============================================================================
ALTER TABLE aps_cutting_device_profiles ENABLE ROW LEVEL SECURITY;
ALTER TABLE aps_nesting_jobs            ENABLE ROW LEVEL SECURITY;
ALTER TABLE aps_nesting_segments        ENABLE ROW LEVEL SECURITY;
ALTER TABLE aps_nesting_stock           ENABLE ROW LEVEL SECURITY;

CREATE POLICY p_read  ON aps_cutting_device_profiles FOR SELECT USING (aps_current_role() IN ('viewer','editor','admin'));
CREATE POLICY p_write ON aps_cutting_device_profiles FOR ALL    USING (aps_current_role() IN ('editor','admin'));
CREATE POLICY p_read  ON aps_nesting_jobs            FOR SELECT USING (aps_current_role() IN ('viewer','editor','admin'));
CREATE POLICY p_write ON aps_nesting_jobs            FOR ALL    USING (aps_current_role() IN ('editor','admin'));
CREATE POLICY p_read  ON aps_nesting_segments        FOR SELECT USING (aps_current_role() IN ('viewer','editor','admin'));
CREATE POLICY p_write ON aps_nesting_segments        FOR ALL    USING (aps_current_role() IN ('editor','admin'));
CREATE POLICY p_read  ON aps_nesting_stock           FOR SELECT USING (aps_current_role() IN ('viewer','editor','admin'));
CREATE POLICY p_write ON aps_nesting_stock           FOR ALL    USING (aps_current_role() IN ('editor','admin'));

-- ============================================================================
-- 9. 配料与组对阶段排程域（2 张表）
-- ============================================================================
ALTER TABLE aps_stage_plan_runs  ENABLE ROW LEVEL SECURITY;
ALTER TABLE aps_stage_plan_items ENABLE ROW LEVEL SECURITY;

CREATE POLICY p_read  ON aps_stage_plan_runs  FOR SELECT USING (aps_current_role() IN ('viewer','editor','admin'));
CREATE POLICY p_write ON aps_stage_plan_runs  FOR ALL    USING (aps_current_role() IN ('editor','admin'));
CREATE POLICY p_read  ON aps_stage_plan_items FOR SELECT USING (aps_current_role() IN ('viewer','editor','admin'));
CREATE POLICY p_write ON aps_stage_plan_items FOR ALL    USING (aps_current_role() IN ('editor','admin'));

-- 配料工序深度配置与实体载具台账（2 张表）
ALTER TABLE aps_kitting_config   ENABLE ROW LEVEL SECURITY;
ALTER TABLE aps_kitting_carriers ENABLE ROW LEVEL SECURITY;

CREATE POLICY p_read  ON aps_kitting_config   FOR SELECT USING (aps_current_role() IN ('viewer','editor','admin'));
CREATE POLICY p_write ON aps_kitting_config   FOR ALL    USING (aps_current_role() IN ('editor','admin'));
CREATE POLICY p_read  ON aps_kitting_carriers FOR SELECT USING (aps_current_role() IN ('viewer','editor','admin'));
CREATE POLICY p_write ON aps_kitting_carriers FOR ALL    USING (aps_current_role() IN ('editor','admin'));

-- 组对工序管工项目分配、加班计划与定额导入配置（3 张表）
ALTER TABLE aps_fitup_allocations  ENABLE ROW LEVEL SECURITY;
ALTER TABLE aps_fitup_overtime     ENABLE ROW LEVEL SECURITY;
ALTER TABLE aps_fitup_quota_config ENABLE ROW LEVEL SECURITY;

CREATE POLICY p_read  ON aps_fitup_allocations  FOR SELECT USING (aps_current_role() IN ('viewer','editor','admin'));
CREATE POLICY p_write ON aps_fitup_allocations  FOR ALL    USING (aps_current_role() IN ('editor','admin'));
CREATE POLICY p_read  ON aps_fitup_overtime     FOR SELECT USING (aps_current_role() IN ('viewer','editor','admin'));
CREATE POLICY p_write ON aps_fitup_overtime     FOR ALL    USING (aps_current_role() IN ('editor','admin'));
CREATE POLICY p_read  ON aps_fitup_quota_config FOR SELECT USING (aps_current_role() IN ('viewer','editor','admin'));
CREATE POLICY p_write ON aps_fitup_quota_config FOR ALL    USING (aps_current_role() IN ('editor','admin'));

-- 下料/套料内表面处理优先级规则（1 张表）
ALTER TABLE aps_cutting_surface_rules ENABLE ROW LEVEL SECURITY;

CREATE POLICY p_read  ON aps_cutting_surface_rules FOR SELECT USING (aps_current_role() IN ('viewer','editor','admin'));
CREATE POLICY p_write ON aps_cutting_surface_rules FOR ALL    USING (aps_current_role() IN ('editor','admin'));

-- 套料原材料库存预占台账（1 张表）
ALTER TABLE aps_nesting_stock_reservations ENABLE ROW LEVEL SECURITY;

CREATE POLICY p_read  ON aps_nesting_stock_reservations FOR SELECT USING (aps_current_role() IN ('viewer','editor','admin'));
CREATE POLICY p_write ON aps_nesting_stock_reservations FOR ALL    USING (aps_current_role() IN ('editor','admin'));
