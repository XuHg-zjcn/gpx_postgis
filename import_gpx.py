#!/usr/bin/env python3
# Copyright (C) 2025-2026  Xu Ruijun
# SPDX-License-Identifier: MIT
"""GPX轨迹导入工具。

用法:
    python3 import_gpx.py [--dbname 库名] [--dry-run] [--repair] 路径1 [路径2 ...]

相对旧版的修复(2026-12):
1. points_data.track_id 旧版误写为文件内要素索引 i（单轨迹文件恒为0），
   导致全部点成为孤儿、无法与 tracks_data 关联；现改用 INSERT 返回的 id。
2. tracks_data 汇总列 ts_start/ts_end/point_start/point_end/bbox 旧版从未
   写入（全NULL）；现导入时一并回填。
3. 单条轨迹出错时回滚该轨迹的事务并继续——psycopg2 事务出错后若不 rollback
   会一直处于 aborted 状态，旧版会让一个坏文件毁掉其后所有文件的导入。
4. 无 opentracks_trackid 的文件（osmtracker/upload 等）按轨迹几何去重
   （ST_Equals），重复运行不再产生重复行。
5. --repair: uuid 已存在的轨迹改为刷新其点与汇总列而非跳过，配合
   TRUNCATE points_data 可修复历史孤儿点数据。
6. --dry-run: 只解析、查重并报告，不写库。
7. --dbname / 环境变量 GPX_DB: 指定目标库（默认 gps_routes），便于测试。
8. --exclude: 跳过匹配的文件（fnmatch，可多次使用），如派生文件目录 upload/。
"""
import sys
import os
import re
import fnmatch
import argparse
from collections import Counter

import psycopg2
from osgeo import ogr

# 轨迹点查询（GDAL SQLite dialect）。track_fid 对应 tracks 图层要素的 FID。
# time IS NOT NULL 先过滤掉会违反 points_data.time NOT NULL 约束的点。
# gpxtpx_TrackPointExtension 列只存在于带 Garmin/OpenTracks 扩展的文件；
# OSMTracker/JOSM 导出没有该列，直接引用会报 sqlite "no such column"，
# 故用 track_points_has_ext() 探测后二选一（无扩展时 speed/acc_horiz 为 NULL）。
POINTS_SQL_EXT = '''SELECT
    geometry AS point,
    time,
    ele,
    track_seg_id,
    track_seg_point_id,
    CAST(SUBSTR(gpxtpx_TrackPointExtension, INSTR(gpxtpx_TrackPointExtension, "<gpxtpx:speed>")+14) AS REAL) AS speed,
    CAST(SUBSTR(gpxtpx_TrackPointExtension, INSTR(gpxtpx_TrackPointExtension, "<opentracks:accuracy_horizontal>")+32) AS REAL) AS acc_horiz
    FROM track_points
    WHERE track_fid={fid} AND time IS NOT NULL;'''

POINTS_SQL_BARE = '''SELECT
    geometry AS point,
    time,
    ele,
    track_seg_id,
    track_seg_point_id
    FROM track_points
    WHERE track_fid={fid} AND time IS NOT NULL;'''


def track_points_has_ext(ds):
    """探测 track_points 虚拟表是否含 gpxtpx 扩展列（以实际虚拟表为准，
    而非图层定义——后者可能声明了源文件里并不存在的字段）。"""
    probe = ds.ExecuteSQL('SELECT * FROM track_points LIMIT 0;', dialect='SQLITE')
    if probe is None:
        return False
    defn = probe.GetLayerDefn()
    names = {defn.GetFieldDefn(i).name for i in range(defn.GetFieldCount())}
    ds.ReleaseResultSet(probe)
    return 'gpxtpx_TrackPointExtension' in names


