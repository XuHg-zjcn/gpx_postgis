/*
 * Copyright (C) 2025-2026  Xu Ruijun
 * SPDX-License-Identifier: MIT
 *
 * 用于创建数据表，供新用户使用
 * 数据库结构变化需要在此处做修改
 * 版本v0.2.0
 *
 * v0.2.0：引入文件索引框架（volume / file_contents / file_paths），
 *         photos 不再直接存 path/sha256，改为引用 file_contents + file_paths。
 *         从 v0.1.1 升级请运行 db_updates.py（自动迁移）。
 */
CREATE EXTENSION IF NOT EXISTS postgis;

/* ========== 文件索引框架 ========== */

/* 分区注册表：登记各磁盘分区。
 * mount_point 是机器本地状态，不跨机同步；uuid 用于跨机识别同一文件系统。 */
CREATE TABLE volume (
    id SERIAL PRIMARY KEY,
    uuid UUID UNIQUE,                       -- 分区文件系统UUID（探测不到时为NULL；UNIQUE允许多个NULL）
    mount_point VARCHAR(256) UNIQUE,        -- 分区挂载点（不带尾斜杠；一个挂载点一行）
    reg_time TIMESTAMP DEFAULT now()        -- 分区注册时间
);

/* 文件内容注册表：以SHA256为身份，内容相同只存一份。
 * size 在迁移/导入时读取本地文件确认；读不到或SHA256校验不通过则为NULL。 */
CREATE TABLE file_contents (
    id SERIAL PRIMARY KEY,
    sha256 BYTEA UNIQUE NOT NULL,           -- 文件SHA256
    size BIGINT,                            -- 文件大小(byte)；未知时为NULL
    reg_time TIMESTAMP DEFAULT now()        -- 首次注册时间（保留：file_paths中可能删除首次导入记录）
);

/* 文件路径表：一份内容可对应多个路径（多盘副本）。
 * path 存"不含挂载点的相对后缀"（不带前导斜杠）；完整路径 = mount_point || '/' || path。
 * 唯一约束是 (volume_id, path)：同一分区内路径唯一，不同分区允许相同相对路径。 */
CREATE TABLE file_paths (
    id SERIAL PRIMARY KEY,
    content_id INT NOT NULL REFERENCES file_contents(id) ON DELETE CASCADE,  -- 文件内容ID（内容删则路径随之删）
    volume_id INT REFERENCES volume(id),    -- 磁盘分区ID
    path TEXT NOT NULL,                     -- 文件路径后缀（不含挂载点，不带前导斜杠）
    reg_time TIMESTAMP DEFAULT now(),       -- 注册时间
    mtime    TIMESTAMP,                     -- 文件系统修改时间
    check_count INTEGER,                    -- 检查次数计数
    last_check_time TIMESTAMP DEFAULT now(),-- 最后一次检查时间
    UNIQUE (volume_id, path)                -- 同一分区内路径唯一
);

/* ========== 轨迹 ========== */

/* 轨迹表，对应GPX中的 tracks 层（先于 points_data 建，供其外键引用）*/
CREATE TABLE tracks_data (
    id SERIAL PRIMARY KEY,
    uuid UUID UNIQUE,                      --- OpenTracks UUID
    name TEXT,                             --- 名称
    descript TEXT,                         --- 描述
    type TEXT,                             --- 活动类型
    track GEOMETRY(MULTILINESTRING, 4326), --- GEOMETRY对象 多段轨迹
    point_start GEOMETRY(Point, 4326),     --- 开始的点
    point_end GEOMETRY(Point, 4326),       --- 结束的点
    bbox GEOMETRY(Polygon, 4326),          --- 轨迹的bouding box
    ts_start TIMESTAMP WITH TIME ZONE,     --- 开始时间
    ts_end TIMESTAMP WITH TIME ZONE,       --- 结束时间
    time_moving FLOAT,                     --- 移动时间
    distance FLOAT,                        --- 距离
    speed_max FLOAT                        --- 最大速度
);

/* 轨迹点表，对应GPX中的 track_points 层 */
CREATE TABLE points_data (
    id SERIAL PRIMARY KEY,
    track_id INTEGER,                       --- 相关的轨迹id
    track_seg_id INTEGER,                   --- track的片段序号
    track_seg_point_id INTEGER,             --- track的片段中的节点序号
    point GEOMETRY(Point, 4326) NOT NULL,   --- GEOMETRY对象 点
    time TIMESTAMP WITH TIME ZONE NOT NULL, --- 时间
    ele FLOAT,                              --- 海拔(m)
    speed FLOAT,                            --- 速度(m/s)
    course FLOAT,                           --- 航向
    acc_horiz FLOAT,                        --- 水平精度(m)
    acc_vert FLOAT,                         --- 垂直精度(m)
    FOREIGN KEY (track_id) REFERENCES tracks_data(id)
);

/* ========== 照片 ========== */

/* 照片信息表，未来需要拆分改进。
 * 文件身份由 content_id 指向 file_contents，常用路径由 path_id 指向 file_paths。 */
CREATE TABLE photos (
    id SERIAL PRIMARY KEY,
    name TEXT,                     --- 文件名
    posit GEOMETRY(PointZ, 4326),  --- 拍摄位置(含海拔高度)
    ts TIMESTAMP,                  --- EXIF时间
    img_width INTEGER,             --- 图像宽度(pix)
    img_height INTEGER,            --- 图像高度(pix)
    exposure_time FLOAT,           --- 曝光时间(s)
    iso FLOAT,                     --- 感光度
    efl35mm FLOAT,                 --- 35mm等效焦距(mm)
    make TEXT,                     --- 设备制造商
    model TEXT,                    --- 设备型号
    yaw FLOAT,                     --- 航向角/方位角(正北=0)
    pitch FLOAT,                   --- 俯仰角(拍摄方向天空/地面)
    roll FLOAT,                    --- 翻滚角(视角旋转)
    content_id INTEGER REFERENCES file_contents(id) ON DELETE NO ACTION,        --- 文件内容ID（有照片引用则禁删）
    path_id INTEGER REFERENCES file_paths(id) ON DELETE SET NULL               --- 常用文件路径ID（路径删则置空，照片保留）
);

/* ========== 视图 ========== */

/* 用于QGIS中ImportPhotos插件的兼容格式。
 * 完整路径由 volume.mount_point || '/' || file_paths.path 拼出。 */
CREATE VIEW qgis_importphotos AS
SELECT p.id,
    p.name,
    p.posit,
    ST_Z(p.posit) AS altitude,
    p.ts AS timestamp,
    v.mount_point || '/' || fp.path AS path,
    p.yaw AS azimuth,
    p.pitch,
    p.roll,
    p.efl35mm,
    TO_CHAR(p.ts, 'YYYY-MM-DD') AS date,
    TO_CHAR(p.ts, 'HH24:MI:SS') AS time
FROM photos p
LEFT JOIN file_paths fp ON p.path_id = fp.id
LEFT JOIN volume v ON fp.volume_id = v.id;

/* 简化轨迹 用于QGIS显示 */
CREATE VIEW tracks_simplify_10m AS
SELECT
id,
uuid,
name,
descript,
type,
ST_Simplify(track, 1e-4)
FROM tracks_data;

/* ========== 索引 ========== */
CREATE INDEX points_data_track_id_idx ON points_data(track_id);
CREATE INDEX tracks_data_bbox_gist ON tracks_data USING gist (bbox);
CREATE INDEX tracks_data_track_gist ON tracks_data USING gist (track);
CREATE INDEX photos_posit_gist ON photos USING gist (posit);
