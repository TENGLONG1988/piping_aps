# -*- coding: utf-8 -*-
"""SQLite 在线热备份与恢复工具（WAL 安全）。

用法：
  python3 tools/db_backup.py backup  [--db PATH] [--dir DIR] [--keep 14]
  python3 tools/db_backup.py restore --backup FILE [--db PATH]
  python3 tools/db_backup.py list    [--dir DIR]
"""
import argparse
import hashlib
import os
import shutil
import sqlite3
import sys
import time


def _default_data_dir():
    return os.environ.get('APS_DATA_DIR') or os.path.join(
        os.path.expanduser('~'), '.aps_workbench_data'
    )


def _sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(65536), b''):
            h.update(chunk)
    return h.hexdigest()


def _integrity_ok(db_path):
    conn = sqlite3.connect(db_path, timeout=30)
    try:
        res = conn.execute('PRAGMA integrity_check').fetchall()
        return len(res) == 1 and res[0][0] == 'ok'
    finally:
        conn.close()


def backup_db(db_path, backup_dir, keep=14):
    if not os.path.isfile(db_path):
        raise FileNotFoundError('数据库文件不存在: %s' % db_path)
    os.makedirs(backup_dir, exist_ok=True)
    ts = time.strftime('%Y%m%d_%H%M%S')
    dst = os.path.join(backup_dir, 'aps_%s.db' % ts)
    idx = 1
    while os.path.exists(dst):
        dst = os.path.join(backup_dir, 'aps_%s_%d.db' % (ts, idx))
        idx += 1

    src_conn = sqlite3.connect(db_path, timeout=30)
    dst_conn = sqlite3.connect(dst, timeout=30)
    try:
        src_conn.backup(dst_conn)
    finally:
        dst_conn.close()
        src_conn.close()

    if not _integrity_ok(dst):
        os.remove(dst)
        raise RuntimeError('备份文件完整性校验失败: %s' % dst)

    digest = _sha256(dst)
    with open(dst + '.sha256', 'w', encoding='utf-8') as f:
        f.write('%s  %s\n' % (digest, os.path.basename(dst)))

    pruned = []
    if keep and keep > 0:
        files = sorted(
            [fn for fn in os.listdir(backup_dir) if fn.startswith('aps_') and fn.endswith('.db')],
            reverse=True,
        )
        for old in files[keep:]:
            p = os.path.join(backup_dir, old)
            os.remove(p)
            if os.path.isfile(p + '.sha256'):
                os.remove(p + '.sha256')
            pruned.append(old)

    return {'backup': dst, 'size': os.path.getsize(dst), 'sha256': digest, 'pruned': pruned}


def restore_db(backup_file, db_path):
    if not os.path.isfile(backup_file):
        raise FileNotFoundError('备份文件不存在: %s' % backup_file)
    sha_file = backup_file + '.sha256'
    if os.path.isfile(sha_file):
        expected = open(sha_file, encoding='utf-8').read().strip().split()[0]
        actual = _sha256(backup_file)
        if actual != expected:
            raise ValueError('SHA-256 校验失败: 期望 %s 实际 %s' % (expected, actual))
    if not _integrity_ok(backup_file):
        raise ValueError('备份文件 PRAGMA integrity_check 未通过')

    os.makedirs(os.path.dirname(db_path) or '.', exist_ok=True)
    pre_backup = None
    if os.path.isfile(db_path):
        pre_backup = db_path + '.pre_restore_' + time.strftime('%Y%m%d_%H%M%S')
        shutil.copy2(db_path, pre_backup)

    # 清理旧 WAL/SHM 残余，防止恢复后重放旧日志
    for suf in ('-wal', '-shm'):
        if os.path.isfile(db_path + suf):
            os.remove(db_path + suf)

    tmp = db_path + '.restoring'
    shutil.copy2(backup_file, tmp)
    os.replace(tmp, db_path)
    return {'restored_to': db_path, 'from': backup_file, 'pre_restore_backup': pre_backup}


def list_backups(backup_dir):
    if not os.path.isdir(backup_dir):
        return []
    out = []
    for fn in sorted(os.listdir(backup_dir), reverse=True):
        if fn.startswith('aps_') and fn.endswith('.db'):
            fp = os.path.join(backup_dir, fn)
            out.append({
                'name': fn,
                'path': fp,
                'size': os.path.getsize(fp),
                'has_sha256': os.path.isfile(fp + '.sha256'),
                'mtime': time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(os.path.getmtime(fp))),
            })
    return out


def main(argv=None):
    data_dir = _default_data_dir()
    ap = argparse.ArgumentParser(description='APS SQLite 热备份与恢复')
    sub = ap.add_subparsers(dest='cmd', required=True)

    p_bak = sub.add_parser('backup', help='执行在线热备份')
    p_bak.add_argument('--db', default=os.path.join(data_dir, 'aps.db'))
    p_bak.add_argument('--dir', default=os.path.join(data_dir, 'backups'))
    p_bak.add_argument('--keep', type=int, default=14)

    p_res = sub.add_parser('restore', help='校验并恢复备份')
    p_res.add_argument('--backup', required=True)
    p_res.add_argument('--db', default=os.path.join(data_dir, 'aps.db'))

    p_ls = sub.add_parser('list', help='列出已有备份')
    p_ls.add_argument('--dir', default=os.path.join(data_dir, 'backups'))

    args = ap.parse_args(argv)
    if args.cmd == 'backup':
        r = backup_db(args.db, args.dir, args.keep)
        print('BACKUP_OK', r['backup'], 'SIZE', r['size'], 'SHA256', r['sha256'][:12], 'PRUNED', len(r['pruned']))
    elif args.cmd == 'restore':
        r = restore_db(args.backup, args.db)
        print('RESTORE_OK', r['restored_to'], 'PRE_BACKUP', r['pre_restore_backup'])
    else:
        for item in list_backups(args.dir):
            print(item['mtime'], item['size'], item['name'])


if __name__ == '__main__':
    main()
