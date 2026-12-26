#!/usr/bin/env python3
"""生成GPX文件清单（路径/sha256/大小/修改时间），TSV输出，可\\copy导入gpxfiles表。

用法：
    python3 gpx_inventory.py /mnt/6tsas_1/geodata/gpx > gpxfiles.tsv
    # psql 内（需 waypoint_gpxfiles_draft.sql 的 gpxfiles 表结构）：
    #   \\copy gpxfiles(path, sha256, size, mtime) FROM 'gpxfiles.tsv'

sha256 以 bytea 十六进制输入格式(\\x...)输出，与 photos.sha256 一致。
"""
import hashlib
import os
import sys
from datetime import datetime


def sha256_of(path, bufsize=1 << 20):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for block in iter(lambda: f.read(bufsize), b''):
            h.update(block)
    return h.hexdigest()


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)
    for root_dir in sys.argv[1:]:
        for root, _dirs, files in os.walk(root_dir):
            for f in sorted(files):
                if not f.lower().endswith('.gpx'):
                    continue
                p = os.path.join(root, f)
                try:
                    st = os.stat(p)
                    digest = sha256_of(p)
                except OSError as e:
                    print(f'# 跳过 {p}: {e}', file=sys.stderr)
                    continue
                mtime = datetime.fromtimestamp(st.st_mtime).strftime('%Y-%m-%d %H:%M:%S')
                print(f'{p}\t\\x{digest}\t{st.st_size}\t{mtime}')


if __name__ == '__main__':
    main()