class Stats:
    """计数并收集错误/警告，结束时打印汇总。"""

    def __init__(self):
        self.counts = Counter()
        self.failed = []    # (路径, 原因)
        self.warnings = []  # (路径, 信息)

    def report(self):
        print('\n===== 导入统计 =====')
        print(f'轨迹要素总数: {self.counts["tracks_total"]}')
        for label, key in (('新插入轨迹', 'inserted'),
                           ('修复轨迹', 'repaired'),
                           ('跳过(uuid已存在)', 'skip_uuid'),
                           ('跳过(几何已存在)', 'skip_geom'),
                           ('跳过(点已完整)', 'skip_complete'),
                           ('跳过(排除规则)', 'excluded')):
            if self.counts[key]:
                print(f'{label}: {self.counts[key]}')
        print(f'写入点行数: {self.counts["points"]}')
        if self.counts['points_notime']:
            print(f'因缺时间跳过的点行: {self.counts["points_notime"]}')
        if self.failed:
            print(f'\n失败 ({len(self.failed)}):')
            for path, err in self.failed:
                print(f'  {path}: {err}')
        if self.warnings:
            print(f'\n警告 ({len(self.warnings)}):')
            for path, msg in self.warnings:
                print(f'  {path}: {msg}')


def parse_track(feat):
    """把单个 tracks 要素解析成 dict；空几何返回 None。不做任何数据库操作。"""
    if feat.geometry().IsEmpty():
        return None  # 跳过空白数据
    d = {}
    if hasattr(feat, 'opentracks_trackid'):
        uuid = getattr(feat, 'opentracks_trackid')
        if uuid:  # 空串无法转 UUID 类型，视同无 uuid 走几何去重
            d['uuid'] = uuid
    if hasattr(feat, 'gpxtrkx_TrackStatsExtension'):
        ext = getattr(feat, 'gpxtrkx_TrackStatsExtension')
        m = re.match(r'<gpxtrkx:Distance>(\d+.?\d*)</gpxtrkx:Distance>', ext)
        if m:
            d['distance'] = float(m.group(1))
        m = re.match(r'<gpxtrkx:MovingTime>(\d+.?\d*)</gpxtrkx:MovingTime>', ext)
        if m:
            d['time_moving'] = float(m.group(1))
        m = re.match(r'<gpxtrkx:MaxSpeed>(\d+.?\d*)</gpxtrkx:MaxSpeed>', ext)
        if m:
            d['speed_max'] = float(m.group(1))
    d['track'] = feat.geometry().ExportToWkb()
    d['name'] = feat.name
    d['descript'] = feat.desc
    d['type'] = feat.type
    return d


