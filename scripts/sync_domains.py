#!/usr/bin/env python3
"""跟随网盘分享站的域名变化, 更新 sources/ 里对应数据源 searchUrl 的域名.

    python3 scripts/sync_domains.py            改写需要换域名的文件; 设了环境变量 SYNC_REPORT 时把改了什么写进这个文件 (提交说明用)
    python3 scripts/sync_domains.py --dry-run  只打印, 不写文件

域名从哪来:
- 站点表: power721/alist-tvbox 的 WanouSearchService.java (SITES, 每站的候选域名与它在监控里的名字);
- 监控: pan-site-monitor (https://pan-site-monitor.douer.me/api/data), 每小时搜一次各站各域名, has_keyword = 搜得到.

每个站这样定:
1. 监控里有这个站、且有搜得到的域名: 现在的域名在其中就不动, 否则换成监控排第一的 (best);
2. 监控里没有这个站, 或者全都搜不到: 在这里请求一次现在的域名, 能用就不动; 不能用再按站点表的顺序试候选域名, 第一个能用的换上;
3. 都不能用: 不动, 等下一轮.
只换 searchUrl 的「协议 + 域名 + 端口」部分, 路径与其他字段不动; 不加站也不删站.
"""
import json
import os
import re
import ssl
import sys
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SOURCES_DIR = os.path.join(ROOT, 'sources')

SITES_URL = ('https://raw.githubusercontent.com/power721/alist-tvbox/master/'
             'src/main/java/cn/har01d/alist_tvbox/service/sitesearch/WanouSearchService.java')
MONITOR_URL = 'https://pan-site-monitor.douer.me/api/data'
UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36'

# sources/ 下的文件 -> 站点表里的站点 id
FILES = {
    'wanou.json': 'ouge',
    'shandian.json': 'shandian',
    'erxiao.json': 'erxiao',
    'labi.json': 'labi',
}

ORIGIN = re.compile(r'^(https?://[^/]+)')
SEARCH_URL_LINE = re.compile(r'("searchUrl"\s*:\s*")(https?://[^/"]+)')
SITE = re.compile(r'new Site\(\s*"([^"]+)"\s*,\s*"([^"]+)"\s*,\s*(?:"([^"]*)"|null)\s*,\s*List\.of\(([^)]*)\)')
# 能用的搜索结果页: 苹果 CMS 页面的特征, 不是 Cloudflare 验证页、停放页
CMS_MARKERS = ('maccms', 'vod_', 'template/', 'class="stui-', 'class="module-', 'dyxs2')
BAD_MARKERS = ('Just a moment', '请不要频繁操作', 'domain is parked', 'is for sale', '域名已过期', '域名到期')

_ctx = ssl.create_default_context()
_ctx.check_hostname = False
_ctx.verify_mode = ssl.CERT_NONE


def fetch(url, timeout=20):
    req = urllib.request.Request(url, headers={'User-Agent': UA, 'Accept': '*/*'})
    with urllib.request.urlopen(req, timeout=timeout, context=_ctx) as r:
        return r.status, r.read().decode('utf-8', 'replace')


def load_sites():
    """站点 id -> (监控里的名字, [候选域名])"""
    _, text = fetch(SITES_URL)
    sites = {}
    for site_id, _name, monitor_key, domains in SITE.findall(text):
        sites[site_id] = (monitor_key or None, [d.rstrip('/') for d in re.findall(r'"(https?://[^"]+)"', domains)])
    if not sites:
        raise RuntimeError('站点表里没读到 new Site(...), 格式可能变了')
    return sites


def load_monitor():
    """监控里的名字 -> [搜得到的域名, best 在前]; 拉不到时返回空表"""
    try:
        _, text = fetch(MONITOR_URL)
        data = json.loads(text).get('sites') or {}
    except Exception as e:  # noqa: BLE001  监控挂了就只靠自己试
        print('监控拉取失败: %s' % e)
        return {}
    result = {}
    for key, site in data.items():
        urls = [u for u in site.get('urls') or [] if u.get('has_keyword') and u.get('url')]
        urls.sort(key=lambda u: (not u.get('is_best'), u.get('latency') or 1e9))
        result[key] = [u['url'].rstrip('/') for u in urls]
    return result


def works(search_url, origin):
    url = ORIGIN.sub(origin, search_url).replace('{keyword}', urllib.parse.quote('海贼王'))
    try:
        status, body = fetch(url)
    except Exception as e:  # noqa: BLE001
        print('    %s 不能用: %s' % (origin, str(e)[:80]))
        return False
    ok = status == 200 and len(body) > 1000 and any(m in body for m in CMS_MARKERS) and not any(m in body for m in BAD_MARKERS)
    print('    %s %s (HTTP %s)' % (origin, '能用' if ok else '不能用', status))
    return ok


def pick(file, search_url, sites, monitor):
    current = ORIGIN.match(search_url).group(1)
    site_id = FILES[file]
    if site_id not in sites:
        print('%s: 站点表里没有 %s, 不动' % (file, site_id))
        return None
    monitor_key, seeds = sites[site_id]
    good = monitor.get(monitor_key) if monitor_key else None
    if good:
        if current in good:
            print('%s: 监控里 %s 搜得到, 不动' % (file, current))
            return None
        print('%s: 监控里 %s 搜不到, 换成 %s' % (file, current, good[0]))
        return good[0]
    print('%s: 监控里没有能用的域名 (%s), 自己试' % (file, monitor_key))
    if works(search_url, current):
        return None
    for origin in seeds:
        if origin != current and works(search_url, origin):
            return origin
    print('%s: 都不能用, 不动' % file)
    return None


def main():
    sys.stdout.reconfigure(encoding='utf-8')
    dry_run = '--dry-run' in sys.argv[1:]
    sites = load_sites()
    monitor = load_monitor()
    changes = []
    for file in FILES:
        path = os.path.join(SOURCES_DIR, file)
        with open(path, encoding='utf-8', newline='') as f:
            text = f.read()
        data = json.loads(text)
        search_url = data['arguments']['config']['searchUrl']
        new_origin = pick(file, search_url, sites, monitor)
        if not new_origin:
            continue
        old_origin = ORIGIN.match(search_url).group(1)
        changes.append('%s: %s -> %s' % (data['arguments']['name'], old_origin, new_origin))
        if not dry_run:
            text, n = SEARCH_URL_LINE.subn(lambda m: m.group(1) + new_origin, text, count=1)
            assert n == 1, file
            with open(path, 'w', encoding='utf-8', newline='') as f:
                f.write(text)
    print('要换的: %s' % ('; '.join(changes) or '没有'))
    report = os.environ.get('SYNC_REPORT')
    if report and not dry_run:
        with open(report, 'w', encoding='utf-8') as f:
            f.write('\n'.join(changes))


if __name__ == '__main__':
    main()
