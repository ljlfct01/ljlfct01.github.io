# -*- coding: utf-8 -*-
# 追影4K (cn.lyyytv.android.tv) TVBox py 站点
# 接口: http://cmszy.9513tv.vip/api.php/app/ (苹果CMS V10 app接口)
# 播放地址 lvdou+ 加密: appzy.lyyytv.cn /api/main/init 取 maccms_key
#   key = maccms_key[0:16], iv = maccms_key[-16:], AES/CBC/PKCS7, base64
# 逆向自 custom_spider.jar AppYsV2 + 主程序 Le5/n; k5/m.a
import sys, re, json, time, base64, hashlib
from urllib.parse import quote, unquote

try:
    from Crypto.Cipher import AES
    from Crypto.Util.Padding import unpad
except ImportError:
    from Cryptodome.Cipher import AES
    from Cryptodome.Util.Padding import unpad

sys.path.append('../../')
try:
    from base.spider import Spider
except Exception:
    class Spider:  # 本地测试桩
        def __init__(self): pass

API = 'http://cmszy.9513tv.vip/api.php/app/'
UA = 'Dalvik/2.1.0 (Linux; U; Android 9; 2509FPN0BC Build/PQ3A.190705.09211140)'
INIT_URL = ('http://appzy.lyyytv.cn/api/main/init?time=time'
            '&token='
            '&app_id=10000&apk_mark=box-lvdo-ui-6&version=3.3.241017')

_cache = {'key': None, 'ts': 0}

# 线路名映射（参考观影脚本：云盘线路显示运营商标签）
LINE_NAME_MAP = {
    'YD': '移动云',
    'TY': '天翼云',
    'LT': '联通云',
}

# 播放源排序权重：移动云首位，天翼云第二，其余排后
SOURCE_ORDER = {
    '移动云': 0,
    '天翼云': 1,
    '联通云': 2,
}


def _http_get(url, timeout=15):
    import urllib.request
    req = urllib.request.Request(url, headers={
        'User-Agent': UA,
        'Accept-Encoding': 'identity',
        'Connection': 'close',
    })
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode('utf-8', 'replace')


def _jget(url):
    return json.loads(_http_get(url))


# 集数名垃圾标记（命中才触发长名截断，避免误伤正常片名）
_JUNK_MARKS = ('1080P', '1080p', '720P', '(高清', '（高清', 'H265', 'H.265',
               'HEVC', '公众号', 'QQ频道', '企鹅群', 'ysepan')


def _clean_ep_name(name):
    """集数名清洗：砍掉画质/压制组/水印/日期等冗余后缀。
    例：第01话 1080P(高清SDR)(9161161)-H265...-公众号、QQ频道... → 第01话
        第01集-2023-09-25 → 第01集；漫长的季节_01_4K → 01；01-4K → 01
    """
    if not name:
        return name
    n = name.strip()
    # 1) 第X话/集/期/季/年/回/部 开头：截到该词
    m = re.match(r'^(第\s*\d+\s*[话集期季年回部]+)', n)
    if m:
        return m.group(1).replace(' ', '')
    # 2) 剧名_集号_后缀：漫长的季节_01_4K → 01
    m = re.match(r'^[^_]+_(\d+)(?:_.*)?$', n)
    if m:
        return m.group(1)
    # 3) 数字-后缀：01-4K / 01~4K → 01
    m = re.match(r'^(\d+)[\s\-~－].*$', n)
    if m:
        return m.group(1)
    # 4) 含垃圾标记的长名：截到第一个分隔符（括号/横线/竖线）
    if any(mark in n for mark in _JUNK_MARKS) and len(n) > 8:
        m = re.match(r'^(.{1,10}?)\s*[\(（\-\|]', n)
        if m and m.group(1).strip():
            return m.group(1).strip()
    return n


