/*
 * Copyright (C) 2025-2026  Xu Ruijun
 * SPDX-License-Identifier: MIT
 *
 * 用于创建数据表，供新用户使用
 * 数据库结构变化需要在此处做修改
 * 版本v0.1.1
 */
CREATE EXTENSION IF NOT EXISTS postgis;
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
    path TEXT UNIQUE NOT NULL,     --- 图像文件的路径
    sha256 BYTEA UNIQUE NOT NULL   --- 图像文件的SHA256值
);

/* 用于QGIS中ImportPhotos插件的兼容格式 */
CREATE VIEW qgis_importphotos AS
SELECT id,
    name,
    posit,
    ST_Z(posit) AS altitude,
    ts AS timestamp,
    path,
    yaw AS azimuth,
    pitch,
    roll,
    efl35mm,
    TO_CHAR(ts, 'YYYY-MM-DD') AS date,
    TO_CHAR(ts, 'HH24:MI:SS') AS time
FROM photos;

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


/* 创建索引 */
CREATE INDEX points_data_track_id_idx ON points_data(track_id);
CREATE INDEX tracks_data_bbox_gist ON tracks_data USING gist (bbox);
CREATE INDEX tracks_data_track_gist ON tracks_data USING gist (track);
CREATE INDEX photos_posit_gist ON photos USING gist (posit);
