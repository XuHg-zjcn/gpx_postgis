/*
 * 草稿：waypoint + gpxfiles 表（基于 xrj 工作区未提交的 create_tables.sql 草稿修订）
 *
 * 相对原草稿的修改：
 *  1. waypoint.time：PostgreSQL 没有 DATETIME 类型（那是 MySQL/SQLite 的），
 *     改为 TIMESTAMPTZ，与 points_data.time 一致（GPX 时间都是 UTC）。
 *  2. waypoint 增加 source_file：GPX 的 <wpt> 没有 uuid，重复导入会产生重复行，
 *     需要源文件路径做去重与溯源；配唯一索引 (source_file, posit, name)。
 *  3. waypoint 增加 descript（沿用 tracks_data 的命名惯例，避开 DESC 关键字），
 *     GPX <wpt><desc> 常放个人笔记。
 *  4. waypoint 补索引：gist(posit) 空间查询、track_id 外键查询。
 *  5. gpxfiles.sha256 去掉 UNIQUE：同一文件可能存在于多块硬盘
 *     （如主档案与 /mnt/2thdd-btrfs/rs/gpx 内容相同、路径不同），
 *     UNIQUE 会挡住第二份录入；改为普通索引。path 保留 UNIQUE（每路径一行）。
 *  6. gpxfiles 增加 size/mtime：不重算哈希也能快速比对副本。
 *  7. track_ids 保留 TEXT 设计（清单/溯源用途够用），文末附规范化联接表备选。
 */

CREATE TABLE waypoint (
    id SERIAL PRIMARY KEY,
    track_id INTEGER,                      --- 相关的轨迹id（可空：waypoint可独立于轨迹存在）
    source_file TEXT,                      --- 来源GPX文件路径（去重与溯源）
    posit GEOMETRY(Point, 4326) NOT NULL,  --- 位置
    name TEXT,                             --- 名称
    descript TEXT,                         --- 描述（GPX <wpt><desc>，个人笔记常在此）
    time TIMESTAMPTZ,                      --- 时间（GPX时间为UTC）
    ele REAL,                              --- 海拔
    sat INTEGER,                           --- 卫星数（扩展字段，GPX标准里没有，可能为空）
    link1 TEXT,                            --- 链接（GPX <wpt><link><href>）
    FOREIGN KEY (track_id) REFERENCES tracks_data(id)
);
CREATE INDEX waypoint_posit_gist ON waypoint USING gist (posit);
CREATE INDEX waypoint_track_id_idx ON waypoint (track_id);
--- 去重：同文件+同位置+同名称视为同一waypoint
CREATE UNIQUE INDEX waypoint_dedup_uq ON waypoint (source_file, posit, name);

CREATE TABLE gpxfiles (
    id SERIAL PRIMARY KEY,
    path TEXT UNIQUE NOT NULL,             --- 文件的路径（每路径一行）
    sha256 BYTEA NOT NULL,                 --- 文件的SHA256（不UNIQUE：同一内容可在多路径）
    size BIGINT,                           --- 文件字节数（免算哈希的快速比对）
    mtime TIMESTAMP,                       --- 文件修改时间
    import_date TIMESTAMP DEFAULT now(),   --- 登记时间
    track_ids TEXT                         --- 含有的轨迹id列表（逗号分隔；
                                           --- 一个轨迹可能在多个文件，一个文件也可能多条轨迹）
);
CREATE INDEX gpxfiles_sha256_idx ON gpxfiles (sha256);

/*
 * 备选（更规范化）：用联接表替代 track_ids TEXT，
 * 便于"某轨迹来自哪些文件"的反查与级联清理：
 *
 * CREATE TABLE gpxfile_tracks (
 *     file_id INTEGER NOT NULL REFERENCES gpxfiles(id) ON DELETE CASCADE,
 *     track_id INTEGER NOT NULL REFERENCES tracks_data(id) ON DELETE CASCADE,
 *     PRIMARY KEY (file_id, track_id)
 * );
 */