def _get_maccms_key():
    """从 init 接口取 maccms_key，缓存6小时。响应体：去引号后前16位=key=iv 的 AES 加密"""
    if _cache['key'] and time.time() - _cache['ts'] < 6 * 3600:
        return _cache['key']
    import urllib.request
    req = urllib.request.Request(INIT_URL, headers={
        'User-Agent': 'okhttp-okgo/jeasonlzy', 'Accept-Encoding': 'identity'})
    with urllib.request.urlopen(req, timeout=15) as r:
        raw = r.read().decode('utf-8', 'replace')
    s = json.loads(raw).strip().replace('"', '')
    key16 = s[:16]
    ct = s[16:]
    pt = unpad(AES.new(key16.encode(), AES.MODE_CBC, key16.encode())
               .decrypt(base64.b64decode(ct)), 16)
    mkey = json.loads(pt)['data']['siteConfig']['maccms_key']
    _cache['key'] = mkey
    _cache['ts'] = time.time()
    return mkey


def _decrypt_lvdou(b64text):
    """lvdou+xxx → 明文直链。maccms_key 32位: 前16=key 后16=iv；含|则按|分割"""
    mk = _get_maccms_key()
    if '|' in mk:
        parts = mk.split('|')
        key, iv = parts[0][:16].encode(), parts[-1][-16:].encode()
    else:
        key, iv = mk[:16].encode(), mk[-16:].encode()
    ct = base64.b64decode(b64text)
    pt = unpad(AES.new(key, AES.MODE_CBC, iv).decrypt(ct), 16)
    return pt.decode('utf-8', 'replace')


