#!/usr/bin/env python3
# Copyright (C) 2025-2026  Xu Ruijun
# SPDX-License-Identifier: MIT
"""
db_updates.py — gps_routes 数据库全自动升级脚本。

用法:
    python3 db_updates.py [--dbname 库名] [--dry-run]

    --dbname   目标数据库（默认 gps_routes，或环境变量 GPX_DB）
    --dry-run  仅预览：探测分区、检查照片文件可读性，不修改数据库

设计:
    schema_migrations 表记录已应用的版本号，每次运行只执行尚未应用的迁移。
    各迁移幂等（IF NOT EXISTS / ON CONFLICT / 列存在性检查），失败后可安全重跑，
    已完成的阶段会自动跳过、从断点继续。

    v0.1.1 -> v0.2.0: 引入文件索引框架 volume / file_contents / file_paths；
    photos 由直接存 path/sha256 改为引用 file_contents(content_id) + file_paths(path_id)。
    迁移时逐个读取本地照片文件确认 size 并重算 SHA256 核对；
    读不到、或 SHA256 与库中记录不符的文件，size 置 NULL（照片行与 sha256 身份保留）。
    全部核对通过后才删除 photos.path / sha256 两列（数据已安全转入新表）。

注意:
    须以数据库属主 / photos 表属主（如 xrj）身份运行。
    agent 只读账号对 photos 无 ALTER/UPDATE 权限，无法完成本迁移；
    但 agent 可以运行 --dry-run 做只读预览。
"""
import argparse
import hashlib
import json
import os
import subprocess
import sys

import psycopg2

CHUNK = 65536


def get_size_mtime_sha256(path):
    """与 import_photo.py 保持一致：返回 32 字节原始摘要（bytea 存储格式）。"""
    h = hashlib.sha256()
    size = 0
    stat1 = os.stat(path)
    with open(path, 'rb') as f:
        while True:
            data = f.read(CHUNK)
            size += len(data)
            if not data:
                break
            h.update(data)
    stat2 = os.stat(path)
    if stat1.st_mtime != stat2.st_mtime or stat1.st_size != size or stat2.st_size != size:
        return None, None, None
    else:
        return size, stat1.st_mtime, h.digest()


def detect_mounts():
    """用 findmnt(JSON) 获取所有挂载点及文件系统 UUID。

    返回 [(mount_point, uuid|None)]，按挂载点长度降序排列（便于最长前缀匹配，
    避免 /mnt 与 /mnt/xxx 这类嵌套挂载点误匹配）。
    """
    try:
        out = subprocess.check_output(
            ['findmnt', '-ln', '-J', '-o', 'TARGET,UUID'], text=True)
        data = json.loads(out)
    except (OSError, subprocess.CalledProcessError, ValueError) as e:
        print(f"警告: findmnt 执行失败，分区 UUID 将留空: {e}")
        return []
    mounts = []
    for fs in data.get('filesystems', []):
        target = fs.get('target')
        if target:
            mounts.append((target, fs.get('uuid')))
    mounts.sort(key=lambda m: len(m[0]), reverse=True)
    return mounts


def photos_has_column(cur, col):
    cur.execute(
        "SELECT 1 FROM information_schema.columns "
        "WHERE table_schema='public' AND table_name='photos' AND column_name=%s",
        (col,))
    return cur.fetchone() is not None


def ensure_schema_migrations(cur):
    cur.execute("""CREATE TABLE IF NOT EXISTS schema_migrations (
        version     TEXT PRIMARY KEY,
        description TEXT,
        applied_at  TIMESTAMP DEFAULT now())""")