def import_track(connection, ds, path, d, fid, stats, dry_run, repair):
    """导入单条轨迹，独立提交。出错时抛异常，由调用方回滚。"""
    cursor = connection.cursor()
    try:
        track_id = None
        is_repair = False

        if 'uuid' in d:
            cursor.execute('SELECT id FROM tracks_data WHERE uuid=%s LIMIT 1;', (d['uuid'],))
            row = cursor.fetchone()
            if row:
                track_id = row[0]
                if not repair:
                    stats.counts['skip_uuid'] += 1
                    print(f'  skip: uuid已存在 (id={track_id})')
                    return
                is_repair = True
        else:
            # 无uuid：按几何去重（osmtracker/upload 等无 OpenTracks id 的文件）。
            # 精确几何相等才跳过；同路线但坐标略有差异的两次记录仍会分别导入。
            cursor.execute(
                '''SELECT id FROM tracks_data
                   WHERE uuid IS NULL
                     AND track && ST_Envelope(ST_SetSRID(ST_GeomFromWKB(%s), 4326))
                     AND ST_Equals(track, ST_SetSRID(ST_GeomFromWKB(%s), 4326))
                   LIMIT 1;''',
                (d['track'], d['track']))
            row = cursor.fetchone()
            if row:
                if not repair:
                    stats.counts['skip_geom'] += 1
                    print(f'  skip: 相同几何已存在 (id={row[0]})')
                    return
                # repair模式：不能直接跳过——这类无uuid轨迹的点行往往缺失
                # （旧版bug把点全部孤儿化后TRUNCATE），继续走下面补点
                track_id = row[0]
                is_repair = True

        if dry_run:
            stats.counts['repaired' if is_repair else 'inserted'] += 1
            print(f'  [dry-run] 将{"修复" if is_repair else "插入"}: name={d.get("name")}')
            return

        if is_repair:
            # 完整性检查：点行已够就整体跳过——重跑幂等且快，
            # 只补真正缺点的轨迹（点行数 < 轨迹几何顶点数即视为不完整）
            cursor.execute(
                '''SELECT (SELECT count(*) FROM points_data WHERE track_id=%s)
                         >= ST_NPoints(ST_SetSRID(ST_GeomFromWKB(%s), 4326));''',
                (track_id, d['track']))
            if cursor.fetchone()[0]:
                stats.counts['skip_complete'] += 1
                print(f'  skip: 点已完整 (id={track_id})')
                return
            # 用文件内容刷新可变字段（uuid 不变）
            cols = [k for k in d if k != 'uuid']
            cursor.execute(
                f'UPDATE tracks_data SET {",".join(k + "=%s" for k in cols)} WHERE id=%s;',
                [d[k] for k in cols] + [track_id])
            stats.counts['repaired'] += 1
            print(f'  repair: 更新已有轨迹 id={track_id}')
        else:
            keys = list(d.keys())
            keys_str = ','.join(keys)
            placeholders = ','.join(['%s'] * len(keys))
            cursor.execute(
                f'INSERT INTO tracks_data({keys_str}) VALUES({placeholders}) RETURNING id;',
                [d[k] for k in keys])
            track_id = cursor.fetchone()[0]
            stats.counts['inserted'] += 1

        # 解析轨迹点，track_id 用上面真正的轨迹 id（旧版bug：误用要素索引）。
        # 无 gpxtpx 扩展列的文件（OSMTracker/JOSM）用精简查询。
        has_ext = track_points_has_ext(ds)
        sql = POINTS_SQL_EXT if has_ext else POINTS_SQL_BARE
        result = ds.ExecuteSQL(sql.format(fid=fid), dialect='SQLITE')
        rows = []
        if result is not None:
            f = result.GetNextFeature()
            while f is not None:
                t = f['time']
                if t is None:
                    stats.counts['points_notime'] += 1
                else:
                    rows.append((f.geometry().ExportToWkb(), track_id, t,
                                 f['ele'], f['track_seg_id'], f['track_seg_point_id'],
                                 f['speed'] if has_ext else None,
                                 f['acc_horiz'] if has_ext else None))
                f = result.GetNextFeature()
            ds.ReleaseResultSet(result)

        if is_repair:
            cursor.execute('DELETE FROM points_data WHERE track_id=%s;', (track_id,))

        if rows:
            cursor.executemany(
                'INSERT INTO points_data(point,track_id,time,ele,track_seg_id,'
                'track_seg_point_id,speed,acc_horiz) VALUES(%s,%s,%s,%s,%s,%s,%s,%s);',
                rows)
            stats.counts['points'] += len(rows)
        else:
            stats.warnings.append((path, f'轨迹"{d.get("name")}"无有效点'))

        # 回填汇总列：时间范围取自点数据，起终点/包围盒取自轨迹几何。
        # 注意：本机PostGIS 3.2.0的ST_EndPoint对MultiLineString返回NULL（bug），
        # 故取最后一个分量的端点；ST_StartPoint无此问题但为对称起见也显式取分量。
        cursor.execute(
            '''UPDATE tracks_data SET
                 ts_start    = (SELECT min(time) FROM points_data WHERE track_id=%s),
                 ts_end      = (SELECT max(time) FROM points_data WHERE track_id=%s),
                 point_start = ST_StartPoint(ST_GeometryN(track, 1)),
                 point_end   = ST_EndPoint(ST_GeometryN(track, ST_NumGeometries(track))),
                 bbox        = ST_Envelope(track)
               WHERE id=%s;''',
            (track_id, track_id, track_id))

        connection.commit()  # 每轨迹独立提交，单条失败不影响其他
    finally:
        cursor.close()


def geom_total_points(g):
    """几何总点数。注意：本机GDAL的 MultiLineString.GetPointCount() 恒返回0
    （该版本怪癖），多部分几何必须逐段累加；几何对象本身损坏时会抛异常，
    由调用方兜底。"""
    if g.GetGeometryType() == ogr.wkbMultiLineString:
        return sum(g.GetGeometryRef(i).GetPointCount()
                   for i in range(g.GetGeometryCount()))
    return g.GetPointCount()


