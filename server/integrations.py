# -*- coding: utf-8 -*-
"""MES / ERP 开放集成、主动告警推送（企业微信 / 钉钉 / 飞书 / 通用 Webhook）与内置后台定时任务。

环境变量配置：
  APS_API_TOKEN           开放 API 的 Bearer Token（未设置时 /api/open/* 返回 503）
  APS_WEBHOOK_URL         告警推送目标 URL（自动识别企业微信/钉钉/飞书或通用 JSON）
  APS_WEBHOOK_TYPE        可选：auto / wecom / dingtalk / feishu / json（默认 auto）
  APS_ALERT_INTERVAL_MIN  后台告警巡检间隔（分钟，默认 0 不启用）
  APS_AUTO_BACKUP_HOURS   后台 SQLite 自动热备间隔（小时，默认 0 不启用；推荐 24）
  APS_BACKUP_KEEP         自动热备保留份数（默认 14）
"""
import hmac
import io
import json
import os
import threading
import time
import urllib.request


def verify_api_token(headers):
    """校验 Authorization: Bearer <token> 或 X-API-Token。返回 (ok, status_code, error_msg)。"""
    expected = (os.environ.get('APS_API_TOKEN') or '').strip()
    if not expected:
        return False, 503, '开放集成接口未启用：请在服务端配置 APS_API_TOKEN 环境变量'
    auth_hdr = (headers.get('Authorization') or '').strip()
    token = ''
    if auth_hdr.lower().startswith('bearer '):
        token = auth_hdr[7:].strip()
    elif headers.get('X-API-Token'):
        token = (headers.get('X-API-Token') or '').strip()
    if not token:
        return False, 401, '缺少开放接口凭证（请携带 Authorization: Bearer <token>）'
    if not hmac.compare_digest(token, expected):
        return False, 403, '开放接口凭证无效'
    return True, 200, ''


def detect_webhook_type(url, explicit='auto'):
    ex = (explicit or 'auto').strip().lower()
    if ex in ('wecom', 'dingtalk', 'feishu', 'json'):
        return ex
    u = (url or '').lower()
    if 'qyapi.weixin.qq.com' in u:
        return 'wecom'
    if 'oapi.dingtalk.com' in u:
        return 'dingtalk'
    if 'open.feishu.cn' in u or 'open.larksuite.com' in u:
        return 'feishu'
    return 'json'