def migrate_v0_1_1_to_v0_2_0(conn, dry_run=False):
    cur = conn.cursor()

    # ---------- 阶段0：预检（只读，不修改任何数据） ----------
    mounts = detect_mounts()
    cur.execute("SELECT id, path, sha256 FROM photos ORDER BY id")
    photos = cur.fetchall()
    print(f"photos 共 {len(photos)} 行；探测到 {len(mounts)} 个挂载点")

    used_mounts = {}   # mount_point -> uuid
    unmatched = []     # [(id, path)] 不落在任何挂载点下的路径
    for _pid, path, _sha in photos:
        hit = None
        for mp, uuid in mounts:          # mounts 已按长度降序，首个命中即最长匹配
            if path == mp or path.startswith(mp + '/'):
                hit = mp
                used_mounts.setdefault(mp, uuid)
                break
        if hit is None:
            unmatched.append((_pid, path))

    if unmatched:
        print(f"\n错误: 有 {len(unmatched)} 条照片路径不落在任何已探测挂载点下，"
              f"无法安全迁移，已中止（未做任何修改）。")
        print("请确认相关磁盘均已挂载后重跑。未匹配路径示例:")
        for pid, path in unmatched[:10]:
            print(f"  photos.id={pid}: {path}")
        sys.exit(1)

    if dry_run:
        print("\n===== dry-run 预览（未修改数据库） =====")
        print(f"将注册分区 {len(used_mounts)} 个:")
        for mp, uuid in sorted(used_mounts.items()):
            print(f"  {mp}   uuid={uuid or 'NULL'}")
        readable = unreadable = 0
        total = 0
        for _pid, path, _sha in photos:
            try:
                total += os.path.getsize(path)
                readable += 1
            except OSError:
                unreadable += 1
        print(f"照片文件: 可读 {readable}，读不到 {unreadable}（读不到的 size 将置 NULL）")
        print(f"可读文件总大小: {total / 1e9:.2f} GB")
        print("正式迁移还会逐个重算 SHA256 核对（耗时视磁盘速度，可能数十分钟）。")
        return

    # ---------- 阶段1：建新表 + photos 加引用列 ----------
    cur.execute("""CREATE TABLE IF NOT EXISTS volume (
        id          SERIAL PRIMARY KEY,
        uuid        UUID UNIQUE,
        mount_point VARCHAR(256) UNIQUE,
        reg_time    TIMESTAMP DEFAULT now())""")
    # file_contents.mtime 为临时列
    cur.execute("""CREATE TABLE IF NOT EXISTS file_contents (
        id       SERIAL PRIMARY KEY,
        sha256   BYTEA UNIQUE NOT NULL,
        size     BIGINT,
        mtime    TIMESTAMP,
        reg_time TIMESTAMP DEFAULT now())""")
    cur.execute("""CREATE TABLE IF NOT EXISTS file_paths (
        id              SERIAL PRIMARY KEY,
        content_id      INT NOT NULL REFERENCES file_contents(id) ON DELETE CASCADE,
        volume_id       INT REFERENCES volume(id),
        path            TEXT NOT NULL,
        reg_time        TIMESTAMP DEFAULT now(),
        mtime           TIMESTAMP,
        check_count     INTEGER,
        last_check_time TIMESTAMP DEFAULT now(),
        UNIQUE (volume_id, path))""")
    if not photos_has_column(cur, 'content_id'):
        cur.execute("ALTER TABLE photos ADD COLUMN content_id INTEGER "
                    "REFERENCES file_contents(id) ON DELETE NO ACTION")
    if not photos_has_column(cur, 'path_id'):
        cur.execute("ALTER TABLE photos ADD COLUMN path_id INTEGER "
                    "REFERENCES file_paths(id) ON DELETE SET NULL")
    conn.commit()
    print("阶段1/8 完成: 已建 volume/file_contents/file_paths，photos 加 content_id/path_id")

    # ---------- 阶段2：注册分区 ----------
    for mp, uuid in used_mounts.items():
        cur.execute("INSERT INTO volume (mount_point, uuid) VALUES (%s, %s) "
                    "ON CONFLICT (mount_point) DO NOTHING", (mp, uuid))
    conn.commit()
    print(f"阶段2/8 完成: 注册分区 {len(used_mounts)} 个")

    # ---------- 阶段3：file_contents（读文件取 size + 重算 SHA256 核对） ----------
    # 先脱离事务把文件读完（避免长事务），再批量入库；已存在的 sha256 跳过（可断点续跑）
    cur.execute("SELECT sha256 FROM file_contents")
    existing = {bytes(r[0]) for r in cur.fetchall()}
    todo = [(pid, path, bytes(sha)) for (pid, path, sha) in photos
            if bytes(sha) not in existing]
    print(f"阶段3/8: file_contents — 待处理 {len(todo)} 个文件"
          f"（{len(photos) - len(todo)} 个已存在，跳过）")
    rows = []                       # [(sha256_bytes, size|None, mtime)]
    sized = mismatch = unreadable = 0
    mismatch_sample, unreadable_sample = [], []
    n = len(todo)
    for i, (pid, path, sha_b) in enumerate(todo, 1):
        size = None
        mtime = None
        try:
            actual, mtime_r, digest = get_size_mtime_sha256(path)
            if digest == sha_b:
                size = actual
                mtime = mtime_r
                sized += 1
            else:
                mismatch += 1
                if len(mismatch_sample) < 5:
                    mismatch_sample.append((pid, path))
        except OSError:
            unreadable += 1
            if len(unreadable_sample) < 5:
                unreadable_sample.append((pid, path))
        rows.append((sha_b, size, mtime))
        if i % 2000 == 0:
            print(f"  读取进度 {i}/{n}")
    cur.executemany(
        "INSERT INTO file_contents (sha256, size, mtime) VALUES (%s, %s, to_timestamp(%s)) "
        "ON CONFLICT (sha256) DO UPDATE SET size = EXCLUDED.size, mtime = EXCLUDED.mtime", rows)
    conn.commit()
    print(f"阶段3/8 完成: file_contents 新增 {len(rows)}"
          f"（size 确认 {sized}，SHA256 不符 {mismatch}，读不到 {unreadable}）")
    for pid, path in mismatch_sample:
        print(f"  [SHA256不符] photos.id={pid}: {path}")
    for pid, path in unreadable_sample:
        print(f"  [读不到]   photos.id={pid}: {path}")

    # ---------- 阶段4：file_paths（按最长挂载点前缀拆出相对后缀） ----------
    # left()/char_length() 按字符匹配，避免 LIKE 中 _ % 通配符误配，且兼容多字节路径
    cur.execute("""
        INSERT INTO file_paths (content_id, volume_id, mtime, path)
        SELECT DISTINCT ON (p.id) fc.id, v.id, fc.mtime,
               substring(p.path from char_length(v.mount_point) + 2)
        FROM photos p
        JOIN file_contents fc ON fc.sha256 = p.sha256
        JOIN volume v ON (p.path = v.mount_point
                          OR left(p.path, char_length(v.mount_point) + 1)
                             = v.mount_point || '/')
        ORDER BY p.id, char_length(v.mount_point) DESC
        ON CONFLICT (volume_id, path) DO NOTHING""")
    conn.commit()
    cur.execute("SELECT count(*) FROM file_paths")
    print(f"阶段4/8 完成: file_paths 共 {cur.fetchone()[0]} 行")

    # ---------- 阶段5：回填 photos.content_id / path_id ----------
    cur.execute("UPDATE photos SET content_id = fc.id "
                "FROM file_contents fc WHERE fc.sha256 = photos.sha256")
    cur.execute("UPDATE photos SET path_id = fp.id "
                "FROM file_paths fp JOIN volume v ON fp.volume_id = v.id "
                "WHERE v.mount_point || '/' || fp.path = photos.path")
    conn.commit()
    print("阶段5/8 完成: 回填 photos.content_id / path_id")

    # ---------- 阶段6：核对（通过后才允许删列） ----------
    cur.execute("SELECT count(*) FROM photos WHERE content_id IS NULL")
    null_content = cur.fetchone()[0]
    cur.execute("SELECT count(*) FROM photos WHERE path_id IS NULL")
    null_path = cur.fetchone()[0]
    cur.execute("SELECT count(*) FROM photos")
    n_photos = cur.fetchone()[0]
    cur.execute("SELECT count(*) FROM file_contents")
    n_contents = cur.fetchone()[0]
    cur.execute("SELECT count(*) FROM file_paths")
    n_paths = cur.fetchone()[0]
    print(f"阶段6/8 核对: photos={n_photos} file_contents={n_contents} "
          f"file_paths={n_paths} 缺content_id={null_content} 缺path_id={null_path}")
    if null_content or null_path:
        sys.exit(f"核对未通过: 缺 content_id {null_content} 行、缺 path_id {null_path} 行；"
                 f"已中止，未删除 photos.path/sha256。请排查后重跑。")
    if n_contents != n_photos:
        print(f"警告: file_contents({n_contents}) 与 photos({n_photos}) 数量不一致，请人工核查")
    if n_paths != n_photos:
        print(f"警告: file_paths({n_paths}) 与 photos({n_photos}) 数量不一致，请人工核查")

    # ---------- 阶段7：重建视图 + 删除 photos.path/sha256 ----------
    # 先重建视图（新视图不再依赖 photos.path），再删列，避免出现视图失效窗口
    cur.execute("""CREATE OR REPLACE VIEW qgis_importphotos AS
SELECT p.id, p.name, p.posit, ST_Z(p.posit) AS altitude, p.ts AS "timestamp",
       v.mount_point || '/' || fp.path AS path,
       p.yaw AS azimuth, p.pitch, p.roll, p.efl35mm,
       TO_CHAR(p.ts, 'YYYY-MM-DD') AS date, TO_CHAR(p.ts, 'HH24:MI:SS') AS time
FROM photos p
LEFT JOIN file_paths fp ON p.path_id = fp.id
LEFT JOIN volume v ON fp.volume_id = v.id""")
    cur.execute("ALTER TABLE photos DROP COLUMN IF EXISTS path, "
                "DROP COLUMN IF EXISTS sha256")
    cur.execute("ALTER TABLE file_contents DROP COLUMN IF EXISTS mtime")  # 删除临时列
    conn.commit()
    print("阶段7/8 完成: 重建 qgis_importphotos 视图，删除 photos.path/sha256")

    # ---------- 阶段8：记录版本 ----------
    cur.execute("INSERT INTO schema_migrations (version, description) VALUES (%s, %s) "
                "ON CONFLICT (version) DO NOTHING",
                ('0.2.0', '文件索引框架 volume/file_contents/file_paths；'
                          'photos 改引用 content_id+path_id'))
    conn.commit()
    print("阶段8/8 完成: schema_migrations 记录 v0.2.0")
    print("\n迁移完成 ✓")