class Spider(Spider):
    def getName(self):
        return '追影4K'

    def init(self, extend=''):
        pass

    def homeContent(self, filter):
        nav = _jget(API + 'nav?token=')
        classes = []
        for t in nav.get('list', []):
            classes.append({
                'type_id': str(t['type_id']),
                'type_name': t['type_name'],
            })
        result = {'class': classes}
        # 首页推荐
        try:
            iv = _jget(API + 'index_video?token=')
            videos = []
            for blk in (iv.get('list') if isinstance(iv.get('list'), list) else []):
                pass
            # index_video 结构不定，直接用第一个分类前18部做推荐
            vlist = _jget(API + 'video?tid=1&class=&area=&lang=&year=&limit=18&pg=1')
            for v in vlist.get('list', [])[:18]:
                videos.append(self._vod_short(v))
            result['list'] = videos
        except Exception:
            pass
        if filter:
            try:
                result['filters'] = self._build_filters(nav)
            except Exception:
                pass
        return result

    def _vod_short(self, v):
        return {
            'vod_id': str(v['vod_id']),
            'vod_name': v.get('vod_name', ''),
            'vod_pic': v.get('vod_pic', ''),
            'vod_remarks': v.get('vod_remarks', ''),
        }

    def _build_filters(self, nav):
        filters = {}
        for t in nav.get('list', []):
            tid = str(t['type_id'])
            ext = t.get('type_extend') or {}
            f = []
            for key, label in (('class', '类型'), ('area', '地区'),
                               ('lang', '语言'), ('year', '年份')):
                val = (ext.get(key) or '').strip()
                if not val:
                    continue
                items = [{'n': '全部', 'v': ''}] + [
                    {'n': x.strip(), 'v': x.strip()} for x in val.split(',') if x.strip()]
                f.append({'key': key, 'name': label, 'value': items})
            filters[tid] = f
        return filters

    def categoryContent(self, tid, pg, filter, extend):
        pg = int(pg) if str(pg).isdigit() else 1
        extend = extend or {}
        url = (API + 'video?tid=%s&class=%s&area=%s&lang=%s&year=%s&limit=18&pg=%d'
               % (tid, quote(extend.get('class', '')), quote(extend.get('area', '')),
                  quote(extend.get('lang', '')), quote(extend.get('year', '')), pg))
        d = _jget(url)
        videos = [self._vod_short(v) for v in d.get('list', [])]
        pagecount = int(d.get('pagecount') or 1)
        return {
            'list': videos,
            'page': pg,
            'pagecount': pagecount,
            'limit': 18,
            'total': int(d.get('total') or 0),
        }

    def detailContent(self, ids):
        vid = ids[0]
        d = _jget(API + 'video_detail?id=' + vid)
        v = d.get('data') or {}
        play_from = (v.get('vod_play_from') or '').split('$$$')
        play_url = (v.get('vod_play_url') or '').split('$$$')
        episodes = []
        for from_name, ep_group in zip(play_from, play_url):
            if not from_name or not ep_group:
                continue
            # 线路名映射：4K-YD→移动云, 4K-TY→天翼云, 4K-LT→联通云, 其余去4K-前缀
            from_name = from_name.replace('4K-', '', 1)
            from_name = LINE_NAME_MAP.get(from_name, from_name)
            eps = []
            for item in ep_group.split('#'):
                item = item.strip()
                if not item or '$' not in item:
                    continue
                name, _, raw = item.partition('$')
                # 集数名清洗（砍画质/水印/日期等冗余），播放串保留原始 lvdou 标记
                eps.append(_clean_ep_name(name) + '$' + raw)
            if eps:
                episodes.append((from_name, eps))
        # 播放源排序：移动云首位，天翼云第二，其余保持原顺序
        episodes.sort(key=lambda x: SOURCE_ORDER.get(x[0], 9))
        vod = {
            'vod_id': vid,
            'vod_name': v.get('vod_name', ''),
            'vod_pic': v.get('vod_pic', ''),
            'type_name': (v.get('vod_class') or '').replace(' / ', ','),
            'vod_year': v.get('vod_year', ''),
            'vod_area': v.get('vod_area', ''),
            'vod_lang': v.get('vod_lang', ''),
            'vod_remarks': v.get('vod_remarks', ''),
            'vod_actor': (v.get('vod_actor') or '').replace(' / ', ','),
            'vod_director': v.get('vod_director', ''),
            'vod_content': v.get('vod_content', ''),
        }
        vod_play_from = []
        vod_play_url = []
        for from_name, eps in episodes:
            vod_play_from.append(from_name)
            vod_play_url.append('#'.join(eps))
        vod['vod_play_from'] = '$$$'.join(vod_play_from)
        vod['vod_play_url'] = '$$$'.join(vod_play_url)
        return {'list': [vod]}

    def searchContent(self, key, quick, pg='1'):
        pg = str(pg or '1')
        d = _jget(API + 'search?text=' + quote(key) + '&pg=' + pg)
        videos = [self._vod_short(v) for v in d.get('list', [])]
        return {'list': videos, 'page': int(pg or 1)}

    def playerContent(self, flag, id, vipflags):
        # id 格式: 原始播放串（lvdou+xxx 或 http直链）
        raw = id
        parse = 0
        url = raw
        if raw.startswith('lvdou+'):
            try:
                url = _decrypt_lvdou(raw[len('lvdou+'):].replace('\\u003d', ''))
            except Exception:
                url = raw
        elif 'lvdou-' in raw and 'lvdou' in raw[1:]:
            m = re.search(r'lvdou-(.*?)-lvdou', raw)
            if m:
                try:
                    j = json.loads(base64.b64decode(m.group(1)).decode('utf-8', 'replace'))
                    url = j.get('url') or raw
                except Exception:
                    pass
        if 'qq.com' in url or 'v.qq.com' in url or 'iqiyi' in url or 'youku' in url \
                or 'mgtv' in url or 'bilibili.com' in url:
            parse = 1
        return {'parse': parse, 'playUrl': '', 'url': url, 'header': {'User-Agent': UA}}

    def isVideoFormat(self, url):
        return True

    def manualVideoCheck(self):
        return False

    def localProxy(self, param):
        return [200, 'text/plain', '', '']


if __name__ == '__main__':
    # 本地自测
    s = Spider()
    print('== home ==')
    h = s.homeContent(True)
    print([c['type_name'] for c in h['class']][:6])
    print('推荐:', [(v['vod_name'], v['vod_remarks']) for v in h.get('list', [])[:3]])
    print('== category 1 ==')
    c = s.categoryContent('1', '1', True, {})
    print([(v['vod_name'], v['vod_remarks']) for v in c['list'][:5]])
    print('== detail 215746 ==')
    dd = s.detailContent(['215746'])
    v = dd['list'][0]
    print(v['vod_name'], '|线路:', v['vod_play_from'])
    print('播放串样例:', v['vod_play_url'][:180])
    print('== player ==')
    ep_raw = v['vod_play_url'].split('$$$')[0].split('#')[0].split('$', 1)[1]
    p = s.playerContent('4K-YD', ep_raw, [])
    print(p)
