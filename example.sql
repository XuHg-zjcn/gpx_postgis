/*
 * Copyright (C) 2026  Xu Ruijun
 * SPDX-License-Identifier: MIT
 */
/*
 * example.sql — 查询模板集
 *
 * 注意各查询所属数据库（不能混在同一个 psql 会话里跑）：
 *   - 照片/OSM 相关（planet_osm_*、photo_busstop）→ gis 库
 *   - 轨迹相关（tracks_data）→ gps_routes 库
 * 用法：psql -d gis -f example.sql 或 psql -d gps_routes -f example.sql，
 * 报错"不存在"的段落即属于另一个库，分开跑即可。
 */

/* ===== gis库：公交站附近的照片 ===== */
SELECT
name,
path,
posit,
(SELECT osm_id FROM planet_osm_point WHERE highway='bus_stop' AND ST_Distance(way, ST_Transform(posit, 3857)) < 20 LIMIT 1)
FROM photos
WHERE EXISTS
(SELECT 1 FROM planet_osm_point WHERE highway='bus_stop' AND ST_Distance(way, ST_Transform(posit, 3857)) < 20)
LIMIT 100;

/* ===== gis库：把上面做成视图（库里已存在 photo_busstop，重建时先 DROP 或跳过） ===== */
CREATE VIEW photo_busstop AS
SELECT name,path,posit
FROM photos
WHERE EXISTS
(SELECT 1 FROM planet_osm_point WHERE ST_DWithin(way, ST_Transform(posit,3857), 10) AND highway='bus_stop');

/* start_dates 视图的完整定义在 start_dates.sql，此处不收录 */

/* ===== gps_routes库：查找附近的照片 =====
 * 4参数 ST_DWithin(posit, 点, 距离, true) 匹配的是 geography 重载：
 * 距离单位是米（球面计算），geometry 参数隐式转换；不走 GiST 索引，
 * 2.8万张照片顺序扫描约40ms，可以接受。 */
SELECT id, name
FROM photos
WHERE ST_DWithin(posit, 
		ST_SetSRID(ST_MakePoint(120.4874806,30.0808989),4326), --- 指定点
		100, --- 距离(米)
		true); --- use_spheroid = true

/* ===== gps_routes库：查找附近的轨迹 =====
 * 注意：旧版写法 FROM (tracks_data, ST_SetSRID(...) AS ref) 是语法错误——
 * FROM 列表里不能直接放标量函数，点要放进子查询/CTE 或直接内联。
 *
 * 版本A（推荐，约125ms）：3参数 geometry 重载，距离单位是"度"，
 * 走 tracks_data_track_gist 索引。绍兴纬度下 0.001° ≈ 96m(东西向)/111m(南北向)，
 * 半径按需调整；显示的距离是平面度×111320 的近似值。 */
WITH ref AS (SELECT ST_SetSRID(ST_MakePoint(120.4775494,30.0591324),4326) AS geom)
SELECT t.id, t.name, round((ST_Distance(t.track, ref.geom)*111320)::numeric,1) AS dist_m_approx
FROM tracks_data t, ref
WHERE ST_DWithin(t.track, ref.geom, 0.001) --- 半径(度) ≈ 100米
ORDER BY dist_m_approx LIMIT 20;

/* 版本B（精确，约6.5秒@1400条）：4参数 geography 重载，精确米、球面；
 * 不走索引（每行都要把 MultiLineString 转 geography），适合偶尔使用。
 * 轨迹量增大后会更慢——那时可考虑给 (track::geography) 建表达式 GiST 索引。 */
WITH ref AS (SELECT ST_SetSRID(ST_MakePoint(120.4775494,30.0591324),4326) AS geom)
SELECT t.id, t.name, round(ST_Distance(t.track::geography, ref.geom::geography)::numeric,1) AS dist_m
FROM tracks_data t, ref
WHERE ST_DWithin(t.track, ref.geom, 100, true) --- 半径(米)
ORDER BY dist_m LIMIT 20;