def collect_alerts(c, storage, batch=None, today=None):
    """汇总当前批次排程逾期/齐套窗告警，以及全站超期未关闭异常与逾期未完工计划。"""
    today_str = (today or time.strftime('%Y-%m-%d'))[:10]
    late_trays = []
    kit_window_trays = []
    constraint_fails = []

    if batch:
        batches = [batch]
    else:
        rows = c.execute(
            "SELECT id FROM batches WHERE COALESCE(status,'active')!='archived' ORDER BY created_at DESC LIMIT 20"
        ).fetchall()
        batches = [r['id'] for r in rows]

    for bid in batches:
        rp = os.path.join(storage, 'work', bid, 'aps_result.json')
        if not os.path.isfile(rp):
            continue
        try:
            data = json.load(io.open(rp, encoding='utf-8'))
        except Exception:
            continue
        for td in (data.get('tray_details') or []):
            if float(td.get('late_min') or 0) > 0:
                late_trays.append({
                    'batch': bid,
                    'tray': td.get('tray', ''),
                    'due_date': td.get('due_date', '-'),
                    'kit_time': td.get('kit_time', '-'),
                    'late_hours': td.get('late_hours', 0),
                    'weight': td.get('weight', 1),
                })
            if td.get('over_kit_window'):
                kit_window_trays.append({
                    'batch': bid,
                    'tray': td.get('tray', ''),
                    'kit_time': td.get('kit_time', '-'),
                })
        if not data.get('constraints_pass', True):
            fails = data.get('constraint_fails') or {}
            codes = list(fails.keys()) if isinstance(fails, dict) else [str(x) for x in fails]
            if codes:
                constraint_fails.append({'batch': bid, 'codes': codes})

    overdue_exc = []
    try:
        erows = c.execute(
            "SELECT id, project, pipe_no, solver, cat1, cat2, due_date FROM exceptions "
            "WHERE COALESCE(status,'')!='已关闭' AND TRIM(COALESCE(due_date,''))!='' "
            "AND SUBSTR(TRIM(due_date),1,10) < ? ORDER BY due_date ASC LIMIT 50",
            (today_str,),
        ).fetchall()
        overdue_exc = [dict(r) for r in erows]
    except Exception:
        pass

    overdue_plan = []
    try:
        prows = c.execute(
            "SELECT id, project_no AS project, pipe_no, supervisor, plan_date FROM plan_items "
            "WHERE TRIM(COALESCE(actual_date,''))='' AND TRIM(COALESCE(plan_date,''))!='' "
            "AND SUBSTR(TRIM(plan_date),1,10) < ? ORDER BY plan_date ASC LIMIT 50",
            (today_str,),
        ).fetchall()
        overdue_plan = [dict(r) for r in prows]
    except Exception:
        pass

    total = len(late_trays) + len(kit_window_trays) + len(constraint_fails) + len(overdue_exc) + len(overdue_plan)
    lines = ['【管道预制 APS 每日预警】日期：%s' % today_str]
    if total == 0:
        lines.append('当前无逾期托盘、超齐套窗、硬约束冲突或超期异常/计划。')
    else:
        if late_trays:
            lines.append('• 逾期托盘：%d 个（示例：%s）' % (
                len(late_trays),
                '、'.join('%s/%s(+%sh)' % (x['batch'], x['tray'], x['late_hours']) for x in late_trays[:5]),
            ))
        if kit_window_trays:
            lines.append('• 超齐套窗托盘：%d 个（%s）' % (
                len(kit_window_trays),
                '、'.join('%s/%s' % (x['batch'], x['tray']) for x in kit_window_trays[:5]),
            ))
        if constraint_fails:
            lines.append('• 硬约束冲突批次：%d 个（%s）' % (
                len(constraint_fails),
                '、'.join('%s:%s' % (x['batch'], ','.join(x['codes'])) for x in constraint_fails[:5]),
            ))
        if overdue_exc:
            lines.append('• 超期未关闭异常：%d 条（示例：%s）' % (
                len(overdue_exc),
                '、'.join('%s(%s/%s)' % (x['pipe_no'], x['solver'] or '-', x['due_date']) for x in overdue_exc[:5]),
            ))
        if overdue_plan:
            lines.append('• 逾期未完工计划：%d 条（示例：%s）' % (
                len(overdue_plan),
                '、'.join('%s(%s/%s)' % (x['pipe_no'], x['supervisor'] or '-', x['plan_date']) for x in overdue_plan[:5]),
            ))

    return {
        'date': today_str,
        'total_alerts': total,
        'late_trays': late_trays,
        'kit_window_trays': kit_window_trays,
        'constraint_fails': constraint_fails,
        'overdue_exc': overdue_exc,
        'overdue_plan': overdue_plan,
        'summary_text': '\n'.join(lines),
    }


def build_webhook_payload(alerts, kind='json'):
    text = alerts.get('summary_text') or ''
    if kind == 'wecom':
        return {'msgtype': 'markdown', 'markdown': {'content': text}}
    if kind == 'dingtalk':
        return {'msgtype': 'markdown', 'markdown': {'title': '管道预制 APS 预警', 'text': text}}
    if kind == 'feishu':
        return {'msg_type': 'text', 'content': {'text': text}}
    return {'event': 'aps_alert', 'data': alerts}


