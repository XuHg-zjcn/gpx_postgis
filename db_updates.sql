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


-- ==============================================================
-- ==============================================================

/* v0.1.1 -> 0.2.0
 * 引入文件索引框架，photos 由直接存 path/sha256 改为引用
 * file_contents(content_id) + file_paths(path_id)。
 *
 * !! 本次升级与前几次不同——由 db_updates.py 全自动完成，请勿手工执行 !!
 * 原因：迁移需要 ① 自动探测磁盘分区及 UUID，② 逐个读取照片文件确认
 * size 并重算 SHA256 核对，这些纯 SQL 无法完成。不要从本文件挑片段执行。
 *
 * 以 xrj（photos 表属主）身份运行，幂等、失败可断点续跑、可先预览：
 *
 *     python3 db_updates.py --dry-run   # 仅预览：探测分区 + 检查文件可读性
 *     python3 db_updates.py             # 正式迁移
 *
 * db_updates.py 自动执行 8 个阶段：
 *   1. 建 volume / file_contents / file_paths 表；photos 加 content_id/path_id 列
 *   2. 注册分区（mount_point 不跨机同步；UUID 用于跨机识别同一文件系统）
 *   3. 填充 file_contents：读照片文件取 size、重算 SHA256 核对；
 *      读不到或 SHA256 不符的文件 size 置 NULL（sha256 身份保留）
 *   4. 填充 file_paths：按最长挂载点前缀拆出相对后缀
 *   5. 回填 photos.content_id / path_id
 *   6. 核对：所有照片都有 content_id/path_id 后才允许删列
 *   7. 重建 qgis_importphotos 视图；删除 photos.path / sha256 列
 *   8. schema_migrations 记录版本
 *
 * 新表结构速览（完整建表脚本见 create_tables.sql，迁移实现见 db_updates.py）：
 *   volume        分区注册表：uuid、mount_point(不带尾斜杠)、reg_time
 *   file_contents 文件内容注册表：sha256(UNIQUE，原始摘要)、size(未知为NULL)、reg_time
 *   file_paths    文件路径表：content_id(FK CASCADE)、volume_id(FK)、path(相对后缀)、
 *                 UNIQUE(volume_id, path)、check_count、last_check_time
 *   完整路径 = volume.mount_point || '/' || file_paths.path
 *
 * photos 新结构：path/sha256 两列被删除，改为
 *   content_id INTEGER REFERENCES file_contents(id) ON DELETE NO ACTION
 *   path_id    INTEGER REFERENCES file_paths(id)    ON DELETE SET NULL
 * 注意：迁移后 import_photo.py 依赖的 photos.path/sha256 已不存在，
 *       该脚本待后续适配文件索引框架后再修复。
 */