def main():
    parser = argparse.ArgumentParser(description='gps_routes 数据库全自动升级')
    parser.add_argument('--dbname', default=os.environ.get('GPX_DB', 'gps_routes'),
                        help='目标数据库（默认 gps_routes，或环境变量 GPX_DB）')
    parser.add_argument('--dry-run', action='store_true',
                        help='仅预览（探测分区 + 检查文件可读性），不修改数据库')
    args = parser.parse_args()

    conn = psycopg2.connect(f'dbname={args.dbname}')
    try:
        if args.dry_run:
            print("===== dry-run 模式：仅预览，不修改数据库 =====")
            migrate_v0_1_1_to_v0_2_0(conn, dry_run=True)
            return

        cur = conn.cursor()
        ensure_schema_migrations(cur)
        conn.commit()

        if photos_has_column(cur, 'path'):
            print("检测到 v0.1.1 结构（photos 仍有 path 列），开始迁移到 v0.2.0 ...\n")
            migrate_v0_1_1_to_v0_2_0(conn, dry_run=False)
        else:
            # photos 已无 path 列 → 已是 v0.2.0（全新安装或已迁移）
            cur.execute("SELECT 1 FROM schema_migrations WHERE version='0.2.0'")
            if cur.fetchone() is None:
                cur.execute("INSERT INTO schema_migrations (version, description) "
                            "VALUES (%s, %s) ON CONFLICT (version) DO NOTHING",
                            ('0.2.0', '全新安装即 v0.2.0 结构，登记'))
                conn.commit()
            print("数据库已是 v0.2.0 结构，无需数据迁移")
    finally:
        conn.close()


if __name__ == '__main__':
    main()