def dispatch_webhook(url, alerts, kind='auto', timeout=10):
    if not url:
        raise ValueError('未配置 Webhook 地址（APS_WEBHOOK_URL）')
    resolved = detect_webhook_type(url, kind)
    payload = build_webhook_payload(alerts, resolved)
    body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    req = urllib.request.Request(
        url,
        data=body,
        headers={'Content-Type': 'application/json; charset=utf-8'},
        method='POST',
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        resp_body = resp.read().decode('utf-8', 'replace')[:500]
        return {'ok': 200 <= resp.status < 300, 'status': resp.status, 'kind': resolved, 'response': resp_body}


def start_background_scheduler(db_fn, storage_fn, db_path_fn, stop_event):
    """按环境变量启动内置后台定时任务（自动热备 + 定时告警巡检），优雅停机时自动退出。"""
    try:
        backup_hours = float(os.environ.get('APS_AUTO_BACKUP_HOURS') or '0')
    except ValueError:
        backup_hours = 0.0
    try:
        alert_min = float(os.environ.get('APS_ALERT_INTERVAL_MIN') or '0')
    except ValueError:
        alert_min = 0.0
    try:
        keep = max(1, int(os.environ.get('APS_BACKUP_KEEP') or '14'))
    except ValueError:
        keep = 14

    def _maybe_run_thursday_audit():
        from datetime import datetime as _dt
        from server import plan as _plan
        now_dt = _dt.now()
        # 每周四 07:00（及之后当日内补跑一次，防重启漏跑）校验「上周五 ~ 本周四」周计划分解遗漏
        if now_dt.weekday() != 3 or (now_dt.hour, now_dt.minute) < (7, 0):
            return
        cycle_start, cycle_end = _plan.fri_thu_cycle(now_dt.date())
        c = None
        try:
            c = db_fn()
            done = c.execute(
                "SELECT 1 FROM weekly_audit_logs WHERE cycle_start=? AND cycle_end=? AND trigger_type='scheduled' LIMIT 1",
                (cycle_start, cycle_end),
            ).fetchone()
            if done:
                return
            res = _plan.run_weekly_audit(c, ref_date=now_dt.date(), trigger_type='scheduled',
                                         who='系统定时(周四07:00)', save=True)
            print('[scheduler] 周四07:00周计划校验完成: %s~%s 应分解=%d 遗漏=%d' % (
                cycle_start, cycle_end, res['total_weekly'], res['total_missing']), flush=True)
            url = (os.environ.get('APS_WEBHOOK_URL') or '').strip()
            if url and res['total_missing'] > 0:
                lines = ['【周计划分解遗漏预警】周期 %s ~ %s（周四 07:00 自动校验）' % (cycle_start, cycle_end)]
                for s in res['supervisors']:
                    if s['missing_count'] > 0:
                        lines.append('- %s：漏分解 %d / %d（覆盖率 %.1f%%）' % (
                            s['supervisor'], s['missing_count'], s['weekly_count'], s['rate']))
                dispatch_webhook(url, {'summary_text': '\n'.join(lines), 'weekly_audit': res},
                                 os.environ.get('APS_WEBHOOK_TYPE') or 'auto')
        except Exception as e:
            print('[scheduler] 周四07:00周计划校验失败: %s' % e, flush=True)
        finally:
            if c is not None:
                c.close()

    def _loop():
        last_bak = time.monotonic()
        last_alt = time.monotonic()
        while not stop_event.wait(30.0):
            _maybe_run_thursday_audit()
            now_m = time.monotonic()
            if backup_hours > 0 and (now_m - last_bak) >= backup_hours * 3600.0:
                last_bak = now_m
                try:
                    from tools import db_backup
                    res = db_backup.backup_db(db_path_fn(), os.path.join(storage_fn(), 'backups'), keep=keep)
                    print('[scheduler] 自动热备完成: %s (%d bytes)' % (res['backup'], res['size']), flush=True)
                except Exception as e:
                    print('[scheduler] 自动热备失败: %s' % e, flush=True)
            if alert_min > 0 and (now_m - last_alt) >= alert_min * 60.0:
                last_alt = now_m
                url = (os.environ.get('APS_WEBHOOK_URL') or '').strip()
                if not url:
                    continue
                c = None
                try:
                    c = db_fn()
                    alerts = collect_alerts(c, storage_fn())
                    if alerts['total_alerts'] > 0:
                        r = dispatch_webhook(url, alerts, os.environ.get('APS_WEBHOOK_TYPE') or 'auto')
                        print('[scheduler] 告警推送完成: status=%s alerts=%d' % (r['status'], alerts['total_alerts']), flush=True)
                except Exception as e:
                    print('[scheduler] 告警推送失败: %s' % e, flush=True)
                finally:
                    if c is not None:
                        c.close()

    th = threading.Thread(target=_loop, name='aps-scheduler', daemon=True)
    th.start()
    return th
