/*
 * Copyright (C) 2026  Xu Ruijun
 * SPDX-License-Identifier: MIT
 *
 * db_updates.sql
 * 数据库版本升级脚本
 */

-- ==============================================================
-- ==============================================================

/* v0.1.0 -> 0.1.1
 * gps_routes 库历史数据修复脚本（2026-12）
 * 以 xrj 身份执行：psql -d gps_routes -f fix_data_2026-12.sql
 *
 * 背景：旧版 import_gpx.py 存在以下问题——
 *   1) points_data.track_id 全为 0（约312万行孤儿点，无法与 tracks_data 关联）
 *   2) tracks_data 汇总列 ts_start/ts_end/point_start/point_end/bbox 全为 NULL
 *   3) points_data 无 track_id 索引、无外键约束
 * 修复后的 import_gpx.py（--repair 模式）可重建点关联与汇总列，
 * 但运行前需先执行本脚本的阶段1、2。
 *
 * 完整修复流程：
 *   ① 执行本脚本阶段1、2（建索引、清空孤儿点）
 *   ② python3 import_gpx.py --repair /mnt/6tsas_1/geodata/gpx
 *   ③ 执行本脚本阶段3（加外键，防止再犯）
 */

-- ========== 阶段1：索引 ==========
-- track_id 索引是 --repair 模式逐轨迹回填 ts_start/ts_end 的前置条件，
-- 没有它每条轨迹的回填都要全表扫描 points_data（312万行级），慢几个数量级。
-- bbox/track 的 GiST 索引加速空间查询与无uuid文件的几何去重。
CREATE INDEX IF NOT EXISTS points_data_track_id_idx ON points_data(track_id);
CREATE INDEX IF NOT EXISTS tracks_data_bbox_gist ON tracks_data USING gist (bbox);
CREATE INDEX IF NOT EXISTS tracks_data_track_gist ON tracks_data USING gist (track);
CREATE INDEX IF NOT EXISTS photos_posit_gist ON photos USING gist (posit);

-- ========== 阶段2：清空孤儿点 ==========
-- 现存 points_data 全部行 track_id=0，不属于任何轨迹（旧版bug产物），
-- 无法修复归属，只能清空后由 --repair 重建。
-- !! 不可逆操作，确认后再执行 !!
TRUNCATE points_data;

-- ========== 阶段3：外键（在阶段②重建完成后再执行） ==========
-- 旧表无外键，track_id=0 才能插入成功。重建后补上约束杜绝后患。
-- 注意：若在重建前执行，会因现存孤儿点违反外键而报错（无害，重建后重跑即可）。
ALTER TABLE points_data
    ADD CONSTRAINT points_data_track_id_fkey
    FOREIGN KEY (track_id) REFERENCES tracks_data(id);