def import_file(path, connection, stats, dry_run, repair):
    print(path)
    ds = ogr.Open(path)
    if ds is None:
        stats.failed.append((path, 'GDAL无法打开文件'))
        return
    tracks = ds.GetLayerByName('tracks')
    if tracks is None:
        stats.warnings.append((path, '无tracks图层'))
        return
    for i in range(tracks.GetFeatureCount()):
        feat = tracks.GetFeature(i)
        if feat is None:
            stats.warnings.append((path, f'要素{i}无法读取，跳过'))
            continue
        # 少于2个点的轨迹无法构成线（PostGIS会报"LineString must have
        # at least two points"），记警告跳过而不是失败。几何对象损坏到
        # 无法计数的，放行到库层校验（见下方错误分类）。
        g = feat.geometry()
        if g is not None and not g.IsEmpty():
            try:
                npoints = geom_total_points(g)
            except Exception:
                npoints = None
            if npoints is not None and npoints < 2:
                stats.warnings.append((path, f'要素{i}只有{npoints}个点，无法构成线，跳过'))
                continue
        d = parse_track(feat)
        if d is None:
            continue  # 空几何
        stats.counts['tracks_total'] += 1
        fid = feat.GetFID()
        if fid < 0:
            fid = i  # FID未定义时退回要素索引
        try:
            import_track(connection, ds, path, d, fid, stats, dry_run, repair)
        except Exception as e:
            # 关键修复：回滚 aborted 事务，否则本连接后续所有语句都会失败
            connection.rollback()
            if 'at least two points' in str(e):
                # 退化几何（如MultiLineString内含单点段）被PostGIS校验拒绝，
                # 属于源数据脏而非导入逻辑错误，记警告不计失败
                stats.warnings.append((path, f'要素{i}: 轨迹点不足(退化几何)，跳过: {e}'))
                print(f'  warning(已回滚): {e}')
            else:
                stats.failed.append((path, f'要素{i}: {e}'))
                print(f'  error(已回滚): {e}')


def is_excluded(path, excludes):
    """--exclude 的 fnmatch 模式匹配（* 可跨越 / ）。"""
    return any(fnmatch.fnmatch(path, pat) for pat in excludes)


def import_dir(path, connection, stats, dry_run, repair, excludes=()):
    for root, dirs, files in os.walk(path):
        for f in sorted(files):
            if f.lower().endswith('.gpx'):
                p = os.path.join(root, f)
                if is_excluded(p, excludes):
                    stats.counts['excluded'] += 1
                    continue
                try:
                    import_file(p, connection, stats, dry_run, repair)
                except Exception as e:
                    connection.rollback()
                    stats.failed.append((p, str(e)))
                    print(f'error: {e}')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='导入GPX轨迹到PostgreSQL/PostGIS')
    parser.add_argument('paths', nargs='+', help='GPX文件或目录（目录递归处理）')
    parser.add_argument('--dbname', default=os.environ.get('GPX_DB', 'gps_routes'),
                        help='目标数据库（默认 gps_routes，或环境变量 GPX_DB）')
    parser.add_argument('--dry-run', action='store_true',
                        help='只解析、查重并报告，不写库')
    parser.add_argument('--repair', action='store_true',
                        help='已存在的轨迹（uuid或几何匹配）补导缺失的点与汇总列；'
                             '点已完整的轨迹跳过，可安全重复运行')
    parser.add_argument('--exclude', action='append', default=[], metavar='PATTERN',
                        help='跳过匹配的文件（fnmatch，*可跨/），可多次使用；'
                             '如 --exclude "*/upload/*"')
    args = parser.parse_args()

    connection = psycopg2.connect(f'dbname={args.dbname}')
    stats = Stats()
    for p in args.paths:
        if os.path.isdir(p):
            import_dir(p, connection, stats, args.dry_run, args.repair, args.exclude)
        elif os.path.isfile(p):
            if is_excluded(p, args.exclude):
                continue
            try:
                import_file(p, connection, stats, args.dry_run, args.repair)
            except Exception as e:
                connection.rollback()
                stats.failed.append((p, str(e)))
                print(f'error: {e}')
        else:
            print(f'路径不存在: {p}')
    stats.report()
    connection.close()
    sys.exit(1 if stats.failed else 0)
