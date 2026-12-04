#!/usr/bin/env python3
# =============================================================================
#  山东IPTV 手机版 · 节目单瘦身
#
#  把 sggc 那份 3.9 MB / 598 频道的 XMLTV，砍成只含「我们 257 个台里能匹配上的
#  151 个频道」的 ~270 KB 版本。下载量降到 1/14，客户端 0.2 秒下完。
#
#  两种跑法：
#    1) GitHub Actions 定时跑（推荐，见同目录 workflow）—— 每 3 小时自动刷新，
#       客户端拿到的永远是 ≤3 小时前的节目单，不用人管；
#    2) 本地手动跑：python3 trim_epg.py --playlist playlist.m3u --out epg/sdcmcc-epg.xml.gz
#
#  只依赖 Python 3 标准库。
# =============================================================================
import argparse
import gzip
import re
import sys
import urllib.request

DEFAULT_SOURCE = "https://gcore.jsdelivr.net/gh/sggc/SD-EPG@main/EPG/sggc-desc.xml.gz"
DEFAULT_PLAYLIST = "playlist-catchup.m3u"
DEFAULT_OUT = "epg/sdcmcc-epg.xml.gz"

CHANNEL_ID = re.compile(r'<channel\s+id="([^"]+)"')
DISPLAY_NAME = re.compile(r'<display-name[^>]*>([^<]+)</display-name>')
PROGRAMME_CHANNEL = re.compile(r'<programme\b[^>]*\bchannel="([^"]+)"')
EXTINF_ATTR_ID = re.compile(r'tvg-id="([^"]*)"')


def normalize(name: str) -> str:
    """频道名归一：去空格/横线/下划线/间隔号，转小写。与客户端匹配用的规则保持一致。"""
    return re.sub(r"[\s\-_·]+", "", name).lower()


def read_playlist(path: str):
    ids, names = set(), set()
    with open(path, "r", encoding="utf-8-sig") as f:
        for line in f:
            if not line.startswith("#EXTINF"):
                continue
            m = EXTINF_ATTR_ID.search(line)
            if m and m.group(1):
                ids.add(m.group(1))
            if "," in line:
                names.add(normalize(line.rsplit(",", 1)[1].strip()))
    return ids, names


def download(url: str, dst: str):
    print(f"下载 {url}", flush=True)
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Linux; Android 14)"})
    with urllib.request.urlopen(req, timeout=180) as r, open(dst, "wb") as f:
        while True:
            chunk = r.read(1 << 16)
            if not chunk:
                break
            f.write(chunk)
    print(f"  {dst}: {_size(dst):,} 字节", flush=True)


def _size(path: str) -> int:
    import os
    return os.path.getsize(path)


def decompress(gz_path: str, xml_path: str):
    with gzip.open(gz_path, "rb") as src, open(xml_path, "wb") as dst:
        while True:
            chunk = src.read(1 << 20)
            if not chunk:
                break
            dst.write(chunk)
    print(f"  解压后 {_size(xml_path):,} 字节", flush=True)


def trim(xml_path: str, out_path: str, want_ids, want_names) -> tuple[int, int]:
    # 第一遍：挑出要保留的 channel id（tvg-id 直接命中，或某个 display-name 命中）
    keep = set()
    cur = None
    with open(xml_path, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            m = CHANNEL_ID.search(line)
            if m:
                cur = m.group(1)
                if cur in want_ids:
                    keep.add(cur)
                continue
            if cur is not None:
                d = DISPLAY_NAME.search(line)
                if d and normalize(d.group(1)) in want_names:
                    keep.add(cur)
    print(f"  要保留的频道: {len(keep)} 个", flush=True)

    # 第二遍：原样搬 <channel> 块 + 匹配的 <programme> 行
    n_ch = n_pr = 0
    in_channel = False
    buf = []
    cur = None
    # gzip 头里的 mtime 固定为 0：同样的内容永远压出同样字节，定时任务才不会每 3 小时
    # 都产生一个「内容一样、sha 不同」的提交（否则 Pages 也会跟着天天重建）。
    import io
    raw_out = open(out_path, "wb")
    gz_out = gzip.GzipFile(filename="", mode="wb", fileobj=raw_out, mtime=0, compresslevel=9)
    dst = io.TextIOWrapper(gz_out, encoding="utf-8", newline="\n")
    with open(xml_path, "r", encoding="utf-8", errors="replace") as src, dst:
        keeping_prog = False
        for line in src:
            t = line.strip()
            if t.startswith("<tv"):
                dst.write('<?xml version="1.0" encoding="UTF-8"?>\n')
                dst.write(line)
                continue
            if t == "</tv>":
                continue
            if t.startswith("<channel"):
                m = CHANNEL_ID.search(line)
                cur = m.group(1) if m else None
                in_channel = True
                buf = [line]
                continue
            if in_channel:
                buf.append(line)
                if t == "</channel>":
                    in_channel = False
                    if cur in keep:
                        dst.write("".join(buf))
                        n_ch += 1
                    buf = []
                continue
            if t.startswith("<programme"):
                m = PROGRAMME_CHANNEL.search(line)
                keeping_prog = bool(m and m.group(1) in keep)
                if keeping_prog:
                    dst.write(line)
                continue
            if keeping_prog:
                dst.write(line)
                if t == "</programme>":
                    keeping_prog = False
                    n_pr += 1
                continue
        dst.write("</tv>\n")
    return n_ch, n_pr


def main() -> int:
    ap = argparse.ArgumentParser(description="把 XMLTV 节目单瘦身到只含清单里的频道")
    ap.add_argument("--source", default=DEFAULT_SOURCE, help="源 XMLTV（gzip）地址")
    ap.add_argument("--playlist", default=DEFAULT_PLAYLIST, help="播放清单（决定保留哪些频道）")
    ap.add_argument("--out", default=DEFAULT_OUT, help="输出文件（.xml.gz）")
    ap.add_argument("--work", default="/tmp/trim_epg", help="临时目录")
    args = ap.parse_args()

    import os
    os.makedirs(args.work, exist_ok=True)
    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)

    want_ids, want_names = read_playlist(args.playlist)
    print(f"清单: {len(want_ids)} 个 tvg-id", flush=True)

    gz = os.path.join(args.work, "source.xml.gz")
    xml = os.path.join(args.work, "source.xml")
    download(args.source, gz)
    decompress(gz, xml)

    # 就地替换输出：先写临时文件再改名，避免 Actions 提交到半个文件
    tmp_out = args.out + ".tmp"
    n_ch, n_pr = trim(xml, tmp_out, want_ids, want_names)
    os.replace(tmp_out, args.out)

    print(f"完成: {n_ch} 个频道 / {n_pr} 条节目 / {_size(args.out):,} 字节 "
          f"(源 {_size(gz):,}，压到 {_size(args.out) / _size(gz):.0%})", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
