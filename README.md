# GPX文件导入PostGIS数据库工具

## 背景
我为了绘制OpenStreetMap，记录了大量GPS轨迹，是用Android上的OpenTracks或OSMTracker APP记录的。（部分精选数据已上传OSM网站[我的GPS轨迹](https://www.openstreetmap.org/user/%E7%A7%91%E6%8A%80%E9%AA%8F%E9%A9%AC/traces))

我经常在QGIS中查看这些轨迹，如果在QGIS里打开全部轨迹文件，QGIS会卡死甚至崩溃，一个个文件手工打开很麻烦。
我觉得应该将数据储存到数据库中，选了PostgreSQL+PostGIS数据库。

## 使用方法
1. 安装依赖 PostgreSQL, PostGIS, GDAL
2. `createdb -E utf8 gps_routes`创建数据库
3. `psql -d gps_routes -f create_tables.sql`
4. `python import_gpx.py /path-to-gpx-dir`选择一些GPX文件或文件夹，文件夹则会递归导入GPX文件（OpenTracks、OSMTracker等常见GPX均可，无OpenTracks UUID的文件按轨迹几何去重）
5. QGIS浏览器面板中创建PostGIS连接，名称随便起一个，服务不用填，如果用本机的数据库不用填主机，数据库填`gps_routes`，点击确定
6. PostGIS下该连接的public里能看到各种数据，双击就能加载

该方法没有验证过，是按照自己操作的大致过程编写，可能有误
程序更新，数据库结构可能改变，在`psql -d gps_routes`环境下执行`db_updates.sql`中的相应代码片段

## 现有功能
- 导入OpenTracks、OSMTracker等记录的GPS轨迹；
  兼容无gpxtpx扩展列的GPX（OSMTracker/JOSM导出，speed/acc_horiz为空）
- 避免重复导入：有OpenTracks UUID的按UUID去重；没有的按轨迹几何(ST_Equals)去重
- 导入时写入汇总列：ts_start/ts_end/point_start/point_end/bbox/距离/移动时间/最大速度
- 每条轨迹独立事务，单个坏文件不再中断整个导入（旧版一个坏文件会让其后所有文件静默失败）
- 导入照片的GPS位置、拍摄角度、焦距、设备型号等信息

### import_gpx.py 选项
- `--dry-run`：只解析、查重并报告，不写库（可安全用于检查覆盖缺口）
- `--repair`：已存在的轨迹（uuid或几何匹配）改为补导点数据与汇总列而非跳过；
  点行已完整（点数≥轨迹几何顶点数）的轨迹整体跳过——重跑幂等且快，只补真正缺点的。
  无uuid文件（osmtracker/upload）在repair模式下也按几何匹配补点，不再直接跳过
- `--dbname 库名`（或环境变量`GPX_DB`）：指定目标库，默认`gps_routes`，便于在测试库验证
- `--exclude PATTERN`：跳过匹配的文件（fnmatch，`*`可跨`/`），可多次使用；
  如`--exclude "*/upload/*"`跳过上传到OSM网站前用gpsbabel/JOSM处理过的派生文件
- 结束时打印统计：新插入/修复/跳过数量与失败明细，有失败时退出码为1

### 版本历史
- v0.1.0 4fe04d7 使用AI编程前的长期使用版本（后期打tag）

#### 历史数据修复（2026-12）
旧版导入的`points_data.track_id`全为0（孤儿点，无法与轨迹关联）、`tracks_data`汇总列全NULL。
修复流程（已完成）：
1. 执行`db_updates.sql`（原`fix_data_2026-12.sql`）的阶段1、2（建索引、清空孤儿点）
2. `python3 import_gpx.py --repair /path-to-gpx-archive` 重建点关联与汇总列
3. 再执行该SQL的阶段3（补外键约束）

`--repair`现为增量语义：点已完整的轨迹跳过，只补缺点的，可安全重复运行。
无gpxtpx扩展列的文件（OSMTracker/JOSM）自动改用精简点查询。

## 待实现功能
- waypoint/route层导入（表结构草稿见`waypoint_gpxfiles_draft.sql`；
  档案中`<rte>`为0，`<wpt>`仅101个）；kmz文件83个经核验内容与gpx完全重复，暂不处理
- GPX文件清单入库（path+sha256，参照photos表）：`gpx_inventory.py`生成清单，
  表结构草稿见`waypoint_gpxfiles_draft.sql`的gpxfiles
- ~~用Python程序计算`tracks_data`表中空白字段~~（已实现：导入时写入，历史数据用--repair回填）
- ~~导入其他程序记录的GPX轨迹~~（已支持OSMTracker等无UUID的GPX；其他APP格式待验证）
- 记录一张照片（进行真实曝光的）的多个版本，同一版本多个路径
- 使用其他数据库如SQLite+SpatiaLite

## 一些技巧
```sh
ogrinfo -ro -al input.gpx #查看GDAL解析的GPX文件字段
```

## 版权和许可证
Copyright (C) 2025-2026  Xu Ruijun  
SPDX-License-Identifier: MIT  
