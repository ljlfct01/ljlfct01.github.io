#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
网盘聚合.py — 22 站聚合版 · 五免登引擎（结构参照 短剧聚合.py）

胶囊行 = 玩偶/木偶/多多/欧歌/二小/虎斑/快映/花卷/卡卡/即刻/指南/双星/爱盼/觅盘/趣盘/盘搜/盘搜2/盘搜3/大盘搜/皮搜/小云搜/花园
点胶囊切换站点看分类/海报；搜索一次搜全部站，结果角标带站名。
免登直链五引擎：UC / 夸克 / 小飞机(feijipan) / 蓝奏云(lanzou) / 移动云盘(yun.139)；
UC 走 pr=UCBrowser&fr=wechat，夸克走 pr=pc&fr=wechat；两者均无 Cookie/ut/转存，夸克保留本地并发代理抗限速，
小飞机 302 直链不限速，蓝奏过 acw_sc__v2 挑战取直链，移动云盘直链是 HLS m3u8（须播放时现取）。

JSON 线路写法（配置里只挂这一条聚合线路即可）：
{
  "key": "网盘聚合",
  "name": "网盘",
  "type": 3,
  "api": "./py/网盘聚合.py",
  "searchable": 1,
  "quickSearch": 1,
  "filterable": 1,
  "changeable": 1,
  "ext": {
    "mode": "",
    "uc_cookie": "",
    "quark_cookie": "",
    "fast": "1"
  }
}
说明：
- mode："" = 聚合模式；"uc" = UC免登专站；"quark" = 夸克免登专站；
  "uc,quark"（也认 "uc+quark" / "uc quark" / "pan"）= UC+夸克双模式专站；
  "fj"/"lz"/"yd" = 小飞机/蓝奏/移动云盘专站（可与 uc/quark 组合，如 "uc,fj"）。
  双模式验证语义为"或"：UC 或夸克任一能播即保留。
- uc_cookie / quark_cookie 是可选的自有账号 Cookie，默认留空即可。
  ★ 2026-11-27 实测 UC（pr=UCBrowser）与夸克（pr=pc/ucpro）均可经 fr=wechat 匿名取直链，
    无 Cookie、ut 或转存，5GB 级视频 API 200、媒体 206；夸克不要使用 pr=UCBrowser（会报 41027）。
- fast：仅聚合模式"仅UC免登/仅夸克免登"筛选用，1=只查有无链接（快），0=逐条试播（准但慢）。
- 夸克匿名播放自动使用本地并发代理，无需任何开关或线程参数；代理内部固定96线程，
  使用共享队列动态领块、48MiB 有界预读和慢块补拉。
- UC 无限免登 = pc-api/file/download?pr=UCBrowser&fr=wechat 匿名直链（2026-11-27 实测恢复）。
"""

import sys
import ssl
import http.cookiejar
import os
import json
import requests
import base64
import time
import hashlib
import difflib
import re
import threading
import queue as _queue
import urllib.error
from urllib.parse import quote, unquote, urlencode
from concurrent.futures import ThreadPoolExecutor, wait, as_completed

import requests
try:
    from requests.adapters import HTTPAdapter
    from urllib3.util.retry import Retry
except Exception:
    HTTPAdapter = None
    Retry = None

sys.path.append('..')
try:
    from base.spider import Spider
except ImportError:
    class Spider:
        def init(self, extend=""):
            pass

try:
    from bs4 import BeautifulSoup
except ImportError:
    BeautifulSoup = None

MOBILE_UA = ("Mozilla/5.0 (Linux; Android 11; M2007J3SC Build/RKQ1.200826.002; wv) "
             "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/77.0.3865.120 "
             "MQQBrowser/6.2 TBS/045714 Mobile Safari/537.36")
PC_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
         "uc-cloud-drive/2.5.20 Chrome/100.0.4896.160 Electron/18.3.5.4-b478491100 "
         "Safari/537.36 Channel/pckk_other_ch")
TV_UA = ("Mozilla/5.0 (Linux; U; Android 12; zh-cn; V2238A Build/V417IR) "
         "AppleWebKit/533.1 (KHTML, like Gecko) Mobile Safari/533.1")
DART_UA = "Dart/2.19(dart:io)"

VIDEO_EXT = ('.mp4', '.mkv', '.ts', '.iso', '.rmvb', '.avi', '.mov', '.mpeg', '.mpg',
             '.wmv', '.3gp', '.asf', '.m4v', '.flv', '.vob', '.strm', '.tp', '.f4v',
             '.webm', '.m2ts', '.ogv')


def _is_video_name(name):
    """视频扩展名兜底：分享者改后缀伪装防和谐时，服务端会把文件归到 category=5（其他），
    _walk 只认 category 1/2 会漏收；按扩展名白名单再兜一层（21 种）。
    .torrent 不在白名单，依然正确排除。"""
    return str(name or "").lower().endswith(VIDEO_EXT)

# ---------------------------------------------------------------------------
# 网盘链接正则（详情页通用提取）
# ---------------------------------------------------------------------------
PAN_RES = [
    ("UC",   re.compile(r"https?://drive\.uc\.cn/s/[0-9a-zA-Z]+(?:\?pwd=\w+)?")),
    ("夸克",  re.compile(r"https?://pan\.quark\.cn/s/[0-9a-zA-Z]+(?:\?pwd=\w+)?")),
    ("百度",  re.compile(r"https?://pan\.baidu\.com/s/[0-9a-zA-Z_\-]+(?:\?pwd=\w+)?")),
    ("迅雷",  re.compile(r"https?://pan\.xunlei\.com/s/[\w\-]+")),
    ("天翼",  re.compile(r"https?://cloud\.189\.cn/(?:t/|web/share\?code=)[\w]+")),
    ("阿里",  re.compile(r"https?://(?:www\.)?(?:aliyundrive|alipan)\.com/s/[\w]+")),
    ("移动",  re.compile(r"https?://caiyun\.139\.com/[\w/]+")),
    # ===== 新增：三个已实测免登可播的网盘 =====
    ("小飞机", re.compile(r"https?://share\.feijipan\.com/s/[A-Za-z0-9]+")),
    ("蓝奏",  re.compile(r"https?://[a-z0-9.\-]*lanzou[a-z]*\.(?:com|net|org|cn)/[^\s\"'<>]+")),
    ("移动云盘", re.compile(r"https?://yun\.139\.com/shareweb/#?/?w?/i/[A-Za-z0-9]+")),
]


def make_session(ua=MOBILE_UA):
    s = requests.Session()
    s.headers.update({"User-Agent": ua})
    if HTTPAdapter is not None and Retry is not None:
        try:
            retry = Retry(total=1, backoff_factor=0.2, status_forcelist=[429, 500, 502, 503])
            adapter = HTTPAdapter(max_retries=retry, pool_connections=8, pool_maxsize=32)
            s.mount("https://", adapter)
            s.mount("http://", adapter)
        except Exception:
            pass
    return s


def _ensure_url(site):
    """懒探测镜像：首次用到该站时才 HEAD 探测（3s 超时），加载期零网络"""
    if site.get("_url_ok"):
        return
    ok = False
    for _att in range(2):           # 抖一次就熔断5分钟太狠：每个镜像探两轮再判死
        for u in site["site"]:
            try:
                site["session"].head(u, timeout=2.5, allow_redirects=True)
                site["url"] = u
                ok = True
                break
            except Exception:
                # 有的站（如 dmhy 镜像）拒绝 HEAD：GET 流式补探一次
                try:
                    r = site["session"].get(u, timeout=3, stream=True)
                    r.close()
                    site["url"] = u
                    ok = True
                    break
                except Exception:
                    continue
        if ok:
            break
    site["_url_ok"] = True
    if not ok:
        # 全部镜像都连不上：熔断 5 分钟，之后每次加载/搜索直接跳过不再白等
        site["_dead_until"] = time.time() + 300


def http_get(session, url, timeout=8, headers=None, binary=False):
    r = session.get(url, timeout=timeout, headers=headers or {})
    r.encoding = 'utf-8'
    return r.content if binary else r.text




# ---------------------------------------------------------------------------
# UC 网盘解析（共用一份，来自原 网盘搜索.py）
# ---------------------------------------------------------------------------
class UCDrive:
    PC_API = "https://pc-api.uc.cn/1/clouddrive"
    OPEN_API = "https://open-api-drive.uc.cn"
    SHARE_RE = re.compile(r"https?://drive\.uc\.cn/s/([0-9a-zA-Z]+)(?:\?pwd=(\w+))?")

    def __init__(self, cookie=""):
        self.cookie = cookie
        self._stoken_cache = {}
        self._machine_code = None

    # ---------- 公共 ----------
    def _headers_common(self):
        return {"Referer": "https://drive.uc.cn", "Cookie": self.cookie or "", "User-Agent": PC_UA}

    def _headers_anon(self):
        return {"User-Agent": PC_UA, "Accept-Encoding": "identity", "Referer": "https://drive.uc.cn"}

    def _post_json(self, url, body, headers=None, timeout=20):
        hdrs = {"User-Agent": PC_UA, "Content-Type": "application/json; charset=utf-8"}
        if headers:
            hdrs.update(headers)
        resp = requests.post(url, json=body, headers=hdrs, timeout=timeout)
        resp.encoding = "utf-8"
        return resp.text

    def share_token(self, pwd_id, passcode=""):
        url = f"{self.PC_API}/share/sharepage/token?__t={int(time.time() * 1000)}"
        body = {"pwd_id": pwd_id, "passcode": passcode or ""}
        text = self._post_json(url, body, self._headers_common())
        data = json.loads(text)
        stoken = (data.get("data") or {}).get("stoken", "")
        if stoken:
            self._stoken_cache[pwd_id] = stoken
        return data, stoken

    def _get_stoken(self, pwd_id, passcode=""):
        if pwd_id in self._stoken_cache:
            return self._stoken_cache[pwd_id]
        _, stoken = self.share_token(pwd_id, passcode)
        return stoken

    def list_videos(self, share_url, passcode="", limit=0):
        """返回 [{'fid','file_name','size','share_fid_token','pwd_id','stoken'}]
        limit>0 时找到 limit 个视频即停（验证场景免整树遍历）"""
        m = self.SHARE_RE.search(share_url or "")
        if not m:
            return []
        pwd_id, url_pwd = m.group(1), m.group(2)
        pc = passcode or url_pwd or ""
        try:
            stoken = self._get_stoken(pwd_id, pc)
        except Exception:
            return []
        if not stoken:
            return []
        out = []
        self._walk(pwd_id, stoken, "0", out, depth=0, limit=limit)
        return out

    def _walk(self, pwd_id, stoken, pdir_fid, out, depth, limit=0):
        if depth > 12 or (limit and len(out) >= limit):
            return
        page = 1
        while True:
            url = (f"{self.PC_API}/share/sharepage/detail?pr=UCBrowser&fr=pc"
                   f"&pwd_id={pwd_id}&stoken={quote(stoken)}&pdir_fid={pdir_fid}"
                   f"&force=0&_page={page}&_size=50&_sort=file_type:asc,file_name:asc")
            r = requests.get(url, headers=self._headers_common(), timeout=10)
            r.encoding = "utf-8"
            data = r.json()
            items = (data.get("data") or {}).get("list") or []
            if not items:
                break
            for it in items:
                if it.get("dir"):
                    self._walk(pwd_id, stoken, it.get("fid", "0"), out, depth + 1, limit)
                elif it.get("file") and (it.get("category") in (1, 2)
                                         or _is_video_name(it.get("file_name"))):
                    out.append({"fid": it.get("fid", ""),
                                "file_name": it.get("file_name", "未命名"),
                                "size": it.get("size", 0),
                                "share_fid_token": it.get("share_fid_token", ""),
                                "pwd_id": pwd_id, "stoken": stoken})
                if limit and len(out) >= limit:
                    return
            if len(items) < 50:
                break
            page += 1

    # ---------- 播放链 1：匿名直链（无限） ----------
    def download_url_anon(self, pwd_id, fid, fid_token):
        """UC 微信客户端匿名通道：只带 stoken + 文件 token，无 Cookie、ut 或转存。
        2026-11-27 实测：普通视频及 5GB 级视频均 API 200、媒体 206。"""
        try:
            stoken = self._get_stoken(pwd_id) or ""
        except Exception:
            stoken = ""
        body = {"fids": [fid], "fids_token": [fid_token], "pwd_id": pwd_id,
                "stoken": stoken, "speedup_session": ""}
        url = f"{self.PC_API}/file/download?pr=UCBrowser&fr=wechat"
        text = self._post_json(url, body, self._headers_anon())
        data = json.loads(text)
        arr = data.get("data") or []
        if not arr:
            return ""
        return arr[0].get("download_url", "") or ""

    def play_anonymous(self, pwd_id, fid, fid_token):
        """jar 的 q() 无限分支：裸直链 + f() 头，关键是 Referer = download_url + '\\'（CDN 回调鉴权认它）"""
        dl = self.download_url_anon(pwd_id, fid, fid_token)
        if not dl:
            return {"parse": 0, "url": "", "header": self._headers_anon()}
        return {"parse": 0, "url": dl,
                "header": {"User-Agent": PC_UA, "Accept-Encoding": "identity", "Referer": dl + "\\"}}

    def stream_alive(self, dl, timeout=6):
        """探测 CDN 直链是否真能流出字节（Range 0-0 头探测，与播放同请求头）。
        脚本就跑在播放设备上：这里连不上/被拒，播放器一样缓冲死 → 判不可播"""
        if not dl:
            return False
        try:
            r = requests.get(dl, headers={"User-Agent": PC_UA, "Accept-Encoding": "identity",
                                          "Referer": dl + "\\", "Range": "bytes=0-0"},
                             stream=True, timeout=timeout)
            ok = r.status_code in (200, 206)
            r.close()
            return ok
        except Exception:
            return False


# ---------------------------------------------------------------------------
# 夸克网盘解析（免登直链）
#
# 与 UC 完全对称的一套机制：分享未过期 → 匿名展开出视频 → 匿名直链可取 → CDN 头探测可连
# ★ 2026-11-27 匿名通道：file/download 使用 pr=pc&fr=wechat，
#   只带 stoken + 文件 token，独立请求不带 Cookie，不需要 ut 或转存；5GB 级视频实测 200/206。
# ★ 配置 quark_cookie 时仍保留原登录通道；匿名播放与 CDN 探测不再依赖旧会话 cookie。
# ---------------------------------------------------------------------------
class QuarkDrive:
    PC_API = "https://drive-pc.quark.cn/1/clouddrive"
    SHARE_RE = re.compile(r"https?://pan\.quark\.cn/s/([0-9a-zA-Z]+)(?:\?pwd=(\w+))?")
    # 微信客户端匿名通道：pr=pc / ucpro 均可，UCBrowser 在夸克会报 41027
    DL_PR = "pc"

    def __init__(self, cookie=""):
        self.cookie = cookie
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": PC_UA})
        self._stoken_cache = {}

    # ---------- 公共 ----------
    def _headers(self):
        h = {"Referer": "https://pan.quark.cn", "User-Agent": PC_UA}
        if self.cookie:
            h["Cookie"] = self.cookie
        return h

    def cookie_header(self):
        """当前会话里的 cookie（CDN 拉流必须带）——兼容 CookieJar 与 dict 两种形态"""
        parts = []
        ck = getattr(self.session, "cookies", None)
        try:
            if isinstance(ck, dict):
                parts += ["%s=%s" % (k, v) for k, v in ck.items()]
            else:
                for c in ck:
                    parts.append("%s=%s" % (c.name, c.value))
        except Exception:
            pass
        if self.cookie:
            parts.append(self.cookie)
        return "; ".join(parts)

    def _post_json(self, url, body, headers=None, timeout=20):
        hdrs = {"User-Agent": PC_UA, "Content-Type": "application/json; charset=utf-8"}
        if headers:
            hdrs.update(headers)
        resp = self.session.post(url, json=body, headers=hdrs, timeout=timeout)
        resp.encoding = "utf-8"
        return resp.text

    # ---------- 匿名：分享 token / 列目录 ----------
    def share_token(self, pwd_id, passcode=""):
        url = f"{self.PC_API}/share/sharepage/token?__t={int(time.time() * 1000)}"
        body = {"pwd_id": pwd_id, "passcode": passcode or ""}
        try:
            text = self._post_json(url, body, self._headers())
            data = json.loads(text)
        except Exception:
            return {}, ""
        stoken = (data.get("data") or {}).get("stoken", "")
        if stoken:
            self._stoken_cache[pwd_id] = stoken
        return data, stoken

    def _get_stoken(self, pwd_id, passcode=""):
        if pwd_id in self._stoken_cache:
            return self._stoken_cache[pwd_id]
        _, stoken = self.share_token(pwd_id, passcode)
        return stoken

    def list_videos(self, share_url, passcode="", limit=0):
        """免登列出分享里的视频：[{'fid','file_name','size','share_fid_token','pwd_id','stoken'}]"""
        m = self.SHARE_RE.search(share_url or "")
        if not m:
            return []
        pwd_id, url_pwd = m.group(1), m.group(2)
        pc = passcode or url_pwd or ""
        try:
            stoken = self._get_stoken(pwd_id, pc)
        except Exception:
            return []
        if not stoken:
            return []
        out = []
        self._walk(pwd_id, stoken, "0", out, depth=0, limit=limit)
        return out

    def _walk(self, pwd_id, stoken, pdir_fid, out, depth, limit=0):
        if depth > 12 or (limit and len(out) >= limit):
            return
        page = 1
        while True:
            url = (f"{self.PC_API}/share/sharepage/detail?pr=ucpro&fr=pc"
                   f"&pwd_id={pwd_id}&stoken={quote(stoken)}&pdir_fid={pdir_fid}"
                   f"&force=0&_page={page}&_size=50&_sort=file_type:asc,file_name:asc")
            try:
                r = self.session.get(url, headers=self._headers(), timeout=10)
                r.encoding = "utf-8"
                data = r.json()
            except Exception:
                break
            items = (data.get("data") or {}).get("list") or []
            if not items:
                break
            for it in items:
                if it.get("dir"):
                    self._walk(pwd_id, stoken, it.get("fid", "0"), out, depth + 1, limit)
                elif it.get("file") and (it.get("category") in (1, 2)
                                         or _is_video_name(it.get("file_name"))):
                    out.append({"fid": it.get("fid", ""),
                                "file_name": it.get("file_name", "未命名"),
                                "size": it.get("size", 0),
                                "share_fid_token": it.get("share_fid_token", ""),
                                "pwd_id": pwd_id, "stoken": stoken})
                if limit and len(out) >= limit:
                    return
            if len(items) < 50:
                break
            page += 1

    # ---------- 播放链：匿名直链（免登） ----------
    def _warm_session(self, pwd_id, stoken):
        """匿名会话要 __sdid + __pugs 两个 cookie 才认 file/download；
        没列过目录时先列一次把会话跑热（否则 download 返回空）"""
        names = set()
        ck = getattr(self.session, "cookies", None)
        try:
            if isinstance(ck, dict):
                names = set(ck.keys())
            else:
                names = {c.name for c in ck}
        except Exception:
            pass
        if "__pugs" in names:
            return
        try:
            self._walk(pwd_id, stoken, "0", [], depth=0, limit=1)
        except Exception:
            pass

    def download_info(self, pwd_id, fid, fid_token):
        """匿名走 pr=pc&fr=wechat，无 Cookie/ut/转存；配置账号 Cookie 时保留原登录通道。"""
        try:
            stoken = self._get_stoken(pwd_id) or ""
        except Exception:
            stoken = ""
        anonymous = not self.cookie
        if not anonymous:
            self._warm_session(pwd_id, stoken)
        body = {"fids": [fid], "fids_token": [fid_token], "pwd_id": pwd_id,
                "stoken": stoken, "speedup_session": ""}
        fr = "wechat" if anonymous else "pc"
        url = f"{self.PC_API}/file/download?pr={self.DL_PR}&fr={fr}"
        try:
            if anonymous:
                # 独立请求：不携带匿名列目录时 Session 里遗留的任何 Cookie
                hdrs = self._headers()
                hdrs["Content-Type"] = "application/json; charset=utf-8"
                resp = requests.post(url, json=body, headers=hdrs, timeout=20)
                resp.encoding = "utf-8"
                text = resp.text
            else:
                text = self._post_json(url, body, self._headers())
            data = json.loads(text)
        except Exception:
            return {}
        arr = data.get("data") or []
        if not arr:
            return {}
        it = arr[0]
        return {"url": it.get("download_url", "") or "",
                "size": int(it.get("size") or 0),
                "name": it.get("file_name", "")}

    def download_url_anon(self, pwd_id, fid, fid_token):
        """匿名免登拿 download_url（pr=pc 绕开 50MiB 游客限制）"""
        return self.download_info(pwd_id, fid, fid_token).get("url", "") or ""

    def play_anonymous(self, pwd_id, fid, fid_token):
        """匿名直链无需 Cookie；只有显式配置 quark_cookie 时才附带账号登录态。"""
        dl = self.download_url_anon(pwd_id, fid, fid_token)
        if not dl:
            return {"parse": 0, "url": "", "header": self._headers()}
        h = {"User-Agent": PC_UA, "Accept-Encoding": "identity", "Referer": "https://pan.quark.cn"}
        if self.cookie:
            ck = self.cookie_header()
            if ck:
                h["Cookie"] = ck
        return {"parse": 0, "url": dl, "header": h}

    def stream_alive(self, dl, timeout=6):
        """探测 CDN 直链是否真能流出字节（Range 0-0 头探测，与播放同请求头）"""
        if not dl:
            return False
        h = {"User-Agent": PC_UA, "Accept-Encoding": "identity",
             "Referer": "https://pan.quark.cn", "Range": "bytes=0-0"}
        if self.cookie:
            ck = self.cookie_header()
            if ck:
                h["Cookie"] = ck
        try:
            try:
                getter = self.session if self.cookie else requests
                r = getter.get(dl, headers=h, stream=True, timeout=timeout)
            except TypeError:
                # 环境不支持 stream 参数时退回普通 GET（只看状态码）
                r = getter.get(dl, headers=h, timeout=timeout)
            ok = r.status_code in (200, 206)
            try:
                r.close()
            except Exception:
                pass
            return ok
        except Exception:
            return False


# ---------------------------------------------------------------------------
# 本地并发流代理（夸克游客直链"单连接限速"的正解）
#
# ★ 实测依据（2026-11-10，同机同网络、同一沙箱出口）：
#   - 对照：阿里 OSS 公网文件 8.0MB/s、华为镜像 9.0MB/s、腾讯镜像 9.4MB/s
#   - 夸克直链单连接恒定 0.10MB/s（≈800Kbps），换 UA / 换 host / 改 sp / 免 Range 全都一样
#   - 夸克 1/4/8/16 并发 => 0.10 / 0.38 / 0.76 / 1.49 MB/s（线性叠加）
#   ⇒ 结论：夸克是【单连接】限速（游客非会员策略），多连接即可绕过；
#     这和"UC 那种速度"的差距不在网络，而在 UC 给的是转码流、夸克只给原片。
# ★ 架构对齐 jar 的本地服务：jar 也有 ?do=ali&type=video&site=quark&...&thread=%d&chunksize=%d&url=%s
# ★ 播放器访问 http://127.0.0.1:<port>/s/<sid>，代理用 N 条独立连接并发拉同一段、按序喂给播放器，
#   支持 Range / Content-Range（ExoPlayer 会带 Range）。
# ★ 匿名夸克默认自动启用；任何一步失败都回退裸直链。
# ---------------------------------------------------------------------------
class LocalStreamProxy:
    _inst = None

    @classmethod
    def instance(cls):
        if cls._inst is None:
            cls._inst = cls()
        return cls._inst

    def __init__(self):
        self._srv = None
        self._port = 0
        self._items = {}
        self._seq = 0
        self._lock = threading.Lock()
        self.thread = 96        # 新版调度器两部原盘多轮实测：96 比48快，128无稳定增益；可由 ext 覆盖
        self.block = 65536      # 小块降低顺序输出的队头等待；大块实测首开和卡顿反而更严重
        self.readahead = 8      # 预读窗口 = 线程数 × 8 块；96线程时约48MiB，吸收持续供流波动
        self.hedge_after = 1.5  # 最靠前的慢块超过 1.5 秒仍未完成，就由空闲连接补拉同一块
        self.max_rescue = 4     # 最多 4 个补拉请求同时进行；先到先用，避免慢连接拖住整条流
        self.cache = 64 * 1024 * 1024  # 跨 Range 请求保留未消费预读块；已写给播放器的块立即释放

    # ---------- 服务端 ----------
    def _ensure_server(self):
        if self._srv is not None:
            return True
        try:
            import http.server as _hs
            import socketserver as _ss
            outer = self

            class _Handler(_hs.BaseHTTPRequestHandler):
                protocol_version = "HTTP/1.1"

                def log_message(self, *a):
                    pass

                def do_HEAD(self):
                    self.do_GET()

                def do_GET(self):
                    outer._handle(self)

            class _Server(_ss.ThreadingMixIn, _hs.HTTPServer):
                daemon_threads = True
                allow_reuse_address = True

            self._srv = _Server(("127.0.0.1", 0), _Handler)
            self._port = self._srv.server_address[1]
            threading.Thread(target=self._srv.serve_forever,
                             kwargs={"poll_interval": 0.3}, daemon=True).start()
            return True
        except Exception:
            self._srv = None
            return False

    def base_url(self):
        return "http://127.0.0.1:%d" % self._port

    def register(self, url, headers=None, size=0, refresh=None):
        """refresh：可选回调 () -> (new_url, new_headers)；夸克匿名会话 cookie 会过期（CDN 412），
        拉块失败时靠它换一条新直链续命"""
        if not url or not self._ensure_server():
            return ""
        with self._lock:
            self._seq += 1
            sid = "%08x" % ((self._seq * 2654435761) & 0xFFFFFFFF)
            self._items[sid] = {"url": url, "headers": dict(headers or {}),
                                "size": int(size or 0), "refresh": refresh}
            if len(self._items) > 96:      # 只保留最近的，防长时间运行内存涨
                for k in list(self._items.keys())[:48]:
                    self._items.pop(k, None)
        return sid

    def _total_size(self, it):
        """上游总长：从 Range: bytes=0-0 的 Content-Range 里取"""
        if it.get("size"):
            return it["size"]
        try:
            h = dict(it["headers"])
            h["Range"] = "bytes=0-0"
            r = requests.get(it["url"], headers=h, stream=True, timeout=(8, 12))
            m = re.search(r"/(\d+)\s*$", r.headers.get("Content-Range") or "")
            if m:
                it["size"] = int(m.group(1))
            ct = r.headers.get("Content-Type")
            if ct:
                it["ctype"] = ct
            try:
                r.close()
            except Exception:
                pass
        except Exception:
            pass
        return it.get("size") or 0

    @staticmethod
    def _parse_range(hdr, total):
        start, end = 0, (total - 1 if total else 0)
        if hdr:
            m = re.search(r"bytes=(\d*)-(\d*)", hdr)
            if m:
                s, e = m.group(1), m.group(2)
                if s == "" and e:
                    n = int(e)
                    start = max(0, total - n)
                    end = total - 1
                else:
                    start = int(s or 0)
                    end = int(e) if e else (total - 1 if total else start)
        if total and end >= total:
            end = total - 1
        if end < start:
            end = start
        return start, end

    # ---------- 上游拉流 ----------
    def _maybe_refresh(self, it):
        """直链/cookie 失效时调用 refresh 回调换新的。并发拉块线程共用一把锁：
        一个线程刷新期间其余线程等它刷完直接用新链，避免 96 个线程同时回源刷新"""
        if not it.get("refresh"):
            return False
        lock = it.setdefault("_rlock", threading.Lock())
        with lock:
            if time.time() - it.get("_refreshed_at", 0) < 15:   # 刚刷新过（或别的线程刚试过）
                return bool(it.get("url"))
            it["_refreshed_at"] = time.time()
            try:
                url, headers = it["refresh"]() or ("", {})
                if url:
                    it["url"] = url
                    it["headers"] = dict(headers or {})
                    return True
            except Exception:
                pass
            return False

    def _fetch_block(self, sess, it, start, end):
        """精确拉取一个 Range 块；短读重拉，错位响应和错误页绝不写入视频。
        401/403/410/412 才刷新直链；429/503 做有界退避，避免几十条连接同时刷新重试。"""
        sh = int(it.get("shift") or 0)      # PNG 伪装头：上游取流整体右移 sh 字节
        want = end - start + 1
        expected = start + sh
        for attempt in range(3):
            try:
                h = dict(it["headers"])
                h["Range"] = "bytes=%d-%d" % (expected, end + sh)
                r = sess.get(it["url"], headers=h, stream=True, timeout=(10, 30))
                status = r.status_code
                if status in (429, 503):
                    try:
                        retry_after = int(r.headers.get("Retry-After") or 0)
                    except Exception:
                        retry_after = 0
                    try:
                        r.close()
                    except Exception:
                        pass
                    if attempt < 2:
                        time.sleep(min(5.0, max(0.5 * (attempt + 1), retry_after)))
                        continue
                    return b""
                if status != 206:
                    try:
                        r.close()
                    except Exception:
                        pass
                    if status in (401, 403, 410, 412) and self._maybe_refresh(it):
                        continue
                    return b""
                # 必须确认服务端确实从请求偏移开始返回；200 全文件或错误 Content-Range
                # 若直接写出，会造成 MKV/MP4 字节错位，表面能起播但后续必然损坏。
                cr = r.headers.get("Content-Range") or ""
                match = re.match(r"bytes\s+(\d+)-(\d+)/(\d+|\*)", cr, re.I)
                if not match or int(match.group(1)) != expected:
                    try:
                        r.close()
                    except Exception:
                        pass
                    return b""
                buf, got = [], 0
                for c in r.iter_content(65536):
                    if not c:
                        continue
                    buf.append(c)
                    got += len(c)
                    if got >= want:
                        break
                try:
                    r.close()
                except Exception:
                    pass
                if got >= want:
                    return b"".join(buf)[:want]
            except Exception:
                pass
        return b""

    def _sniff(self, it):
        """拉文件头 512 字节嗅探【真实】格式，结果缓存进 item。
        ★ 分享文件扩展名完全不可信（实测一个 29 集分享里同时存在：
          .mkv→MP4、.mp4/.mp3→MKV，以及 PNG 伪装头+MP4 和 PNG 伪装头+MKV 两种防和谐文件）；
          伪装头不剥掉，播放器按错位字节解封装，51 分钟的视频只显示 15 秒。
        产出 it["shift"]（上游取流右移字节数）和 it["ctype"]（真实 Content-Type）"""
        if "_sniffed" in it:
            return
        it["_sniffed"] = True
        head = b""
        try:
            head = self._fetch_range(it, 0, 511) or b""
        except Exception:
            pass
        it["shift"], it["ctype"] = self._sniff_head(head, it.get("url") or "")

    @staticmethod
    def _sniff_head(head, url):
        """在文件头前 48 字节内定位真实容器签名（伪装头会顶掉 offset 0），
        返回 (shift, ctype)：shift = 伪装头长度；靠前出现的签名优先"""
        shift, ctype = 0, ""
        if head:
            i = head.find(b"\x1a\x45\xdf\xa3", 0, 48)          # EBML → MKV
            j = head.find(b"ftyp", 0, 48)                     # MP4 box 类型（前 4 字节是 box size）
            if j >= 4 and not (8 <= int.from_bytes(head[j - 4:j], "big") <= 64):
                j = -1                                        # 伪 ftyp（box size 不合理）
            if i >= 0 and (j < 4 or i <= j - 4):
                shift, ctype = i, "video/x-matroska"
            elif j >= 4:
                shift = j - 4
                ctype = "video/quicktime" if head[j + 4:j + 6] == b"qt" else "video/mp4"
            elif head[:3] == b"FLV":
                ctype = "video/x-flv"
            elif len(head) >= 377 and head[0] == 0x47 and head[188] == 0x47 and head[376] == 0x47:
                ctype = "video/mp2t"
            elif head[:3] == b"ID3" or head[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xf2"):
                ctype = "audio/mpeg"
        if not ctype:
            ctype = LocalStreamProxy._ext_mime(url)
        return shift, ctype

    @staticmethod
    def _ext_mime(url):
        """扩展名兜底（仅在 magic 嗅不出来时用）"""
        ext = os.path.splitext((url or "").split("?")[0].lower())[1]
        return {".mp4": "video/mp4", ".mkv": "video/x-matroska", ".flv": "video/x-flv",
                ".ts": "video/mp2t", ".m3u8": "application/vnd.apple.mpegurl",
                ".avi": "video/x-msvideo", ".mov": "video/quicktime"}.get(ext, "video/mp4")

    def _fetch_range(self, it, start, end):
        """单连接拉一段（探测用）"""
        sess = requests.Session()
        try:
            sess.trust_env = False
        except Exception:
            pass
        try:
            return self._fetch_block(sess, it, start, end)
        finally:
            try:
                sess.close()
            except Exception:
                pass

    @staticmethod
    def _cache_get(it, idx):
        """读取一个全局对齐块；缓存由同一分享文件的所有 Range 请求共享。"""
        lock = it.setdefault("_cache_lock", threading.Lock())
        cache = it.setdefault("_cache", {})
        with lock:
            data = cache.get(idx)
            if data is not None:
                cache.pop(idx, None)
                cache[idx] = data       # 最近使用，LRU 队尾
            return data

    def _cache_put(self, it, idx, data):
        """保存未消费预读块；即使播放器已断开也保留给下一次 Range 请求。"""
        if not data or idx < int(it.get("_played_upto") or 0):
            return             # 迟到的旧请求响应不得把已播放块重新塞回缓存
        lock = it.setdefault("_cache_lock", threading.Lock())
        cache = it.setdefault("_cache", {})
        limit = int(getattr(self, "cache", 64 * 1024 * 1024) or 0)
        if limit < len(data):
            return
        with lock:
            if idx in cache:
                return
            cache[idx] = data
            it["_cache_bytes"] = int(it.get("_cache_bytes") or 0) + len(data)
            while it["_cache_bytes"] > limit and len(cache) > 1:
                oldest = next(iter(cache))  # dict 保持插入顺序，淘汰最久未使用的块
                old = cache.pop(oldest)
                it["_cache_bytes"] -= len(old)

    @staticmethod
    def _cache_drop(it, idx):
        """只有完整写给播放器后才删除；断开时未消费数据仍可复用。"""
        lock = it.setdefault("_cache_lock", threading.Lock())
        cache = it.setdefault("_cache", {})
        with lock:
            data = cache.pop(idx, None)
            if data is not None:
                it["_cache_bytes"] = max(0, int(it.get("_cache_bytes") or 0) - len(data))
                it["_played_upto"] = max(int(it.get("_played_upto") or 0), idx + 1)

    def _pump(self, it, wfile, start, end):
        """共享队列动态取块 + 有序输出 + 慢块补拉 + 跨 Range 请求预读复用。

        所有任务按文件绝对位置对齐到 64KiB 全局块。Exo 播一段就断开时，未消费的
        预读块继续留在该文件的 LRU 缓存里；下一次从任意偏移续播可直接命中，不再重新下载。
        """
        W = max(1, min(int(self.thread or 96), 128))
        B = max(32768, int(self.block or 65536))
        prefetch = W * max(1, min(8, int(getattr(self, "readahead", 8) or 8)))
        hedge_after = max(0.8, float(getattr(self, "hedge_after", 1.5) or 1.5))
        max_rescue = max(1, min(8, int(getattr(self, "max_rescue", 4) or 4)))
        logical_total = max(0, self._total_size(it) - int(it.get("shift") or 0))
        first_block = start // B
        last_block = end // B
        nblocks = last_block - first_block + 1
        if nblocks <= 0 or logical_total <= 0:
            return
        cond = threading.Condition()
        done = {}                   # 当前请求的局部块号 -> 成功/失败
        active = {}                 # 局部块号 -> running / started / retried
        state = {"next": 0, "claim": 0, "stop": False, "client_gone": False,
                 "rescues": 0, "cond": cond}
        # 新 Range 请求到来时停止旧位置的后台预读；已经完成的块仍留在共享缓存。
        pump_lock = it.setdefault("_cache_lock", threading.Lock())
        with pump_lock:
            previous = it.get("_pump_state")
            it["_pump_state"] = state
            played_upto = int(it.get("_played_upto") or 0)
            # MKV/MP4 解封装会自动读文件尾索引再回到前面，并非用户拖动。
            # 回退读取必须重置旧高水位，否则当前新块会被 _cache_put 当成旧块拒收而断流。
            it["_played_upto"] = first_block if first_block < played_upto else played_upto
            cache = it.setdefault("_cache", {})
            for old_idx in [k for k in cache if k < it["_played_upto"]]:
                old = cache.pop(old_idx)
                it["_cache_bytes"] = max(0, int(it.get("_cache_bytes") or 0) - len(old))
        if previous is not None:
            with previous["cond"]:
                previous["stop"] = True
                previous["cond"].notify_all()

        def claim_task():
            """必须在 cond 内调用；返回 (局部块号, 是否补拉)，无任务返回 None。"""
            now = time.monotonic()
            while state["claim"] < nblocks and state["claim"] < state["next"] + prefetch:
                idx = state["claim"]
                state["claim"] += 1
                if self._cache_get(it, first_block + idx) is not None:
                    done[idx] = True
                    continue
                active[idx] = {"running": 1, "started": now, "retried": False}
                return idx, False
            if state["rescues"] < max_rescue:
                candidates = [idx for idx, meta in active.items()
                              if idx >= state["next"] and idx not in done
                              and not meta["retried"]
                              and now - meta["started"] >= hedge_after]
                if candidates:
                    idx = min(candidates)
                    meta = active[idx]
                    meta["retried"] = True
                    meta["running"] += 1
                    state["rescues"] += 1
                    return idx, True
            return None

        def worker():
            sess = None
            try:
                sess = requests.Session()
                sess.trust_env = False
            except Exception:
                sess = None
            try:
                while True:
                    task = None
                    with cond:
                        while not state["stop"]:
                            task = claim_task()
                            if task is not None:
                                break
                            if not active and (state["claim"] >= nblocks or
                                               (state["client_gone"] and
                                                state["claim"] >= state["next"] + prefetch)):
                                return
                            cond.wait(0.2)
                        if state["stop"] or task is None:
                            return
                    idx, rescued = task
                    global_idx = first_block + idx
                    s = global_idx * B
                    e = min(logical_total - 1, s + B - 1)
                    data = self._fetch_block(sess, it, s, e) if sess is not None else b""
                    if data:
                        self._cache_put(it, global_idx, data)
                    with cond:
                        if rescued:
                            state["rescues"] = max(0, state["rescues"] - 1)
                        meta = active.get(idx)
                        if meta is not None:
                            meta["running"] = max(0, meta["running"] - 1)
                        if idx not in done:
                            if data:
                                done[idx] = True        # 原请求与补拉谁先到就用谁
                                active.pop(idx, None)
                            elif meta is not None and meta["running"] <= 0:
                                done[idx] = False
                                active.pop(idx, None)
                        cond.notify_all()
            finally:
                try:
                    if sess is not None:
                        sess.close()
                except Exception:
                    pass

        for _ in range(min(W, nblocks)):
            threading.Thread(target=worker, daemon=True).start()
        try:
            while True:
                data = None
                with cond:
                    while state["next"] < nblocks and not state["stop"]:
                        data = self._cache_get(it, first_block + state["next"])
                        if data is not None or state["next"] in done:
                            break
                        cond.wait(0.3)
                    if state["stop"] or state["next"] >= nblocks:
                        break
                    idx = state["next"]
                    if data is None:
                        break               # 所有尝试失败，不能写入错位数据
                    state["next"] = idx + 1
                    cond.notify_all()
                global_idx = first_block + idx
                block_start = global_idx * B
                out_start = max(start, block_start)
                out_end = min(end, block_start + len(data) - 1)
                if out_end < out_start:
                    break
                wfile.write(data[out_start - block_start:out_end - block_start + 1])
                wfile.flush()
                self._cache_drop(it, global_idx)
        except Exception:
            pass
        finally:
            with cond:
                if state["next"] >= nblocks:
                    state["stop"] = True
                else:
                    # 播放器断开不等于任务作废：在原地继续补齐当前有界预读窗口，
                    # 供下一次 Range 直接命中；新请求/拖动会由上面的 previous.stop 取消。
                    state["client_gone"] = True
                cond.notify_all()

    # ---------- 请求处理 ----------
    def _handle(self, handler):
        try:
            path = handler.path.split("?")[0].strip("/")
            parts = path.split("/")
            if len(parts) != 2 or parts[0] not in ("s", "probe"):
                handler.send_response(404)
                handler.send_header("Content-Length", "0")
                handler.end_headers()
                return
            mode, sid = parts
            with self._lock:
                it = self._items.get(sid)
            if not it:
                handler.send_response(404)
                handler.send_header("Content-Length", "0")
                handler.end_headers()
                return
            if mode == "probe":      # 连通性自检（只拉 256B，验证上游+代理都通；大了白等起播）
                body = self._fetch_range(it, 0, 255)
                handler.send_response(200 if body else 502)
                handler.send_header("Content-Type", "application/octet-stream")
                handler.send_header("Content-Length", str(len(body)))
                handler.end_headers()
                if body:
                    handler.wfile.write(body)
                return
            self._sniff(it)      # 真实格式 + PNG 伪装头偏移（扩展名不可信）
            total = self._total_size(it) - int(it.get("shift") or 0)
            if total <= 0:
                handler.send_response(502)
                handler.send_header("Content-Length", "0")
                handler.end_headers()
                return
            start, end = self._parse_range(handler.headers.get("Range"), total)
            length = end - start + 1
            has_range = bool(handler.headers.get("Range"))
            handler.send_response(206 if has_range else 200)
            handler.send_header("Content-Type", it.get("ctype") or self._ext_mime(it.get("url") or ""))
            handler.send_header("Accept-Ranges", "bytes")
            handler.send_header("Content-Length", str(length))
            if has_range:
                handler.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, total))
            handler.end_headers()
            self._pump(it, handler.wfile, start, end)
        except Exception:
            try:
                handler.send_response(500)
                handler.send_header("Content-Length", "0")
                handler.end_headers()
            except Exception:
                pass


# ===================== 新增：免登直链三引擎（小飞机 / 蓝奏云 / 移动云盘） =====================
# 说明：本段为【新增代码】，不修改任何原有逻辑。
#   FeijipanDrive  小飞机网盘 feijipan.com   —— 免登，302 直链（不限速）
#   LanzouDrive    蓝奏云 lanzou*.com         —— 免登，直链
#   YidongDrive    移动云盘 139/yun.139.com   —— 免登，直链是 HLS m3u8
# 三者均为纯标准库实现，密钥/算法见各类的 docstring。

#<<SECTION:AES>>
# ---------------------------------------------------------------- 纯 Python AES
_SBOX = [
    0x63,0x7c,0x77,0x7b,0xf2,0x6b,0x6f,0xc5,0x30,0x01,0x67,0x2b,0xfe,0xd7,0xab,0x76,
    0xca,0x82,0xc9,0x7d,0xfa,0x59,0x47,0xf0,0xad,0xd4,0xa2,0xaf,0x9c,0xa4,0x72,0xc0,
    0xb7,0xfd,0x93,0x26,0x36,0x3f,0xf7,0xcc,0x34,0xa5,0xe5,0xf1,0x71,0xd8,0x31,0x15,
    0x04,0xc7,0x23,0xc3,0x18,0x96,0x05,0x9a,0x07,0x12,0x80,0xe2,0xeb,0x27,0xb2,0x75,
    0x09,0x83,0x2c,0x1a,0x1b,0x6e,0x5a,0xa0,0x52,0x3b,0xd6,0xb3,0x29,0xe3,0x2f,0x84,
    0x53,0xd1,0x00,0xed,0x20,0xfc,0xb1,0x5b,0x6a,0xcb,0xbe,0x39,0x4a,0x4c,0x58,0xcf,
    0xd0,0xef,0xaa,0xfb,0x43,0x4d,0x33,0x85,0x45,0xf9,0x02,0x7f,0x50,0x3c,0x9f,0xa8,
    0x51,0xa3,0x40,0x8f,0x92,0x9d,0x38,0xf5,0xbc,0xb6,0xda,0x21,0x10,0xff,0xf3,0xd2,
    0xcd,0x0c,0x13,0xec,0x5f,0x97,0x44,0x17,0xc4,0xa7,0x7e,0x3d,0x64,0x5d,0x19,0x73,
    0x60,0x81,0x4f,0xdc,0x22,0x2a,0x90,0x88,0x46,0xee,0xb8,0x14,0xde,0x5e,0x0b,0xdb,
    0xe0,0x32,0x3a,0x0a,0x49,0x06,0x24,0x5c,0xc2,0xd3,0xac,0x62,0x91,0x95,0xe4,0x79,
    0xe7,0xc8,0x37,0x6d,0x8d,0xd5,0x4e,0xa9,0x6c,0x56,0xf4,0xea,0x65,0x7a,0xae,0x08,
    0xba,0x78,0x25,0x2e,0x1c,0xa6,0xb4,0xc6,0xe8,0xdd,0x74,0x1f,0x4b,0xbd,0x8b,0x8a,
    0x70,0x3e,0xb5,0x66,0x48,0x03,0xf6,0x0e,0x61,0x35,0x57,0xb9,0x86,0xc1,0x1d,0x9e,
    0xe1,0xf8,0x98,0x11,0x69,0xd9,0x8e,0x94,0x9b,0x1e,0x87,0xe9,0xce,0x55,0x28,0xdf,
    0x8c,0xa1,0x89,0x0d,0xbf,0xe6,0x42,0x68,0x41,0x99,0x2d,0x0f,0xb0,0x54,0xbb,0x16,
]
_INV_SBOX = [0] * 256
for _i, _v in enumerate(_SBOX):
    _INV_SBOX[_v] = _i
_RCON = [0x01,0x02,0x04,0x08,0x10,0x20,0x40,0x80,0x1b,0x36,0x6c,0xd8,0xab,0x4d]


def _xtime(a):
    a <<= 1
    if a & 0x100:
        a = (a ^ 0x11b) & 0xFF
    return a


def _mul(a, b):
    r = 0
    while b:
        if b & 1:
            r ^= a
        a = _xtime(a)
        b >>= 1
    return r


def _expand_key(key):
    nk = len(key) // 4
    nr = nk + 6
    w = [list(key[4 * i:4 * i + 4]) for i in range(nk)]
    for i in range(nk, 4 * (nr + 1)):
        t = list(w[i - 1])
        if i % nk == 0:
            t = t[1:] + t[:1]
            t = [_SBOX[x] for x in t]
            t[0] ^= _RCON[i // nk - 1]
        elif nk > 6 and i % nk == 4:
            t = [_SBOX[x] for x in t]
        w.append([w[i - nk][j] ^ t[j] for j in range(4)])
    return w, nr


def _encrypt_block(block, w, nr):
    # 状态列主序: s[r][c] = block[4*c + r]
    s = [list(block[i::4]) for i in range(4)]
    # 初始 AddRoundKey
    for c in range(4):
        for r in range(4):
            s[r][c] ^= w[c][r]
    for rnd in range(1, nr + 1):
        for r in range(4):
            for c in range(4):
                s[r][c] = _SBOX[s[r][c]]
        for r in range(1, 4):
            s[r] = s[r][r:] + s[r][:r]        # 正向 ShiftRows: 左旋 r
        if rnd != nr:
            for c in range(4):
                a = [s[r][c] for r in range(4)]
                s[0][c] = _mul(a[0],2) ^ _mul(a[1],3) ^ a[2] ^ a[3]
                s[1][c] = a[0] ^ _mul(a[1],2) ^ _mul(a[2],3) ^ a[3]
                s[2][c] = a[0] ^ a[1] ^ _mul(a[2],2) ^ _mul(a[3],3)
                s[3][c] = _mul(a[0],3) ^ a[1] ^ a[2] ^ _mul(a[3],2)
        for c in range(4):
            for r in range(4):
                s[r][c] ^= w[4 * rnd + c][r]
    out = bytearray(16)
    for c in range(4):
        for r in range(4):
            out[4 * c + r] = s[r][c]
    return bytes(out)


def _decrypt_block(block, w, nr):
    s = [list(block[i::4]) for i in range(4)]
    for c in range(4):
        for r in range(4):
            s[r][c] ^= w[4 * nr + c][r]
    for rnd in range(nr - 1, -1, -1):
        for r in range(1, 4):
            s[r] = s[r][-r:] + s[r][:-r]
        for r in range(4):
            for c in range(4):
                s[r][c] = _INV_SBOX[s[r][c]]
        for c in range(4):
            for r in range(4):
                s[r][c] ^= w[4 * rnd + c][r]
        if rnd:
            for c in range(4):
                a = [s[r][c] for r in range(4)]
                s[0][c] = _mul(a[0],14) ^ _mul(a[1],11) ^ _mul(a[2],13) ^ _mul(a[3],9)
                s[1][c] = _mul(a[0],9)  ^ _mul(a[1],14) ^ _mul(a[2],11) ^ _mul(a[3],13)
                s[2][c] = _mul(a[0],13) ^ _mul(a[1],9)  ^ _mul(a[2],14) ^ _mul(a[3],11)
                s[3][c] = _mul(a[0],11) ^ _mul(a[1],13) ^ _mul(a[2],9) ^ _mul(a[3],14)
    out = bytearray(16)
    for c in range(4):
        for r in range(4):
            out[4 * c + r] = s[r][c]
    return bytes(out)


class _AESEngine(object):
    MODE_ECB = 1
    MODE_CBC = 2

    def __init__(self, key, mode, iv=None):
        if isinstance(key, str):
            key = key.encode('utf-8')
        self.mode = mode
        self.iv = iv or b'\x00' * 16
        if isinstance(self.iv, str):
            self.iv = self.iv.encode('utf-8')
        self.w, self.nr = _expand_key(key)

    def encrypt(self, data):
        if isinstance(data, str):
            data = data.encode('utf-8')
        if self.mode == _AESEngine.MODE_ECB:
            out = bytearray()
            for i in range(0, len(data), 16):
                out += _encrypt_block(data[i:i + 16], self.w, self.nr)
            return bytes(out)
        out = bytearray()
        prev = self.iv
        for i in range(0, len(data), 16):
            blk = bytes(a ^ b for a, b in zip(data[i:i + 16], prev))
            enc = _encrypt_block(blk, self.w, self.nr)
            out += enc
            prev = enc
        return bytes(out)

    def decrypt(self, data):
        if isinstance(data, str):
            data = data.encode('utf-8')
        if self.mode == _AESEngine.MODE_ECB:
            out = bytearray()
            for i in range(0, len(data), 16):
                out += _decrypt_block(data[i:i + 16], self.w, self.nr)
            return bytes(out)
        out = bytearray()
        prev = self.iv
        for i in range(0, len(data), 16):
            blk = data[i:i + 16]
            dec = _decrypt_block(blk, self.w, self.nr)
            out += bytes(a ^ b for a, b in zip(dec, prev))
            prev = blk
        return bytes(out)


class AES(object):
    """兼容 pycryptodome 的极简 AES。"""
    MODE_ECB = _AESEngine.MODE_ECB
    MODE_CBC = _AESEngine.MODE_CBC
    block_size = 16

    def __init__(self, key, mode, iv=None):
        self._e = _AESEngine(key, mode, iv)

    @classmethod
    def new(cls, key, mode, iv=None):
        return cls(key, mode, iv)

    def encrypt(self, data):
        return self._e.encrypt(data)

    def decrypt(self, data):
        return self._e.decrypt(data)
#<</SECTION>>

try:
    from Crypto.Cipher import AES as AES  # noqa: F811  有 pycryptodome 就用 C 实现（快 10 倍+）
except Exception:
    pass


def _aes_ecb_encrypt_hex(key, text):
    """AES-128-ECB + PKCS7 → 大写 HEX（CryptoJS encryptHex 等价）。"""
    raw = text.encode("utf-8") if isinstance(text, str) else text
    n = 16 - len(raw) % 16
    raw = raw + bytes([n]) * n
    ct = AES.new(key, AES.MODE_ECB).encrypt(raw)
    return ct.hex().upper()


def _aes_cbc_encrypt_b64(key, iv, raw):
    n = 16 - len(raw) % 16
    raw = raw + bytes([n]) * n
    ct = AES.new(key, AES.MODE_CBC, iv).encrypt(raw)
    import base64 as _b64
    return _b64.b64encode(iv + ct).decode()


def _aes_cbc_decrypt_b64(key, text):
    import base64 as _b64
    blob = _b64.b64decode(text.strip())
    pt = AES.new(key, AES.MODE_CBC, blob[:16]).decrypt(blob[16:])
    n = pt[-1]
    if 1 <= n <= 16 and pt[-n:] == bytes([n]) * n:
        pt = pt[:-n]
    return pt.decode("utf-8", "replace")


class FeijipanDrive:
    """小飞机网盘（feijipan.com）免登直链。

    协议（前端 https://share.feijipan.com/js/app.*.js 逆向）：
      encryptHex(s) = AES-128-ECB+PKCS7，key = b"dingHao-disk-app"（base64 ZGluZ0hhby1kaXNrLWFwcA==）
      列文件 POST /ws/recommend/list ；直链 GET /ws/file/redirect（302）
    ★ 服务端做请求头指纹校验：必须带齐浏览器头（sec-ch-ua / Sec-Fetch-* 等），否则「参数有误」。
    """
    SHARE_RE = re.compile(r"https?://share\.feijipan\.com/s/([A-Za-z0-9]+)")
    API = "https://api.feijipan.com/"
    KEY = b"dingHao-disk-app"

    _HEADERS = {
        "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                       "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"),
        "Accept": ("text/html,application/xhtml+xml,application/xml;q=0.9,"
                   "image/avif,image/webp,image/apng,*/*;q=0.8"),
        "Accept-Encoding": "gzip, deflate, br, zstd",
        "Accept-Language": "zh-CN,zh;q=0.9",
        "sec-ch-ua": '"Google Chrome";v="131", "Chromium";v="131", "Not_A Brand";v="24"',
        "sec-ch-ua-mobile": "?0",
        "sec-ch-ua-platform": '"Windows"',
        "Sec-Fetch-Dest": "document",
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Site": "same-site",
        "Sec-Fetch-User": "?1",
        "Upgrade-Insecure-Requests": "1",
    }

    def __init__(self):
        self._sess = requests.Session()
        self._sess.trust_env = False
        try:
            self._sess.headers.update(self._HEADERS)
        except Exception:
            pass

    @staticmethod
    def _uuid():
        import random as _r
        import string as _s
        alpha = _s.ascii_letters + _s.digits + "-_"
        return "".join(_r.choice(alpha) for _ in range(20))

    def _common(self, share_id, uuid_=None, code=None):
        import time as _t
        uuid_ = uuid_ or self._uuid()
        p = {"devType": 6, "devModel": "Chrome", "uuid": uuid_,
             "extra": 2, "timestamp": _aes_ecb_encrypt_hex(self.KEY, str(int(_t.time() * 1000)))}
        if share_id:
            p["shareId"] = share_id
        if code:
            p["code"] = code
        p["type"] = 0
        p["offset"] = 1
        p["limit"] = 110
        p["referer"] = ""
        return uuid_, p

    def list_videos(self, share_url, limit=0, code=None, timeout=20):
        """返回 [{'file_name','fid','size','link_id'}]"""
        m = self.SHARE_RE.search(share_url or "")
        if not m:
            return []
        share_id = m.group(1)
        try:
            uuid_, p = self._common(share_id, code=code)
            url = self.API + "ws/recommend/list?" + "&".join(
                "%s=%s" % (k, quote(str(v), safe="")) for k, v in p.items())
            h = dict(self._HEADERS)
            h["Referer"] = "https://share.feijipan.com/"
            h["Origin"] = "https://share.feijipan.com"
            h["appToken"] = ""
            r = self._sess.post(url, headers=h, timeout=timeout)
            data = r.json()
        except Exception:
            return []
        if not isinstance(data, dict) or str(data.get("status")) not in ("0", "None"):
            return []
        out = []
        for grp in (data.get("list") or []):
            for f in (grp.get("fileList") or []):
                out.append({"file_name": f.get("fileName") or f.get("fileId"),
                            "fid": f.get("fileId"), "size": f.get("fileSize"),
                            "link_id": share_id, "uuid": uuid_})
                if limit and len(out) >= limit:
                    return out
        return out

    def play(self, fid, link_id, uuid_=None, timeout=20):
        """取 302 直链 → {'parse':0,'url':..,'header':{..}}"""
        import time as _t
        uuid_ = uuid_ or self._uuid()
        ms = int(_t.time() * 1000)
        params = {
            "downloadId": _aes_ecb_encrypt_hex(self.KEY, "%s|" % fid),
            "enable": 1, "devType": 6, "uuid": uuid_,
            "timestamp": _aes_ecb_encrypt_hex(self.KEY, str(ms)),
            "auth": _aes_ecb_encrypt_hex(self.KEY, "%s|%s" % (fid, ms)),
            "shareId": link_id,
        }
        url = self.API + "ws/file/redirect?" + "&".join(
            "%s=%s" % (k, quote(str(v), safe="")) for k, v in params.items())
        h = dict(self._HEADERS)
        h["Referer"] = "https://share.feijipan.com/s/" + str(link_id)
        h["appToken"] = ""
        try:
            r = self._sess.get(url, headers=h, timeout=timeout, allow_redirects=False)
        except Exception:
            return {"parse": 0, "msg": "小飞机直链获取失败"}
        if r.status_code in (301, 302, 303, 307, 308):
            _h1 = getattr(r, "headers", {}) or {}
            loc = _h1.get("Location") or _h1.get("location") or ""
            if loc:
                return {"parse": 0, "url": loc, "header": {"User-Agent": self._HEADERS["User-Agent"]}}
        return {"parse": 0, "msg": "小飞机直链获取失败（分享可能已失效或需登录）"}



# ---- 蓝奏云 HTTP 层（urllib + cookiejar；实测 acw_sc__v2 挑战只有这样能过） ----
_LZ_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.39 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.39")
BROWSER_HEADERS = {
    "User-Agent": _LZ_UA,
    "Accept": ("text/html,application/xhtml+xml,application/xml;q=0.9,"
               "image/avif,image/webp,*/*;q=0.8"),
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "same-origin",
    "Sec-Fetch-User": "?1",
    "Upgrade-Insecure-Requests": "1",
}

_LZ_ACW_BOX = [6, 28, 34, 31, 33, 18, 30, 23, 9, 8, 19, 38, 17, 24, 0, 5, 32, 21, 10, 22,
            25, 14, 15, 3, 16, 27, 13, 35, 2, 29, 11, 26, 4, 36, 1, 39, 37, 7, 20, 12]
_LZ_ACW_MASK = "3000176000856006061501533003690027800375"


# ------------------------------------------------------------------ HTTP
class _LzNoRedirect(__import__("urllib.request", fromlist=["x"]).HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


import http.cookiejar as _hcj
_LZ_JAR = _hcj.CookieJar()


def _lz_mk_opener(follow=True):
    import urllib.request
    ctx = __import__("ssl").create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = __import__("ssl").CERT_NONE
    ops = [urllib.request.HTTPSHandler(context=ctx),
           urllib.request.HTTPCookieProcessor(_LZ_JAR)]
    if not follow:
        ops.append(_LzNoRedirect)
    return urllib.request.build_opener(*ops)


_LZ_OPENER = _lz_mk_opener(True)
_LZ_OPENER_NR = _lz_mk_opener(False)


def _lz_req(url, headers=None, data=None, follow=True, timeout=20):
    import urllib.request, urllib.parse, urllib.error
    h = dict(BROWSER_HEADERS)
    if headers:
        h.update(headers)
    body = None
    if isinstance(data, dict):
        body = urllib.parse.urlencode(data).encode()
        h["Content-Type"] = "application/x-www-form-urlencoded"
    elif isinstance(data, str):
        body = data.encode()
    req = urllib.request.Request(url, headers=h, data=body,
                                 method="POST" if body is not None else "GET")
    op = _LZ_OPENER if follow else _LZ_OPENER_NR
    try:
        r = op.open(req, timeout=timeout)
        st = r.status
        hh = {k.lower(): v for k, v in r.headers.items()}
        bb = r.read()
    except urllib.error.HTTPError as e:
        st = e.code
        hh = {k.lower(): v for k, v in e.headers.items()}
        bb = e.read()
    except Exception as e:
        return -1, {}, ("%s: %s" % (type(e).__name__, e)).encode()
    if bb[:2] == b"\x1f\x8b":
        import zlib
        try:
            bb = zlib.decompressobj(31).decompress(bb)
        except Exception:
            pass
    return st, hh, bb


# ------------------------------------------------------------------ acw_sc__v2
def _lz_acw(arg1):
    """arg1 -> acw_sc__v2 cookie 值（AList drivers/lanzou/help.go 同款）。"""
    box = bytearray(len(arg1))
    for i, j in enumerate(_LZ_ACW_BOX):
        if len(box) > j:
            box[j] = ord(arg1[i])
    h1 = box.decode("latin-1")
    out = []
    for i in range(0, min(len(h1), len(_LZ_ACW_MASK)) - 1, 2):
        try:
            v1 = int(h1[i:i + 2], 16)
            v2 = int(_LZ_ACW_MASK[i:i + 2], 16)
        except ValueError:
            break
        out.append("%02x" % (v1 ^ v2))
    return "".join(out)


def _lz_get_html(url, referer=None, timeout=20):
    """GET 页面，自动处理 acw_sc__v2 挑战。"""
    hdr = {}
    if referer:
        hdr["Referer"] = referer
    st, h, b = _lz_req(url, hdr, follow=True, timeout=timeout)
    t = b.decode("utf-8", "replace")
    for _ in range(8):
        m = re.search(r"arg1='([0-9A-Z]+)'", t)
        if not m:
            break
        val = _lz_acw(m.group(1))
        import http.cookiejar
        dom = url.split("/")[2]
        ck = http.cookiejar.Cookie(version=0, name="acw_sc__v2", value=val,
                                   port=None, port_specified=False,
                                   domain=dom, domain_specified=True,
                                   domain_initial_dot=False, path="/",
                                   path_specified=True, secure=False,
                                   expires=None, discard=False, comment=None,
                                   comment_url=None, rest={"HttpOnly": None},
                                   rfc2109=False)
        _LZ_JAR.set_cookie(ck)
        st, h, b = _lz_req(url, hdr, follow=True, timeout=timeout)
        t = b.decode("utf-8", "replace")
    return st, h, t


# ------------------------------------------------------------------ 工具
def _lz_split_share(url):
    """'https://www.lanzoux.com/b60586' → ('https://www.lanzoux.com', 'b60586')"""
    url = (url or "").strip()
    m = re.match(r"^(https?://[^/]+)/(.*)$", url)
    if not m:
        raise ValueError("不是蓝奏云链接: %s" % url)
    host = m.group(1)
    path = m.group(2).split("?", 1)[0].split("#", 1)[0].strip("/")
    return host, path


def _lz_first(t, pat, default=None):
    m = re.search(pat, t)
    return m.group(1) if m else default


def _lz_list_files(share_url, pwd=None, timeout=20):
    """返回 (ok, info)。info['files'] = [{id,name,size,time,icon}]"""
    host, sid = _lz_split_share(share_url)
    root = host + "/"
    st, h, t = _lz_get_html(host + "/" + sid, referer=root, timeout=timeout)
    info = {"host": host, "share_id": sid, "http": st, "files": [], "need_pwd": False}
    if "取消分享" in t or "来晚啦" in t:
        info["err"] = "分享已失效"
        return False, info

    # --- 需要提取码的页面 ---
    if "filemoreajax.php" in t or "pwdload" in t or "passwddiv" in t:
        # ★ 新版页面的变量名是【每次请求随机生成】的（ibb1xv/_h9dzo、ibb2pn/_h9erg…），
        #   不能写死变量名：先抓所有 var 定义表，再从 ajax data 里定位 't'/'k' 引用的变量名
        vardefs = dict(re.findall(r"var\s+(\w+)\s*=\s*'([^']*)'", t))
        fid = _lz_first(t, r"file=(\d+)")
        uid = _lz_first(t, r"'uid'\s*:\s*'([^']*)'")
        puid = _lz_first(t, r"'puid'\s*:\s*'([^']*)'")
        tvar = _lz_first(t, r"'t'\s*:\s*(\w+)")
        kvar = _lz_first(t, r"'k'\s*:\s*(\w+)")
        ts = vardefs.get(tvar or "", "")
        k = vardefs.get(kvar or "", "")
        name = _lz_first(t, r"var\s+in7q1h\s*=\s*'([^']*)'")
        if not fid:
            info["err"] = "解析提取码页失败（fid 未找到）"
            return False, info
        if pwd is None:
            info["need_pwd"] = True
            info["err"] = "需要提取码"
            info["fname"] = name
            return False, info
        data = {"lx": 2, "fid": fid, "uid": uid or "", "puid": puid or "",
                "pg": 1, "rep": 0, "t": ts or "", "k": k or "",
                "up": 1, "ls": 1, "pwd": pwd}
        st2, h2, b2 = _lz_req("%s/filemoreajax.php?file=%s" % (host, fid),
                           {"Referer": host + "/" + sid, "Origin": host,
                            "X-Requested-With": "XMLHttpRequest",
                            "Accept": "application/json, text/javascript, */*; q=0.01"},
                           data=data, timeout=timeout)
        try:
            j = json.loads(b2.decode("utf-8", "replace"))
        except Exception:
            info["err"] = "filemoreajax 返回非 JSON: %s" % b2[:160].decode("utf-8", "replace")
            return False, info
        info["zt"] = j.get("zt")
        if str(j.get("zt")) == "3":
            info["err"] = "提取码不正确"
            return False, info
        if str(j.get("zt")) not in ("1", "6"):
            info["err"] = "filemoreajax zt=%s info=%s" % (j.get("zt"), j.get("info"))
            return False, info
        files = []
        for it in (j.get("text") or []):
            files.append({"id": it.get("id"), "name": it.get("name_all"),
                          "size": it.get("size"), "time": it.get("time"),
                          "icon": it.get("icon")})
        if not files:
            info["err"] = "没有文件"
            return False, info
        info["files"] = files
        return True, info

    # --- 无提取码：分享页即文件页 ---
    if "<iframe" in t:
        ttl = _lz_first(t, r"<title>(.*?)</title>", "") or ""
        size = _lz_first(t, r"大小\W*([0-9.]+\s*[BKMG]+)", "")
        info["files"] = [{"id": sid, "name": ttl.replace(" - 蓝奏云", "").strip(),
                          "size": size, "time": "", "icon": ""}]
        return True, info

    # --- 文件夹分享 ---
    subs = re.findall(r'(?:folderlink|mbxfolder).+?href="/([^"]+)"', t)
    if subs:
        info["folder"] = True
        info["subs"] = subs
        return True, info

    info["err"] = "未识别的页面结构（len=%d）" % len(t)
    return False, info


def _lz_file_url(host, file_id, timeout=20):
    """取单个文件的下载直链。返回 (ok, dict)。"""
    st, h, t = _lz_get_html("%s/%s" % (host, file_id), referer=host + "/", timeout=timeout)
    m = re.search(r'<iframe[^>]*src="([^"]+)"', t)
    if not m:
        return False, {"err": "文件页没有 iframe", "http": st}
    src = m.group(1)
    st2, h2, t2 = _lz_get_html(host + src, referer="%s/%s" % (host, file_id), timeout=timeout)
    ajaxdata = _lz_first(t2, r"var\s+ajaxdata\s*=\s*'([^']*)'")
    wp_sign = _lz_first(t2, r"var\s+wp_sign\s*=\s*'([^']*)'")
    kdns = _lz_first(t2, r"var\s+kdns\s*=\s*(\d+)", "0")
    d1 = _lz_first(t2, r"var\s+domain1\s*=\s*'([^']*)'")
    d2 = _lz_first(t2, r"var\s+domain2\s*=\s*'([^']*)'")
    if not ajaxdata or not wp_sign:
        return False, {"err": "iframe 页参数缺失", "head": t2[:200]}
    # 新版 iframe 页不再给 domain1/domain2，直接 POST 同源 /ajaxfiles.php?file=xxx
    if not d1 and not d2:
        mx = re.search(r"url\s*:\s*'(/ajaxfiles\.php\?file=\d+)'", t2)
        if mx:
            d1 = host + mx.group(1)
    last_err = None
    for dom_ajax in [x for x in (d1, d2) if x]:
        data = {"action": "downprocess", "websignkey": ajaxdata, "signs": ajaxdata,
                "sign": wp_sign, "websign": "", "kd": kdns, "ves": 1}
        st3, h3, b3 = _lz_req(dom_ajax, {"Referer": "%s/%s" % (host, file_id),
                                       "Origin": host,
                                       "X-Requested-With": "XMLHttpRequest",
                                       "Accept": "application/json, text/javascript, */*; q=0.01"},
                           data=data, timeout=timeout)
        try:
            j = json.loads(b3.decode("utf-8", "replace"))
        except Exception:
            last_err = b3[:160].decode("utf-8", "replace")
            continue
        if str(j.get("zt")) != "1":
            last_err = json.dumps(j, ensure_ascii=False)[:200]
            continue
        dom = j.get("dom") or ""
        url = j.get("url") or ""
        dl = "%s/file/%s" % (dom.rstrip("/"), url.lstrip("/"))
        # 取真实直链（可能先返回 acw_sc__v2 挑战页，需要带 cookie 重试）
        dl_headers = {"Referer": "%s/%s" % (host, file_id),
                      "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"}
        st4, h4, b4 = _lz_req(dl, dl_headers, follow=False, timeout=timeout)
        for _ in range(8):
            m = re.search(r"arg1='([0-9A-Z]+)'", b4.decode("utf-8", "replace"))
            if not m:
                break
            val = _lz_acw(m.group(1))
            import http.cookiejar
            dhost = dl.split("/")[2]
            ck = http.cookiejar.Cookie(version=0, name="acw_sc__v2", value=val,
                                       port=None, port_specified=False,
                                       domain=dhost, domain_specified=True,
                                       domain_initial_dot=False, path="/",
                                       path_specified=True, secure=False,
                                       expires=None, discard=False, comment=None,
                                       comment_url=None, rest={"HttpOnly": None},
                                       rfc2109=False)
            _LZ_JAR.set_cookie(ck)
            st4, h4, b4 = _lz_req(dl, dl_headers, follow=False, timeout=timeout)
        loc = h4.get("location", "")
        if loc:
            return True, {"url": loc, "http": st4}
        t4 = b4.decode("utf-8", "replace")
        # “网络异常需验证”拦截页：POST {base}ajax.php(file, el, sign) → {zt:1, url: 真实直链}
        if "down_r" in t4 and "ajax.php" in t4:
            mf = re.search(r"'file'\s*:\s*'([^']+)'", t4)
            msig = re.search(r"'sign'\s*:\s*'([^']+)'", t4)
            mel = re.search(r"down_r\((\d+)\)", t4)
            if mf and msig:
                aurl = dl.split("?")[0].rstrip("/") + "/ajax.php"
                st5, h5, b5 = _lz_req(aurl, {"Referer": dl,
                                             "X-Requested-With": "XMLHttpRequest"},
                                      data={"file": mf.group(1),
                                            "el": mel.group(1) if mel else "2",
                                            "sign": msig.group(1)}, timeout=timeout)
                try:
                    j3 = json.loads(b5.decode("utf-8", "replace"))
                except Exception:
                    j3 = {}
                if str(j3.get("zt")) == "1" and j3.get("url"):
                    return True, {"url": j3["url"], "http": st5}
                last_err = "验证页 ajax 失败: %s" % b5[:160].decode("utf-8", "replace")
                continue
        # 触发验证
        try:
            j2 = json.loads(t4)
        except Exception:
            j2 = {}
        if isinstance(j2, dict) and j2.get("url"):
            return True, {"url": j2["url"], "http": st4}
        last_err = "download page http=%s body=%s" % (st4, b4[:160].decode("utf-8", "replace"))
    return False, {"err": last_err or "全部域名失败"}


class LanzouDrive:
    """蓝奏云（lanzou*.com）免登直链。

    协议（分享页前端 JS 实测）：
      提取码页 → POST /filemoreajax.php?file={fid}（form lx,fid,uid,puid,pg,rep,t,k,up,ls,pwd）
                → {zt:"1", text:[{id,name_all,size,...}]}
      文件页 → <iframe src="/fn?..."> → POST {domain1|domain2}（action=downprocess）
                → {dom,url} → GET {dom}/file/{url}（先遇 acw_sc__v2 挑战，需重试多次）
    ★ acw_sc__v2：arg1 → box 重排 → 与 "3000176000856006061501533003690027800375" 逐字节 XOR
    """
    SHARE_RE = re.compile(r"https?://([a-z0-9.\-]*lanzou[a-z]*\.(?:com|net|org|cn))/([^/\s\"'<>]+)")

    def __init__(self):
        self._sess = requests.Session()
        self._sess.trust_env = False

    def list_videos(self, share_url, limit=0, code=None, timeout=20):
        """列分享内文件 → [{'file_name','fid','size','host','share_id'}]
        ★ 提取码：优先用 code 参数；没有就从链接的 ?pwd= 里取
          （蓝奏的带码分享在搜索结果里就是 ?pwd=xxx 形式，不取就永远列不出文件）"""
        if not code:
            m = re.search(r"[?&]pwd=([A-Za-z0-9]+)", share_url or "")
            if m:
                code = m.group(1)
        ok, info = _lz_list_files(share_url, pwd=code, timeout=timeout)
        if not ok:
            return []
        out = []
        for f in (info.get("files") or []):
            out.append({"file_name": f.get("name"), "fid": f.get("id"),
                        "size": f.get("size"), "host": info.get("host"),
                        "share_id": info.get("share_id")})
            if limit and len(out) >= limit:
                break
        return out

    def play(self, fid, host, share_id=None, timeout=20):
        """fid=蓝奏文件 id；返回 {'parse':0,'url':..}"""
        ok, u = _lz_file_url(host, fid, timeout=timeout)
        if ok and u.get("url"):
            return {"parse": 0, "url": u["url"]}
        return {"parse": 0, "msg": u.get("err") or "蓝奏直链获取失败"}


class YidongDrive:
    """移动云盘（139 / 和彩云）免登直链。

    协议（yun.139.com/shareweb 前端 + 实测）：
      base https://share-kd-njs.yun.139.com/yun-share
      请求/响应 = AES-128-CBC + base64，key=b"PVGDwmcvfs1uV3d1"，随机 IV 前置
      POST /richlifeApp/devapp/IOutLink/getOutLinkGeneral          分享元信息
      POST /richlifeApp/devapp/IOutLink/getOutLinkInfoV6          列目录（pCaID 递归）
      POST /richlifeApp/devapp/IOutLink/getContentInfoFromOutLink 文件信息 + 播放直链
    ★ account 传空串即可，完全匿名（不需要 Authorization / Cookie）
    ★ 直链是 contentInfo.presentURL（HLS m3u8），带时效 sign，须播放时现取
    """
    SHARE_RE = re.compile(r"yun\.139\.com/shareweb/#?/?w?/i/([A-Za-z0-9]+)")
    BASE = "https://share-kd-njs.yun.139.com/yun-share"
    KEY = b"PVGDwmcvfs1uV3d1"
    _HEADERS = {
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64; rv:140.0) Gecko/20100101 Firefox/140.0",
        "Accept": "application/json, text/plain, */*",
        "Content-Type": "application/json;charset=UTF-8",
        "X-Deviceinfo": ("||9|12.27.0|firefox|140.0|12b780037221ab547c682223327dc9cd"
                         "||linux unknow|1920X526|zh-CN|||"),
        "hcy-cool-flag": "1", "CMS-DEVICE": "default", "x-m4c-caller": "PC",
        "X-Yun-Api-Version": "v1",
        "Origin": "https://yun.139.com", "Referer": "https://yun.139.com/",
    }

    def __init__(self):
        self._sess = requests.Session()
        self._sess.trust_env = False

    def _post(self, path, payload, timeout=25):
        import os as _os
        import json as _json
        raw = _json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        iv = _os.urandom(16)
        body = _aes_cbc_encrypt_b64(self.KEY, iv, raw).encode()
        last = None
        for _ in range(3):
            try:
                r = self._sess.post(self.BASE + path, data=body, headers=self._HEADERS, timeout=timeout)
                txt = getattr(r, "text", "") or ""
                try:
                    return True, _json.loads(_aes_cbc_decrypt_b64(self.KEY, txt))
                except Exception:
                    return False, {"raw": txt[:200]}
            except Exception as e:
                last = e
        return False, {"raw": "%s: %s" % (type(last).__name__, last)}

    def _general(self, link_id):
        return self._post("/richlifeApp/devapp/IOutLink/getOutLinkGeneral",
                           {"getOutLinkGeneralReq": {"linkID": link_id, "account": "", "pCaID": "root"}})

    def _list(self, link_id, p_ca_id="", timeout=25, passwd=""):
        req = {"account": "", "linkID": link_id, "pCaID": p_ca_id or "root"}
        if passwd:                      # 带提取码的分享：passwd 字段传码（实测字段名就是 passwd）
            req["passwd"] = passwd
        return self._post("/richlifeApp/devapp/IOutLink/getOutLinkInfoV6",
                           {"getOutLinkInfoReq": req}, timeout=timeout)

    def _content(self, link_id, content_id, timeout=25):
        return self._post("/richlifeApp/devapp/IOutLink/getContentInfoFromOutLink",
                           {"getContentInfoFromOutLinkReq": {"account": "", "linkID": link_id,
                                                             "contentId": content_id}}, timeout=timeout)

    @staticmethod
    def _ok(d):
        return isinstance(d, dict) and str(d.get("resultCode")) == "0"

    def list_videos(self, share_url, limit=0, code=None, depth=4, timeout=25):
        """递归下钻列文件（分享常是多层目录）→ [{'file_name','fid','size','link_id'}]
        ★ depth 默认 3 层、每层最多下钻 4 个目录（分享常见 4 层深）：
          全量下钻要 25+ 次请求 ≈ 30s，详情页会卡死；受限后 9 次请求 ≈ 3s。"""
        m = self.SHARE_RE.search(share_url or "")
        if not m:
            return []
        if not code:
            mp = re.search(r"[?&]pwd=([A-Za-z0-9]+)", share_url or "")
            if mp:
                code = mp.group(1)
        link_id = m.group(1)
        out, files, frontier = [], [], [""]
        for _ in range(max(1, depth)):           # 最多下钻 depth 层
            nxt = []
            for pid in frontier:
                ok, d = self._list(link_id, pid, timeout=timeout, passwd=code or "")
                if not ok or not self._ok(d):
                    continue
                data = d.get("data") or {}
                for c in (data.get("caLst") or []):
                    out.append(c)
                for f in (data.get("coLst") or []):
                    files.append(f)
                if limit and len(files) >= limit:
                    break
                nxt += [c.get("caID") for c in (data.get("caLst") or [])[:3] if c.get("caID")]
            if limit and len(files) >= limit:
                break
            if not nxt:
                break
            frontier = nxt[:8]
        res = []
        for f in files:
            res.append({"file_name": f.get("coName") or f.get("coID"),
                        "fid": f.get("coID"), "size": f.get("coSize"),
                        "link_id": link_id, "suffix": f.get("coSuffix")})
            if limit and len(res) >= limit:
                break
        return res

    def _force_hq(self, url, timeout=15):
        """presentURL 是多码率 HLS 主清单，播放器默认选最低码率(854x360/480)。
        抓主清单锁定最高分辨率子清单（移动4K 同款修复，强制最高画质）。"""
        u = str(url or "")
        if ".m3u8" not in u:
            return u
        try:
            r = self._sess.get(u, headers={"User-Agent": self._HEADERS["User-Agent"],
                                           "Referer": "https://yun.139.com/"}, timeout=timeout)
            txt = r.text or ""
        except Exception:
            return u
        if "#EXT-X-STREAM-INF" not in txt:
            return u                       # 不是主清单，直接播
        best, best_area = None, -1
        lines = [l.strip() for l in txt.splitlines() if l.strip()]
        for i, l in enumerate(lines):
            if l.startswith("#EXT-X-STREAM-INF"):
                mres = re.search(r"RESOLUTION=(\d+)x(\d+)", l)
                if i + 1 < len(lines) and not lines[i + 1].startswith("#"):
                    w = int(mres.group(1)) if mres else 0
                    h = int(mres.group(2)) if mres else 0
                    if w * h > best_area:
                        best_area, best = w * h, lines[i + 1]
        if not best:
            return u
        from urllib.parse import urljoin
        child = urljoin(u, best)
        if "?" not in best and "?" in u:   # 子清单相对路径不带 query 时带上主清单时效 sign
            child += "?" + u.split("?", 1)[1]
        return child

    def play(self, fid, link_id, code=None, timeout=25):
        """取 m3u8 播放直链（presentURL），强制最高画质子清单"""
        ok, d = self._content(link_id, fid, timeout=timeout)
        if not ok or not self._ok(d):
            return {"parse": 0, "msg": "移动云盘直链获取失败（分享可能已失效）"}
        ci = (d.get("data") or {}).get("contentInfo") or {}
        url = ci.get("presentHURL") or ci.get("presentURL") or ci.get("presentLURL")
        if not url:
            return {"parse": 0, "msg": "移动云盘未返回播放地址（可能非视频或需登录）"}
        url = self._force_hq(url)
        return {"parse": 0, "url": url, "header": {"User-Agent": self._HEADERS["User-Agent"]}}


# ===================== 新增段结束 =====================


# ---------------------------------------------------------------------------
# 站点配置（18 站，镜像来自 jar 配置）
# ---------------------------------------------------------------------------
SITES = [
        # ===== 新增：pomo.mom 4K原盘站（Emlog；详情页明文网盘链接，只收网盘不收磁力） =====
    {"id": "pomo", "name": "pomo", "type": "pomo", "site": ["https://pomo.mom"]},
{"id": "玩偶",  "name": "玩偶", "type": "wogg",
     "site": ["https://www.wogg.net", "https://wogg.xxooo.cf", "https://woggpan.xxooo.cf"]},
    {"id": "木偶",  "name": "木偶", "type": "webshare",
     "site": ["https://123.666291.xyz", "https://666.666291.xyz",
              "https://www.muou.site", "https://www.muou.asia"]},
    {"id": "多多",  "name": "多多", "type": "webshare",
     "site": ["https://tv.yydsys.top", "https://tv.yydsys.cc", "https://tv.214521.xyz"]},
    {"id": "欧歌",  "name": "欧歌", "type": "webshare",
     "site": ["https://woog.nxog.eu.org", "https://woog.nxog.fun", "https://woog.430520.xyz"]},
    {"id": "二小",  "name": "二小", "type": "webshare",
     "site": ["https://www.2xiaopan.top", "https://2xiaopan.top",
              "https://www.erxiaozhan.top", "https://www.2xiaozhan.top", "https://wexwp.cc"]},
    {"id": "虎斑",  "name": "虎斑", "type": "webshare", "site": ["http://38.76.197.172:16969"]},
    {"id": "快映",  "name": "快映", "type": "webshare", "site": ["http://38.76.197.172:12521"]},
    {"id": "花卷",  "name": "花卷", "type": "webshare", "site": ["https://www.hjzhencai.top"]},
    {"id": "卡卡",  "name": "卡卡", "type": "kkpan", "site": ["https://www.kkpans.com"]},
    {"id": "即刻",  "name": "即刻", "type": "jike", "site": ["https://api.uuuka.com"]},
    {"id": "指南",  "name": "指南", "type": "zhinan", "site": ["https://4kxc.com"]},
    {"id": "双星",  "name": "双星", "type": "shuangxing", "site": ["https://1.star2.cn"]},
    {"id": "爱盼",  "name": "爱盼", "type": "aipan", "site": ["https://www.aipan.me"]},
    {"id": "觅盘",  "name": "觅盘", "type": "mipan", "site": ["https://www.mipan.so"]},
    {"id": "趣盘",  "name": "趣盘", "type": "qupan", "site": ["https://b.funletu.com"]},
    {"id": "盘搜",  "name": "盘搜", "type": "pansou", "site": ["https://pansou.noisework.cn"]},
    {"id": "盘搜2", "name": "盘搜2", "type": "pansou", "site": ["https://so.252035.xyz"]},
    {"id": "盘搜3", "name": "盘搜3", "type": "pansou", "site": ["https://pan.ailinux.de"]},
    {"id": "大盘搜", "name": "大盘搜", "type": "dapanso", "site": ["https://dapanso.com"]},
    # ===== 新增：蓝奏/小飞机/移动云盘 链接聚合搜索站（2026-11 实测可访问） =====
    {"id": "皮搜",  "name": "皮搜", "type": "psou", "site": ["https://psou.cc"]},
    {"id": "小云搜", "name": "小云搜", "type": "yunso", "site": ["https://www.yunso.net"]},
    {"id": "花园", "name": "花园", "type": "gardenmix",
     "site": ["https://api.animes.garden"],
     "dmhy_site": ["https://dmhy.fanacg.com", "https://share.dmhy.org"],
     "timeout": 12, "retry": 1,
     "cats": [{"n": "全部", "v": "all"}, {"n": "动画", "v": "g:动画"},
              {"n": "剧场版", "v": "g:剧场版"}, {"n": "剧集", "v": "g:剧集"},
              {"n": "综艺", "v": "g:综艺"}, {"n": "音乐", "v": "g:音乐"},
              {"n": "漫画", "v": "g:漫画"}, {"n": "游戏", "v": "g:游戏"},
              {"n": "特摄", "v": "g:特摄"},
              {"n": "动漫·动画", "v": "d:2"}, {"n": "动漫·漫画", "v": "d:3"},
              {"n": "动漫·音乐", "v": "d:4"}, {"n": "动漫·日剧", "v": "d:6"}]},
]

FILTERS_WEBSHARE = {
    "cateId": [{"n": "电影", "v": "1"}, {"n": "剧集", "v": "2"}, {"n": "综艺", "v": "3"},
               {"n": "动漫", "v": "4"}, {"n": "纪录片", "v": "5"}, {"n": "短剧", "v": "26"}],
    "class": [{"n": "全部", "v": ""}, {"n": "Netflix", "v": "Netflix"},
              {"n": "惊悚", "v": "惊悚"}, {"n": "悬疑", "v": "悬疑"}, {"n": "剧情", "v": "剧情"},
              {"n": "灾难", "v": "灾难"}, {"n": "冒险", "v": "冒险"}, {"n": "动作", "v": "动作"},
              {"n": "科幻", "v": "科幻"}, {"n": "喜剧", "v": "喜剧"}, {"n": "爱情", "v": "爱情"},
              {"n": "奇幻", "v": "奇幻"}, {"n": "恐怖", "v": "恐怖"}, {"n": "战争", "v": "战争"},
              {"n": "犯罪", "v": "犯罪"}, {"n": "动画", "v": "动画"}, {"n": "古装", "v": "古装"},
              {"n": "武侠", "v": "武侠"}, {"n": "权谋", "v": "权谋"}, {"n": "家庭", "v": "家庭"},
              {"n": "历史", "v": "历史"}, {"n": "传记", "v": "传记"}, {"n": "警匪", "v": "警匪"},
              {"n": "江湖", "v": "江湖"}, {"n": "职场", "v": "职场"}, {"n": "音乐", "v": "音乐"},
              {"n": "歌舞", "v": "歌舞"}, {"n": "运动", "v": "运动"}, {"n": "励志", "v": "励志"},
              {"n": "同xing", "v": "同xing"}, {"n": "换身", "v": "换身"}],
    "area": [{"n": "全部", "v": ""}, {"n": "大陆", "v": "大陆"}, {"n": "香港", "v": "香港"},
             {"n": "台湾", "v": "台湾"}, {"n": "美国", "v": "美国"}, {"n": "韩国", "v": "韩国"},
             {"n": "日本", "v": "日本"}, {"n": "英国", "v": "英国"}, {"n": "泰国", "v": "泰国"},
             {"n": "法国", "v": "法国"}, {"n": "印度", "v": "印度"}, {"n": "西班牙", "v": "西班牙"},
             {"n": "俄罗斯", "v": "俄罗斯"}, {"n": "加拿大", "v": "加拿大"},
             {"n": "澳大利亚", "v": "澳大利亚"}, {"n": "意大利", "v": "意大利"},
             {"n": "德国", "v": "德国"}, {"n": "其他", "v": "其他"}],
    "year": [{"n": "全部", "v": ""}] + [{"n": str(y), "v": str(y)} for y in range(2026, 1999, -1)],
    "by": [{"n": "最新", "v": "time"}, {"n": "最热", "v": "hits"}, {"n": "高分好评", "v": "score"}],
}

FILTERS_WOGG = {
    "cateId": [{"n": "电影", "v": "1"}, {"n": "剧集", "v": "2"},
               {"n": "综艺", "v": "3"}, {"n": "动漫", "v": "4"},
               {"n": "纪录片", "v": "5"}, {"n": "短剧", "v": "26"}],
    "class": [{"n": "全部", "v": ""}, {"n": "动作", "v": "动作"}, {"n": "喜剧", "v": "喜剧"},
              {"n": "爱情", "v": "爱情"}, {"n": "科幻", "v": "科幻"}, {"n": "恐怖", "v": "恐怖"},
              {"n": "剧情", "v": "剧情"}, {"n": "战争", "v": "战争"}, {"n": "警匪", "v": "警匪"},
              {"n": "犯罪", "v": "犯罪"}, {"n": "动画", "v": "动画"}, {"n": "奇幻", "v": "奇幻"},
              {"n": "武侠", "v": "武侠"}, {"n": "冒险", "v": "冒险"}, {"n": "枪战", "v": "枪战"},
              {"n": "悬疑", "v": "悬疑"}, {"n": "惊悚", "v": "惊悚"}, {"n": "经典", "v": "经典"},
              {"n": "青春", "v": "青春"}, {"n": "文艺", "v": "文艺"}, {"n": "古装", "v": "古装"},
              {"n": "历史", "v": "历史"}, {"n": "运动", "v": "运动"}, {"n": "纪录片", "v": "纪录片"}],
    "area": [{"n": "全部", "v": ""}, {"n": "大陆", "v": "大陆"}, {"n": "香港", "v": "香港"},
             {"n": "台湾", "v": "台湾"}, {"n": "美国", "v": "美国"}, {"n": "法国", "v": "法国"},
             {"n": "英国", "v": "英国"}, {"n": "日本", "v": "日本"}, {"n": "韩国", "v": "韩国"},
             {"n": "德国", "v": "德国"}, {"n": "泰国", "v": "泰国"}, {"n": "印度", "v": "印度"},
             {"n": "意大利", "v": "意大利"}, {"n": "西班牙", "v": "西班牙"},
             {"n": "加拿大", "v": "加拿大"}, {"n": "其他", "v": "其他"}],
    "year": [{"n": "全部", "v": ""}] + [{"n": str(y), "v": str(y)} for y in range(2026, 1999, -1)],
    "by": [{"n": "最新", "v": "time"}, {"n": "最热", "v": "hits"}, {"n": "高分好评", "v": "score"}],
}


# ---------------------------------------------------------------------------
# 各站点适配器（输入 site 配置 + session，输出统一结构）
# ---------------------------------------------------------------------------
def _abs(base, href):
    if not href:
        return ""
    if href.startswith("//"):
        return "https:" + href
    if href.startswith("/"):
        return base + href
    if href.startswith("http"):
        return href
    return base + "/" + href


PLAY2DETAIL_RE = re.compile(r"/(?:index\.php/)?vod/play/id/(\d+)[^\"']*")


def _to_detail_url(url):
    """苹果CMS 播放页链接 → 详情页链接"""
    m = PLAY2DETAIL_RE.search(url or "")
    if not m:
        return url
    base = url.split("/index.php")[0].split("/vod/")[0]
    return f"{base}/index.php/vod/detail/id/{m.group(1)}.html"


def _extract_pans(text):
    """从任意 HTML/JSON 文本里提取网盘链接 → {pan名: [url,...]}"""
    found = {}
    for name, rx in PAN_RES:
        for m in rx.finditer(text or ""):
            u = m.group(0).rstrip("\\\"'.,;)")
            if u not in found.setdefault(name, []):
                found[name].append(u)
    return found


# ----- 苹果CMS 模板（webshare / wogg） -----
# ---------------------------------------------------------------------------
# pomo.mom（4K原盘免费下载，Emlog 程序）
# 列表：分类 /{slug}（分页 /{slug}/page/N）、搜索 /?keyword=kw（分页 &page=N）
# 详情：HTML 明文直出网盘链接（data-url="..."），磁力也在其中——按需求【只收网盘，丢弃磁力】
# ---------------------------------------------------------------------------
_POMO_PINNED = {"3684", "4200"}   # 全站置顶推荐（龙餐馆/奥德赛），每个页面都出现，剔除防噪音


def _pomo_parse_list(html):
    """列表页：电影卡片（标题在 img alt 里、海报在 img src 里）→ vod 列表"""
    vods, seen = [], set()
    cards = re.split(r'(?=<a href="https?://pomo\.mom/\d+"[^>]*class="block)', html or "")
    for c in cards[1:]:
        m = re.search(r'href="https?://pomo\.mom/(\d+)"', c)
        if not m:
            continue
        vid = m.group(1)
        ma = re.search(r'alt="([^"]{1,100})"', c)
        mi = re.search(r'<img[^>]+src="(https?://[^"]+)"', c)
        name = (ma.group(1) if ma else "").strip()
        if not name or vid in seen or vid in _POMO_PINNED:
            continue
        seen.add(vid)
        vods.append({"vod_id": "https://pomo.mom/%s" % vid, "vod_name": name,
                     "vod_pic": mi.group(1) if mi else "", "vod_remarks": "4K原盘"})
    return vods


def pomo_category(site, tid, pg, extend):
    base = site["url"].rstrip("/")
    slug = str(tid).strip("/")
    p = int(pg or 1)
    if not slug or slug == "pomo":
        url = base + ("/page/%d" % p if p > 1 else "/")
    else:
        url = "%s/%s" % (base, slug) + ("/page/%d" % p if p > 1 else "")
    return _pomo_parse_list(http_get(site["session"], url, timeout=10))


def pomo_search(site, key, pg):
    base = site["url"].rstrip("/")
    p = int(pg or 1)
    url = "%s/?keyword=%s" % (base, quote(key)) + ("&page=%d" % p if p > 1 else "")
    return _pomo_parse_list(http_get(site["session"], url, timeout=10))


def pomo_detail(site, url):
    """详情页 → (pans, title, pic, content)。只收网盘链接（PAN_RES 匹配），磁力天然被过滤"""
    html = http_get(site["session"], url, timeout=10)
    title = ""
    mt = re.search(r"<title>([^<]+)</title>", html or "")
    if mt:
        title = re.sub(r"[\s\-–—]*4K原盘免费下载.*$", "", mt.group(1)).strip()
    pic = ""
    mp = (re.search(r'<meta[^>]+property="og:image"[^>]+content="([^"]+)"', html or "")
          or re.search(r'<img[^>]+src="([^"]+)"[^>]*(?:cover|poster)', html or ""))
    if mp:
        pic = mp.group(1)
    content = ""
    text = re.sub(r"<[^>]+>", "", html or "")
    mc = re.search(r"剧情简介(.{10,800}?)(?:影视剧照|资源下载)", text, re.S)
    if mc:
        content = re.sub(r"\s+", " ", mc.group(1)).strip()
    pans = {}
    for m in re.finditer(r'data-url="([^"]+)"', html or ""):
        u = m.group(1)
        for kind, rx in PAN_RES:
            if rx.search(u):
                pans.setdefault(kind, [])
                if u not in pans[kind]:
                    pans[kind].append(u)
                break
    # ② 夸克等链接在 JS insertAdjacentHTML 字符串里注入，不在属性里：对整个 HTML 再扫一遍
    for kind, rx in PAN_RES:
        for u in rx.findall(html or ""):
            pans.setdefault(kind, [])
            if u not in pans[kind]:
                pans[kind].append(u)
    return pans, title, pic, content


def maccms_categories(site):
    if site["type"] == "wogg":
        return FILTERS_WOGG["cateId"]
    return FILTERS_WEBSHARE["cateId"]


# 标准分类 id → 名称别名（用于匹配各站导航里的真实分类名）
CAT_ALIASES = {
    "1":  ("电影", "影片"),
    "2":  ("剧集", "电视剧", "连续剧"),
    "3":  ("综艺", "娱乐"),
    "4":  ("动漫", "动画", "卡通"),
    "5":  ("纪录片", "纪录"),
    "26": ("短剧", "微短剧"),
}
_CAT_SKIP_PREFIX = ("更多", "全部", "查看", "首页")


def webshare_type_map(site):
    """懒探测 webshare 站真实分类表 {标准cateId: 真实id}。
    各苹果CMS站分类 id 是后台自配的，全不一样（如木偶 综艺=29/短剧无，多多 短剧=5/纪录=20）。
    返回 None=探测失败（退回静态表）；dict=探测成功（缺的标准分类=该站没有）。"""
    if "_typemap" in site:
        return site["_typemap"]
    tmap = None
    try:
        _ensure_url(site)
        pairs = []
        for path in ("/", "/index.php/vod/show/id/1.html"):
            try:
                html = http_get(site["session"], site["url"] + path, timeout=8)
            except Exception:
                continue
            if BeautifulSoup is not None:
                soup = BeautifulSoup(html, "html.parser")
                for a in soup.select("a[href*='/vod/type/id/'], a[href*='/vod/show/id/']"):
                    m = re.search(r"/id/(\d+)", a.get("href", ""))
                    name = (a.get("title") or a.get_text(strip=True) or "").strip()
                    if m and name:
                        pairs.append((m.group(1), name))
            else:
                for m in re.finditer(r'<a[^>]*href="[^"]*/vod/(?:type|show)/id/(\d+)[^"]*"[^>]*>(.*?)</a>',
                                     html, re.S):
                    name = re.sub(r"<[^>]+>", "", m.group(2)).strip()
                    if name:
                        pairs.append((m.group(1), name))
            if pairs:
                break
        clean, seen = [], set()
        for rid, name in pairs:
            name = name.replace("\xa0", "").replace("&nbsp;", "").strip()
            if not name or name.startswith(_CAT_SKIP_PREFIX) or (rid, name) in seen:
                continue
            seen.add((rid, name))
            clean.append((rid, name))
        if clean:
            tmap = {}
            for std, aliases in CAT_ALIASES.items():
                for rid, name in clean:  # 页面顺序，首个命中优先
                    if any(a in name for a in aliases):
                        tmap.setdefault(std, rid)
                        break
            if not tmap:
                # 分类名被混淆（虎斑的风花雪月 / 快映的梅兰竹菊）：按惯例 1/2/3/4=电影/剧集/综艺/动漫
                ids = {rid for rid, _ in clean}
                if {"1", "2", "3", "4"} <= ids:
                    tmap = {"1": "1", "2": "2", "3": "3", "4": "4"}
    except Exception:
        tmap = None
    site["_typemap"] = tmap
    return tmap


def resolve_webshare_cat(site, std_id):
    """标准分类 id → 该站真实 id；None 表示该站无此分类（宁缺毋错，不再错显）"""
    tmap = webshare_type_map(site)
    if tmap is None:
        return str(std_id)  # 探测失败，退回旧行为
    return tmap.get(str(std_id))


# 玩偶（wogg）真实分类懒探测：vodshow 路由要数字 id，各期模板 id 漂移严重
# （综艺 3/4/28、动漫 24/3 都出现过），运行时读首页导航最稳；失败退回内置映射。
WOGG_FALLBACK_MAP = {"1": "1", "2": "2", "3": "4", "4": "3", "26": "6"}

def wogg_type_map(site):
    """懒探测 wogg 站首页导航的真实分类 id；成功 dict / 失败 None。"""
    if "_woggmap" in site:
        return site["_woggmap"]
    tmap = None
    try:
        _ensure_url(site)
        html = http_get(site["session"], site["url"] + "/", timeout=8)
        pairs = []
        if html:
            if BeautifulSoup is not None:
                soup = BeautifulSoup(html, "html.parser")
                for a in soup.select("a[href]"):
                    href = a.get("href", "") or ""
                    m = re.search(r"vodshow/(\d+)", href) or re.search(r"/vod/show/id/(\d+)", href)
                    if not m:
                        continue
                    name = (a.get("title") or a.get_text(strip=True) or "").strip()
                    if not name:
                        img = a.select_one("img")
                        if img is not None:
                            name = (img.get("alt") or "").strip()
                    if name:
                        pairs.append((m.group(1), name))
            else:
                for m in re.finditer(
                        r'<a[^>]*href="[^"]*?(?:vodshow/(\d+)|/vod/show/id/(\d+))[^"]*"[^>]*>(.*?)</a>',
                        html, re.S):
                    g = m.group(1) or m.group(2)
                    name = re.sub(r"<[^>]+>", "", m.group(3)).strip()
                    if g and name:
                        pairs.append((g, name))
        clean, seen = [], set()
        for rid, name in pairs:
            name = name.replace("\xa0", "").replace("&nbsp;", "").strip()
            if not name or name.startswith(_CAT_SKIP_PREFIX) or (rid, name) in seen:
                continue
            seen.add((rid, name))
            clean.append((rid, name))
        if clean:
            tmap = {}
            for std, aliases in CAT_ALIASES.items():
                for rid, name in clean:
                    if any(a in name for a in aliases):
                        tmap.setdefault(std, rid)
                        break
    except Exception:
        tmap = None
    site["_woggmap"] = tmap
    return tmap


def resolve_wogg_cat(site, std_id):
    """标准分类 id → wogg 真实 id；None = 玩偶没有该分类"""
    tmap = wogg_type_map(site)
    if tmap is None:
        tmap = WOGG_FALLBACK_MAP
    return tmap.get(str(std_id))



def maccms_category_url(site, cat_id, pg, extend, index_php=False):
    extend = extend or {}
    cls = quote(extend.get("class", "") or "")
    area = quote(extend.get("area", "") or "")
    year = extend.get("year", "") or ""
    by = extend.get("by", "") or ""
    if site["type"] == "wogg":
        # 标准 vodshow 位序：id-area-by-class-lang-letter-level-page-year
        pre = "/index.php" if index_php else ""
        return f"{site['url']}{pre}/vodshow/{cat_id}-{area}-{by}-{cls}-----{pg}---{year}.html"
    if cls or area or year or by:
        # 苹果CMS 命名段路由，空段省略（实测有效），规范顺序 area/by/class/id/page/year
        u = f"{site['url']}/index.php/vod/show"
        if area:
            u += f"/area/{area}"
        if by:
            u += f"/by/{by}"
        if cls:
            u += f"/class/{cls}"
        u += f"/id/{cat_id}/page/{pg}"
        if year:
            u += f"/year/{year}"
        return u + ".html"
    return f"{site['url']}/index.php/vod/show/id/{cat_id}/page/{pg}.html"


def maccms_parse_list(site, html):
    if BeautifulSoup is None:
        return []
    soup = BeautifulSoup(html, "html.parser")
    vods = []
    for item in soup.select(".module-item"):
        link = item.select_one(".module-item-pic a") or item.select_one("a")
        if link is None and item.name == "a" and item.get("href"):
            link = item  # 花卷等模板：.module-item 直接挂在 <a> 上
        title = item.select_one(".module-item-title") or item.select_one(".module-poster-item-title")
        pic = item.select_one(".module-item-pic img") or item.select_one("img")
        remark = item.select_one(".module-item-text") or item.select_one(".module-item-note")
        if link and (title or link.get("title")):
            vods.append({
                "vod_id": _to_detail_url(_abs(site["url"], link.get("href", ""))),
                "vod_name": (title.get_text(strip=True) if title else "") or link.get("title", ""),
                "vod_pic": (pic.get("data-src") or pic.get("data-original") or pic.get("src")) if pic else "",
                "vod_remarks": remark.get_text(strip=True) if remark else "",
            })
    if not vods:  # wogg 布局差异兜底
        for item in soup.select(".module-card-item, .module-search-item, .module-items .module-item"):
            link = item.select_one("a")
            pic = item.select_one("img")
            if link and link.get("href"):
                name = link.get("title") or (pic.get("alt") if pic else "") or link.get_text(strip=True)
                vods.append({"vod_id": _to_detail_url(_abs(site["url"], link["href"])),
                             "vod_name": name,
                             "vod_pic": (pic.get("data-src") or pic.get("src")) if pic else "",
                             "vod_remarks": ""})
    return vods


def maccms_category(site, tid, pg, extend):
    cat_id = (extend or {}).get("cateId") or maccms_categories(site)[0]["v"]
    if site["type"] == "webshare":
        cat_id = resolve_webshare_cat(site, cat_id)
        if cat_id is None:
            return []  # 该站没有这个分类（如木偶无短剧），不再错显其他内容
    elif site["type"] == "wogg":
        cat_id = resolve_wogg_cat(site, cat_id)
        if cat_id is None:
            return []  # 玩偶无此分类（探测失败退内置映射，缺=无，宁缺毋错）
    html = http_get(site["session"], maccms_category_url(site, cat_id, pg, extend or {}))
    vods = maccms_parse_list(site, html)
    if not vods and site["type"] == "wogg":
        # 模板路由差异兜底：/vodshow/ 不出卡片时换 /index.php/vodshow/ 再试
        html = http_get(site["session"], maccms_category_url(site, cat_id, pg, extend or {}, index_php=True))
        vods = maccms_parse_list(site, html)
    return vods


def maccms_search(site, key, pg):
    if site["type"] == "wogg":
        url = f"{site['url']}/vodsearch/-------------.html?wd={quote(key)}&submit="
        html = http_get(site["session"], url)
        return maccms_parse_list(site, html)
    url = f"{site['url']}/index.php/vod/search/page/{pg}/wd/{quote(key)}.html"
    html = http_get(site["session"], url)
    if BeautifulSoup is None:
        return []
    soup = BeautifulSoup(html, "html.parser")
    vods = []
    for card in soup.select(".module-search-item"):
        link = card.select_one("a")
        title = card.select_one("h3") or card.select_one(".module-item-title")
        pic = card.select_one("img")
        remark = card.select_one(".video-info-aux") or card.select_one(".module-item-text")
        if link and title:
            vods.append({
                "vod_id": _to_detail_url(_abs(site["url"], link.get("href", ""))),
                "vod_name": title.get_text(strip=True),
                "vod_pic": (pic.get("data-src") or pic.get("src")) if pic else "",
                "vod_remarks": remark.get_text(strip=True) if remark else "",
            })
    if not vods:
        vods = maccms_parse_list(site, html)
    return vods


def maccms_detail_pans(site, detail_url):
    """从详情页提取各网盘分享链接"""
    html = http_get(site["session"], _to_detail_url(detail_url), timeout=10)
    found = {}
    if BeautifulSoup is not None:
        soup = BeautifulSoup(html, "html.parser")
        for row in soup.select(".module-row-text"):
            link_elem = row.select_one("[data-clipboard-text]")
            if link_elem:
                url = link_elem.get("data-clipboard-text", "")
                for name, rx in PAN_RES:
                    if rx.search(url):
                        found.setdefault(name, [])
                        if url not in found[name]:
                            found[name].append(url)
    if not found:  # 兜底：整页正则
        found = _extract_pans(html)
    return found, html


# ----- 卡卡（kkpans API） -----
def kkpan_search(site, key, pg):
    url = f"{site['url']}/api/resources/public?page={pg}&limit=24&search={quote(key)}"
    data = json.loads(http_get(site["session"], url))
    return [{"vod_id": f"kk:{it.get('id')}",
             "vod_name": it.get("file_name", ""),
             "vod_pic": "",
             "vod_remarks": str(round((it.get("file_size") or 0) / 1073741824, 1)) + "G"}
            for it in (data.get("data") or [])]


def kkpan_category(site, tid, pg, extend):
    url = f"{site['url']}/api/resources/public?page={pg}&limit=24"
    data = json.loads(http_get(site["session"], url))
    return [{"vod_id": f"kk:{it.get('id')}",
             "vod_name": it.get("file_name", ""),
             "vod_pic": "",
             "vod_remarks": (it.get("created_at") or "")[:10]}
            for it in (data.get("data") or [])]


def kkpan_detail(site, real_id):
    rid = real_id.split(":", 1)[-1]
    data = json.loads(http_get(site["session"], f"{site['url']}/api/resources/public/{rid}"))
    d = data.get("data") or {}
    pans = {}
    link = d.get("share_link", "")
    if link:
        for name, rx in PAN_RES:
            if rx.search(link):
                pans[name] = [link]
    if not pans:
        pans = _extract_pans(json.dumps(d, ensure_ascii=False))
    return pans, d.get("description", "") or d.get("file_name", "")


# ----- 即刻（uuuka API） -----
_JK_STRIP_RE = re.compile(r"[\s\-_·:：,，.。!！?？'\"“”‘’()（）\[\]【】《》<>]+")


def _jk_norm(s):
    """标题/关键词归一化：去标点空白转小写，用于相关性比对"""
    return _JK_STRIP_RE.sub("", str(s or "")).lower()


def jike_search(site, key, pg):
    """即刻搜索。
    ★ 不准的根因：API 是分词模糊匹配（命中任一词即返回）且按更新时间排序——
      搜"庆余年"时"余年"系短剧 spam 排前，完整命中的正片被埋在第 5 条往后。
    ★ 修法：limit 提到 50 把候选取全，客户端按相关性重排——
      完整关键词（去标点后）是标题子串的排最前（同命中时短标题更精确、靠前）；
      未完整命中的按关键词最长连续覆盖率排，短剧 spam 自然沉底。"""
    data = json.loads(http_get(site["session"],
                               f"{site['url']}/api/search?keyword={quote(key)}&limit=50"))
    items = ((data.get("data") or {}).get("items")) or []
    vods = [{"vod_id": it.get("source_link", ""),
             "vod_name": re.sub(r"</?em>", "", it.get("title", "")),
             "vod_pic": "",
             "vod_remarks": it.get("update_time", "")[:16]}
            for it in items if it.get("source_link")]
    for v in vods:                                # 剧名入缓存，详情页显示用
        _cache_link_title(v["vod_id"], v["vod_name"])
    kw = _jk_norm(key)

    def score(v):
        t = _jk_norm(v["vod_name"])
        if kw and kw in t:
            return (0, len(t))          # 完整命中：最优先，短标题（更精确）在前
        cover = difflib.SequenceMatcher(None, kw, t).find_longest_match().size if kw else 0
        return (1, -cover)              # 部分命中：覆盖率高的在前

    vods.sort(key=score)
    return vods


# 免登可播的网盘类型 → 判定用正则（顺序有意义：先匹配更具体的）
PANSOU_KINDS = [
    ("UC",      re.compile(r"https?://drive\.uc\.cn/s/")),
    ("夸克",    re.compile(r"https?://pan\.quark\.cn/s/")),
    ("小飞机",  re.compile(r"https?://share\.feijipan\.com/s/")),
    ("蓝奏",    re.compile(r"https?://[a-z0-9.\-]*lanzou[a-z]*\.(?:com|net|org|cn)/")),
    ("移动云盘", re.compile(r"https?://yun\.139\.com/shareweb/")),
]


# ----- 大盘搜（dapanso.com）：Astro SSR，搜索页直出网盘链接 -----
_DAPANSO_LINK = re.compile(r'href="(https?://(?:pan\.quark\.cn|drive\.uc\.cn|caiyun\.139\.com)/s?/[\w?=&\-]+)"')


def dapanso_search(site, key, pg):
    """大盘搜：GET /search?keyword=&page= → 卡片内直接带网盘按钮链。
    只收免登引擎盘（UC/夸克/移动云盘）；每页 15 条。"""
    pg = int(pg or 1)
    try:
        t = http_get(site["session"],
                      f"{site['url']}/search?keyword={quote(key)}&page={pg}", timeout=12)
    except Exception:
        return []
    if not t:
        return []
    vods = []
    for c in re.split(r'<div class="item(?: |")', t)[1:]:
        m2 = re.search(r'class="title"[^>]*>((?:(?!</a>).)*)</a>', c)
        if not m2:
            continue
        title = re.sub(r'<[^>]+>', '', m2.group(1)).strip()[:40]
        if not title:
            continue
        links = list(dict.fromkeys(_DAPANSO_LINK.findall(c)))
        for u in links:
            kind = "夸克" if "quark" in u else ("UC" if "uc.cn" in u else "移动云盘")
            _cache_link_title(u, title)
            vods.append({"vod_id": u, "vod_name": title, "vod_pic": "",
                         "vod_remarks": kind + "免登"})
    return vods


def pansou_search(site, key, pg):
    """盘搜搜索：收集【所有免登可播网盘】的分享链接。
    ★ 旧版只收 UC 且丢弃带提取码的；现在有 5 个免登引擎（UC/夸克/小飞机/蓝奏/移动云盘），
      带提取码的也能解析 ⇒ 提取码用 ?pwd= 拼回链接（各引擎都认）。"""
    data = json.loads(http_get(site["session"], f"{site['url']}/api/search?kw={quote(key)}"))
    mbt = ((data.get("data") or {}).get("merged_by_type")) or {}
    vods = []
    per_kind = {}
    for kind_list in mbt.values():
        for it in (kind_list or []):
            u = (it.get("url") or "").strip()
            if not u:
                continue
            kind = None
            for name, rx in PANSOU_KINDS:
                if rx.search(u):
                    kind = name
                    break
            if not kind:
                continue
            if per_kind.get(kind, 0) >= 30:      # 每类最多 30 条，避免详情页展开过慢
                continue
            pwd = (it.get("password") or "").strip()
            if pwd and "?" not in u:
                u = u + "?pwd=" + quote(pwd)
            per_kind[kind] = per_kind.get(kind, 0) + 1
            note = (it.get("note") or "").strip()
            _cache_link_title(u, note)           # 剧名入缓存，详情页显示用
            vods.append({"vod_id": u, "vod_name": note or u,
                         "vod_pic": "", "vod_remarks": kind + "免登"})
    return vods


# 免登可播的网盘（新增搜索站只收这几类，其余需登录转存的不出）
FREE_KINDS = ("UC", "夸克", "小飞机", "蓝奏", "移动云盘")


def _free_kind(u):
    """整条分享 URL → 免登盘类型名（用 PAN_RES 全URL正则判定，比 PANSOU_KINDS 前缀更准）"""
    for name, rx in PAN_RES:
        if name in FREE_KINDS and rx.search(u or ""):
            return name
    return ""


# ----- 链接站剧名缓存：搜索结果 vod_id 是裸分享链接，详情页拿不到名字 -----
# 搜索时把 {链接: 剧名} 存下来，detailContent 直接查表，链接站详情页不再显示 URL
_LINK_TITLES = {}


def _cache_link_title(url, name):
    name = re.sub(r"</?em>", "", str(name or "")).strip()
    if not url or not name or name.startswith("http"):
        return
    _LINK_TITLES[url] = name
    if len(_LINK_TITLES) > 600:          # 有界：先进先出，防无限增长
        _LINK_TITLES.pop(next(iter(_LINK_TITLES)))


def _guess_show_name(fname):
    """从分享里的文件名兜底剧名（缓存 miss / 收藏夹回放时详情页不至于显示链接）。
    '藏海传.S01E01.2160p.WEB-DL.mkv' → '藏海传'；认不出返回 ''"""
    base = re.sub(r"\.[a-zA-Z0-9]{2,4}$", "", (fname or "").strip())
    base = re.split(r"[(\[【]", base)[0]                                   # 砍括号尾巴
    base = re.split(r"(?i)[. _\-]s\d{1,2}(?:e\d{1,3})?\b", base)[0]        # 砍 .S01E01 尾巴
    base = re.split(r"(?i)[. _\-]e\d{1,3}\b", base)[0]                     # 砍 .E06 尾巴
    base = re.split(r"第\s*\d{1,3}\s*[集期话回]", base)[0]
    base = re.split(r"(?i)\b(?:2160p|1080p|720p|[48]k|web[-. ]?dl|webrip|hdr|hevc|"
                    r"x26[45]|h\.?26[45]|aac|dts|ma\d|remux|blu[-. ]?ray)\b.*", base)[0]
    base = re.split(r"(?<!\d)(?:19|20)\d{2}(?!\d).*", base)[0]             # 砍年份及之后
    base = base.strip(" ._-—、")
    base = re.sub(r"^\d{1,3}[ ._\-、]+", "", base)                         # 砍开头的 "01 "
    base = re.sub(r"[ ._\-]\d{1,3}$", "", base)                            # 砍结尾的 " 01"
    base = base.strip(" ._-—、")
    return base if 2 <= len(base) <= 24 else ""


def _best_show_name(fnames):
    """前几个文件名各猜一次，挑最好的：含中文优先，同级取更长（防 'LBJ' 类水印前缀）"""
    best = ""
    for fn in list(fnames or [])[:5]:
        g = _guess_show_name(fn)
        if not g:
            continue
        if not best:
            best = g
        elif re.search(r"[一-鿿]", g) and not re.search(r"[一-鿿]", best):
            best = g
        elif len(g) > len(best) and bool(re.search(r"[一-鿿]", g)) == bool(re.search(r"[一-鿿]", best)):
            best = g
    return best


# 皮搜（psou.cc，2026-11 实测修正：/api/search 是热门榜接口、无视关键词；
#       真实搜索 = POST /api/front/search_start（form title=关键词），
#       响应 data.local 即时返回本站收录结果（url 与提取码 code 分开，全部命中关键词）。
#       search_poll 的插件聚合结果需逐条 extract 解密且不稳定（常空跑），放弃。） -----
def psou_search(site, key, pg):
    try:
        r = site["session"].post(f"{site['url']}/api/front/search_start",
                                 data={"title": key}, timeout=8)
        data = r.json()
    except Exception:
        return []
    items = ((data.get("data") or {}).get("local")) or []
    vods = []
    for it in items:
        u = (it.get("url") or "").strip()
        kind = _free_kind(u)
        if not kind:
            continue
        pwd = (it.get("code") or "").strip()
        if pwd and "?" not in u:
            u = u + "?pwd=" + quote(pwd)     # 提取码拼回链接，各引擎都认
        name = re.sub(r"</?em>", "", it.get("title") or "").strip()
        _cache_link_title(u, name)               # 剧名入缓存，详情页显示用
        vods.append({"vod_id": u, "vod_name": name or u, "vod_pic": "",
                     "vod_remarks": f"{kind}免登 {(it.get('datetime') or '')[:10]}".strip()})
    return vods


# ----- 小云搜（yunso.net，2026-11 实测修正：搜索参数名是 wd 不是 keyword，
#       传 keyword 会被忽略并返回默认热门榜 = “搜索不准”的根因；
#       /api/Core/search2 返回 JSON 包 HTML 卡片：<a ... url="网盘链接" pa="提取码" ...>标题</a>） -----
def yunso_search(site, key, pg):
    data = json.loads(http_get(site["session"],
                               f"{site['url']}/api/Core/search2?wd={quote(key)}"))
    html = (data.get("data") or "").replace("\\/", "/")
    vods, seen = [], set()
    from html import unescape as _unesc
    for m in re.finditer(r'<a\b[^>]*?url="([^"]+)"([^>]*)>(.*?)</a>', html, re.S):
        u = m.group(1).strip().rstrip("?&")
        kind = _free_kind(u)
        if not kind or u in seen:
            continue
        seen.add(u)
        pm = re.search(r'\bpa="([^"]*)"', m.group(2) or "")
        pwd = (pm.group(1).strip() if pm else "")
        if pwd and "?" not in u:
            u += "?pwd=" + quote(pwd)        # 提取码拼回链接，各引擎都认
        name = _unesc(re.sub(r"<[^>]+>", "", m.group(3))).strip()
        _cache_link_title(u, name)               # 剧名入缓存，详情页显示用
        vods.append({"vod_id": u, "vod_name": name or u,
                     "vod_pic": "", "vod_remarks": f"{kind}免登"})
        if len(vods) >= 40:
            break
    return vods


def jike_category(site, tid, pg, extend):
    data = json.loads(http_get(site["session"], f"{site['url']}/api/contents/?page={pg}"))
    items = ((data.get("data") or {}).get("items")) or []
    vods = [{"vod_id": it.get("source_link", ""),
             "vod_name": re.sub(r"</?em>", "", it.get("title", "")),
             "vod_pic": "",
             "vod_remarks": it.get("update_time", "")[:16]}
            for it in items if it.get("source_link")]
    for v in vods:                                # 剧名入缓存，详情页显示用
        _cache_link_title(v["vod_id"], v["vod_name"])
    return vods


# ----- 趣盘（funletu API） -----
def qupan_search(site, key, pg):
    body = {"keyword": key, "categoryid": 0, "filetypeid": 1, "courseid": 1,
            "page": pg, "pageSize": 15, "sortBy": "sort", "order": "desc", "offset": 0}
    r = site["session"].post(f"{site['url']}/search", json=body, timeout=8,
                             headers={"Origin": "https://b.funletu.com",
                                      "Referer": "https://b.funletu.com/search"})
    data = r.json()
    if data.get("code") != 200:
        return []
    vods = []
    for it in ((data.get("data") or {}).get("list") or []):
        u = it.get("url", "")
        if not u:
            continue
        title = re.sub(r"</?em>", "", it.get("title", ""))
        _cache_link_title(u, title)              # 剧名入缓存，详情页显示用
        vods.append({"vod_id": u,
                     "vod_name": title,
                     "vod_pic": "",
                     "vod_remarks": it.get("updatetime", "")})
    return vods


# ----- 爱盼（aipan API） -----
def aipan_search(site, key, pg):
    data = json.loads(http_get(site["session"], f"{site['url']}/api/movies/search?q={quote(key)}"))
    return [{"vod_id": f"ap:{m.get('id')}",
             "vod_name": m.get("title", ""),
             "vod_pic": m.get("cover", ""),
             "vod_remarks": m.get("subtitle", "") or str(m.get("rate", ""))}
            for m in (data.get("movies") or [])]


def aipan_category(site, tid, pg, extend):
    data = json.loads(http_get(site["session"],
                               f"{site['url']}/api/movies/list?page={pg}&pageSize=30"))
    items = data.get("movies") or (data.get("data") or {}).get("movies") or []
    return [{"vod_id": f"ap:{m.get('id')}",
             "vod_name": m.get("title", ""),
             "vod_pic": m.get("cover", ""),
             "vod_remarks": str(m.get("rate", ""))}
            for m in items]


def aipan_detail(site, real_id):
    rid = real_id.split(":", 1)[-1]
    data = json.loads(http_get(site["session"], f"{site['url']}/api/movies/detail/{rid}"))
    pans = {}
    for pl in (data.get("panLinks") or []):
        u = pl.get("url") or pl.get("link") or ""
        if u:
            for name, rx in PAN_RES:
                if rx.search(u):
                    pans.setdefault(name, [])
                    if u not in pans[name]:
                        pans[name].append(u)
    if not pans:
        pans = _extract_pans(json.dumps(data, ensure_ascii=False))
    return pans, data.get("synopsis", "")


# ----- 觅盘（mipan，已换 PanSou 系后端，需 token） -----
def _mipan_token(site):
    if site.get("_token"):
        return site["_token"]
    try:
        r = site["session"].get(f"{site['url']}/api/token", timeout=5)
        d = r.json()
        site["_token"] = d.get("token") or (d.get("data") or {}).get("token", "")
    except Exception:
        site["_token"] = ""
    return site["_token"]


def mipan_search(site, key, pg):
    token = _mipan_token(site)
    if not token:
        return []
    # 新后端关键字参数是 kw（旧的 keyword 被忽略会返回全站 dump）；
    # 结果是 {"data": {"total": N, "merged_by_type": {uc: [...], quark: [...], ...}}}
    r = site["session"].post(f"{site['url']}/api/search",
                             json={"kw": key, "page": pg},
                             headers={"x-mipan-token": token}, timeout=8)
    data = r.json()
    d = data.get("data") or {}
    if isinstance(d, list):  # 旧版扁平列表兜底
        pairs = [(None, it) for it in d]
    else:
        mbt = d.get("merged_by_type") or {}
        pairs = [(typ, it) for typ, arr in mbt.items() for it in (arr or [])]
    vods, seen = [], set()
    for typ, it in pairs:
        if not isinstance(it, dict):
            continue
        raw = it.get("url") or it.get("link") or ""
        pwd = it.get("password") or ""
        u, pan = "", ""
        for name, rx in PAN_RES:
            m = rx.search(raw)
            if m:
                u, pan = m.group(0), name
                break
        if pan not in ("UC", "夸克", "小飞机", "蓝奏", "移动云盘"):
            continue  # 其余网盘需登录转存，免登播不了，不出
        if pwd and "?pwd=" not in u:
            u += f"?pwd={pwd}"  # 提取码并进链接，下游各引擎解析/验播都认
        if u in seen:
            continue
        seen.add(u)
        title = re.sub(r"</?em>", "", it.get("note") or it.get("title") or it.get("name") or "")
        _cache_link_title(u, title)              # 剧名入缓存，详情页显示用
        vods.append({"vod_id": u, "vod_name": title.strip() or u, "vod_pic": "",
                     "vod_remarks": (it.get("datetime") or it.get("time") or "")[:16]})
        if len(vods) >= 30:
            break
    return vods


# ----- 指南（wordpress） -----
ZHINAN_CATS = [{"n": "最新", "v": "zuixin"}, {"n": "电影", "v": "dianying"},
               {"n": "剧集", "v": "juji"}, {"n": "TOP250", "v": "top250"}]


def zhinan_category(site, tid, pg, extend):
    cat = (extend or {}).get("cateId") or "zuixin"
    url = f"{site['url']}/books/{cat}" + (f"/page/{pg}" if pg > 1 else "")
    html = http_get(site["session"], url)
    return _wp_parse(site, html)


def zhinan_search(site, key, pg):
    html = http_get(site["session"], f"{site['url']}/?s={quote(key)}" + (f"&paged={pg}" if pg > 1 else ""))
    return _wp_parse(site, html)


def _wp_parse(site, html):
    if BeautifulSoup is None:
        return []
    soup = BeautifulSoup(html, "html.parser")
    vods = []
    for a in soup.select("a[href*='/book']"):
        href = a.get("href", "")
        if not re.search(r"/book[^/]*/\d+[^/]*\.html$|/books?/\d+", href):
            continue
        img = a.select_one("img")
        title = a.get("title") or (img.get("alt") if img else "") or a.get_text(strip=True)
        if not title or len(title) < 2:
            continue
        vods.append({"vod_id": _abs(site["url"], href), "vod_name": title,
                     "vod_pic": (img.get("src") or img.get("data-src")) if img else "",
                     "vod_remarks": ""})
    seen, out = set(), []
    for v in vods:
        if v["vod_id"] not in seen:
            seen.add(v["vod_id"])
            out.append(v)
    return out


# ----- 花园（Anime Garden：动漫花园镜像聚合 API，字幕组压制资源站） -----
# dmhy/nyaa 聚合镜像官方开放 API（免登录）：/resources 搜标题（含字幕组/磁力/大小），
# /detail 出网盘链接（GM-Team 等国漫组每帖都带夸克/UC/移动/百度/迅雷）

# 标题清洗用：压制组标题里常见的非剧名标签词（出现即跳过该括号段）
_G_TAG = re.compile(r"^(?:\d{4}|\d{1,4}[-~]\d{1,4}|\d{1,3}|\d+[-]\d+|S\d{2}E\d{2,3}|E\d{1,3}|"
                    r"AVC|HEVC|AAC|FLAC|GB|BIG5|CHS|CHT|JPN|ENG|WEBRip|BDRip|WEBDL|"
                    r"1080P|720P|2160P|480P|4K|2K|HDR|60FPS|国语|粤语|简体|繁体|简繁|双语|内嵌|外挂|"
                    r"字幕|生肉|熟肉|CH|JP|全集|合集|完结|连载|番剧|国漫|日漫|剧场版|动画|漫画|"
                    r"特摄|日剧|美剧|剧集|综艺|音乐|游戏|其他|TV|OVA|OAD|SP|Movie|NCOP|NCED)$", re.I)
# 组名/季番聚合词（【悠哈璃羽字幕社】【2026秋季日剧】这类没有真剧名的资源）
_G_GRP = re.compile(r"(?:字幕社|字幕组|制作组|压制组|Raw|Sub|Fansub|\d{4}(?:春|夏|秋|冬)(?:季|新)(?:日剧|日漫|新番|档))", re.I)
# 纯集数标记（第07话/EP05/第155集）——不是剧名
_G_EP = re.compile(r"^(?:第?\s*\d{1,4}\s*[话集期回]|E[Pp]?\d{1,3})$")


def _garden_clean_title(title):
    """压制组完整标题 → 纯剧名（卡片/详情显示用，完整信息进角标和简介）。
    [GM-Team][国漫][仙逆][Renegade Immortal][2023][...] → 仙逆
    【2026秋季日剧】逃げ場のない… → 逃げ場のない…
    [Nix-Raws] 佐佐木与文鸟小哔 Season 2 / ... → 佐佐木与文鸟小哔 Season 2
    ★ 顺序：①括号外文本优先（日压组常把剧名写括号外）；②括号段跳过首个组名+标签词；
      ③兜底剥掉所有括号壳再取剩余文本（杜绝卡片名带【】开头的碎片观感）"""
    if not title:
        return ""
    plain = re.split(r"\[[^\]]*\]|【[^】]*】", title)
    plain = [p.strip(" -_·|/｜\t") for p in plain if p.strip(" -_·|/｜\t")]
    if plain:
        cand = plain[0]
        cand = re.sub(r"[\s\-·]*(?:19|20)\d{2}$", "", cand).strip()
        cand = re.sub(r"\s*第?\s*\d{1,4}\s*[话話集期回卷]\s*$", "", cand).strip()
        cand = re.split(r"\s*[/｜]\s*", cand)[0].strip()
        if len(cand) >= 2 and not _G_EP.match(cand):
            return cand[:36]
    # 括号段：全角【】不跳首个；半角[]首个是组名跳过
    segs = re.findall(r"【([^】]{1,40})】", title) + re.findall(r"\[([^\[\]]{1,40})\]", title)[1:]
    for s in segs:
        s = s.strip()
        if not s or _G_TAG.match(s) or _G_GRP.search(s) or _G_EP.match(s):
            continue
        if re.fullmatch(r"[A-Za-z0-9 \-]+", s) and plain:
            continue
        return s[:36]
    # 兜底：剥掉开头的括号壳（【组名】/[组名]）取剩余文本
    t = title.strip()
    t = re.sub(r"^(?:\[[^\]]*\]|【[^】]*】)\s*", "", t).strip()
    if t:
        t2 = re.split(r"\s*[/｜]\s*", t)[0].strip()
        if len(t2) >= 2 and not _G_EP.match(t2):
            return t2[:36]
    return re.sub(r"^[【\[]|[]】]$", "", title.strip())[:36]


# ----- 海报三源（AniList → Kitsu → Bangumi，全部 30 分钟缓存含未命中负缓存） -----
_G_POSTER_CACHE = {}


def _al_cover(name):
    """AniList GraphQL：国漫中文标题命中极佳（仙逆/凡人修仙传/无职转生都有官方条目）"""
    try:
        r = requests.post("https://graphql.anilist.co", timeout=6,
                          json={"query": 'query($s:String){Page(perPage:1){media(search:$s,type:ANIME){coverImage{large}}}}',
                                "variables": {"s": name}},
                          headers={"User-Agent": MOBILE_UA, "Content-Type": "application/json"})
        med = r.json()["data"]["Page"]["media"]
        if med:
            u = (med[0].get("coverImage") or {}).get("large") or ""
            if u.startswith("http"):
                return u
    except Exception:
        pass
    return ""


def _kitsu_cover(name):
    """Kitsu：日漫中文标题命中率不错（葬送的芙莉莲 → Sousou no Frieren 官方条目）"""
    try:
        r = requests.get("https://kitsu.io/api/edge/anime", timeout=6,
                         params={"filter[text]": name, "page[limit]": 1},
                         headers={"User-Agent": MOBILE_UA, "Accept": "application/vnd.api+json"})
        d = r.json().get("data") or []
        if d:
            u = ((d[0].get("attributes") or {}).get("posterImage") or {}).get("large") or ""
            if u.startswith("http"):
                return u
    except Exception:
        pass
    return ""


def _bgm_cover(name):
    """Bangumi：中文标题覆盖最全；部分网络连不上时 3 秒快速放弃不拖累"""
    try:
        r = requests.post("https://api.bgm.tv/v0/search/subject?page=1&limit=3", timeout=3,
                          json={"keyword": name, "filter": {"type": 2}},
                          headers={"User-Agent": MOBILE_UA, "Content-Type": "application/json"})
        items = r.json().get("data") or []
        if items:
            img = items[0].get("images") or {}
            u = img.get("large") or img.get("common") or ""
            if u.startswith("http"):
                return u
    except Exception:
        pass
    return ""


def _garden_poster(name):
    """剧名 → 海报 URL（拿不到返回 ""，卡片退占位图，不抛错不拖慢出列表）。
    候选词：原名 + 去掉「第X季/Season N」后缀版（S2 类检索常带后缀查不到）"""
    if not name:
        return ""
    key = str(name).strip()
    if key in _G_POSTER_CACHE:
        return _G_POSTER_CACHE[key]
    cands = [key]
    key = re.sub(r"\s*第?\s*\d{1,4}\s*[话話集期回卷]\s*$", "", key).strip() or key
    st = re.sub(r"\s*(?:第\s*\d+\s*[季部]|Season\s*\d+|S\d{1,2})\s*$", "", key).strip()
    if st and st != key:
        cands.append(st)
    pic = ""
    for cand in cands:
        for fn in (_al_cover, _kitsu_cover, _bgm_cover):
            pic = fn(cand)
            if pic:
                break
        if pic:
            break
    _G_POSTER_CACHE[key] = pic        # 未命中也缓存（负缓存 30 分钟内不重查）
    return pic


def _garden_get(site, path, timeout=8):
    """花园 API GET → dict / None（json 解析失败按失败处理）"""
    try:
        txt = http_get(site["session"], site["url"] + path, timeout=timeout,
                       headers={"Accept": "application/json"})
        if txt:
            return json.loads(txt)
    except Exception:
        pass
    return None


def _garden_vods(data, poster=""):
    """条目 → 展示列表：卡片只显剧名（好认），完整压制信息进角标；
    poster：搜索场景一次查好传入（同剧资源共用一张海报）"""
    vods = []
    if not data or not isinstance(data, dict):
        return vods
    for it in (data.get("resources") or []):
        fansub = ((it.get("fansub") or {}).get("name") or "")
        sz = (it.get("size") or 0) / 1073741824
        full = it.get("title") or ""
        clean = _garden_clean_title(full)
        remark = "%s | %s | %.1fGB" % (fansub or "压制组", it.get("type") or "动画", sz)
        pro = it.get("provider") or "dmhy"
        pid = it.get("providerId") or it.get("id")
        vods.append({"vod_id": "g:%s:%s" % (pro, pid),
                     "vod_name": clean or full[:24],
                     "vod_pic": poster, "vod_remarks": remark})
    return vods


def garden_search(site, key, pg):
    pg = int(pg or 1)
    data = _garden_get(site, f"/resources?search={quote(key)}&pageSize=30&page={pg}")
    # 搜索结果基本同剧 → 一次 bangumi 匹配全页共用海报（失败退占位）
    poster = _garden_poster(key) if (data or {}).get("resources") else ""
    return _garden_vods(data or {}, poster)


def garden_category(site, tid, pg, extend):
    pg = int(pg or 1)
    cat = (extend or {}).get("cateId") or ""
    q = f"/resources?pageSize=30&page={pg}"
    if cat and cat != "all" and re.fullmatch(r"[\u4e00-\u9fff]{2,4}", str(cat)):
        q += "&type=" + quote(cat)
    data = _garden_get(site, q)
    vods = _garden_vods(data or {})
    # 分类页逐条补海报：并发查 + 6 秒硬时限（缓存命中的秒回，回看翻页不再等待）
    if vods:
        names = [v["vod_name"] for v in vods]
        try:
            ex = ThreadPoolExecutor(max_workers=6)
            futs = {ex.submit(_garden_poster, n): n for n in dict.fromkeys(names)}
            try:
                done, _ = wait(list(futs), timeout=6)
            finally:
                ex.shutdown(wait=False)
            pics = {futs[f]: f.result() for f in done if f.done() and not f.cancelled()}
            for v in vods:
                v["vod_pic"] = pics.get(v["vod_name"]) or ""
        except Exception:
            pass
    return vods


def garden_detail(site, real_id):
    """real_id = g:provider:providerId → (网盘链接集合, 标题, 简介)。
    ★ 网盘链接用 _extract_pans 扫详情 JSON 全文（旧版调了不存在的 _pans_from_html，
      NameError 被吞 → 详情永远空 → 点卡片播放不了）；移动云盘链 shareweb/#/w/i/xx
      带 # 号，PAN_RES 的移动云盘正则（shareweb/#?/?w?/i/）能吃下"""
    parts = str(real_id).split(":")
    if len(parts) < 3:
        return {}, "", ""
    data = _garden_get(site, f"/detail/{parts[1]}/{parts[2]}")
    if not data:
        return {}, "", ""
    res = data.get("resource") or {}
    title = res.get("title") or ""
    fansub = ((res.get("fansub") or {}).get("name") or "")
    sz = (res.get("size") or 0) / 1073741824
    content = "%s | %.1fGB\n%s" % (fansub or "压制组", sz, title)
    pans = _extract_pans(json.dumps(data, ensure_ascii=False))
    return pans, _garden_clean_title(title) or title, content


# ----- 动漫花园（dmhy 官方镜像直连：花园 API 的原始源，零爬虫延迟）-----
# 花园(animes.garden)的 dmhy 源有爬虫延迟、API 偶发抽风；这里直连 dmhy 官方镜像，
# 内容同源（GM-Team 等组的帖子全带夸克/UC/移动/百度/迅雷盘链），标题清洗/海报复用花园逻辑
def _dmhy_parse(site, html, poster=""):
    """dmhy 帖子列表页 → vods：标题链接在 td.title 直下 <a href=/topics/view/>"""
    vods = []
    if not html or BeautifulSoup is None:
        return vods
    soup = BeautifulSoup(html, "html.parser")
    for a in soup.select("td.title > a[href*='/topics/view/']"):
        title = a.get_text(strip=True)
        href = a.get("href", "")
        if not title or not href:
            continue
        url = href if href.startswith("http") else site["url"] + href
        tr = a.find_parent("tr")
        tds = tr.find_all("td") if tr else []
        date = (tds[0].get_text(strip=True) or "")[:10] if tds else ""
        typ = (tds[1].get_text(strip=True) or "") if len(tds) > 1 else ""
        team = ""
        if tr:
            tg = tr.select_one("span.tag a")
            team = tg.get_text(strip=True) if tg else ""
        vods.append({"vod_id": url,
                     "vod_name": _garden_clean_title(title) or title[:24],
                     "vod_pic": poster,
                     "vod_remarks": "%s | %s | %s" % (team or "-", typ or "-", date)})
    return vods[:40]


def dmhy_search(site, key, pg):
    html = http_get(site["session"], f"{site['url']}/topics/list?keyword={quote(key)}&page={pg}", timeout=15)
    poster = _garden_poster(key) if html else ""    # 同剧整页共用一张（复用花园缓存）
    return _dmhy_parse(site, html, poster)


def dmhy_category(site, tid, pg, extend):
    cat = (extend or {}).get("cateId") or ""
    if cat and cat != "all":
        url = f"{site['url']}/topics/list/sort_id/{cat}/page/{pg}"
    else:
        url = f"{site['url']}/topics/list?page={pg}"
    html = http_get(site["session"], url, timeout=15)
    return _dmhy_parse(site, html)


def dmhy_detail(site, real_id):
    """real_id = 帖子绝对 URL → (盘链集合, 剧名, 完整标题简介)"""
    html = http_get(site["session"], real_id, timeout=15)
    if not html:
        return {}, "", ""
    title = ""
    if BeautifulSoup is not None:
        soup = BeautifulSoup(html, "html.parser")
        h = soup.select_one("h3") or soup.select_one("h1")
        title = h.get_text(strip=True) if h else ""
    pans = _extract_pans(html)
    return pans, _garden_clean_title(title) or title, title




def _mix_dmhy_site(site):
    """gardenmix 的动漫花园子站：共用 session，懒探测 dmhy 镜像（带缓存）"""
    sub = site.get("_dmhy_sub")
    if not sub:
        sub = {"id": site["id"], "type": "dmhy", "site": site.get("dmhy_site") or [],
               "session": site["session"]}
        _ensure_url(sub)
        site["_dmhy_sub"] = sub
    return sub


def gardenmix_search(site, key, pg):
    """花园+动漫花园合并搜索：两边并发，动漫花园的结果 vod_id 加 dmhy:: 前缀（详情据此分流）"""
    out = []
    def _dmhy():
        try:
            vs = dmhy_search(_mix_dmhy_site(site), key, pg)
            for v in vs or []:
                v["vod_id"] = "dmhy::" + str(v.get("vod_id", ""))
                v["vod_remarks"] = "动漫花园 " + (v.get("vod_remarks") or "")
            return vs or []
        except Exception:
            return []
    with ThreadPoolExecutor(max_workers=2) as ex:
        f1 = ex.submit(garden_search, site, key, pg)
        f2 = ex.submit(_dmhy)
        try:
            out += f1.result() or []
        except Exception:
            pass
        out += f2.result()
    return out


def gardenmix_category(site, tid, pg, extend):
    """分类按 cateId 前缀分流：d:* → 动漫花园；g:* 或无 → 花园"""
    ext = dict(extend or {})
    cat = ext.get("cateId") or ""
    if cat.startswith("d:"):
        ext["cateId"] = cat[2:]
        vs = dmhy_category(_mix_dmhy_site(site), tid, pg, ext)
        for v in vs or []:
            v["vod_id"] = "dmhy::" + str(v.get("vod_id", ""))
            v["vod_remarks"] = "动漫花园 " + (v.get("vod_remarks") or "")
        return vs or []
    if cat.startswith("g:"):
        ext["cateId"] = cat[2:]
    return garden_category(site, tid, pg, ext)


# ----- 双星（star2.cn） -----
def shuangxing_search(site, key, pg):
    html = http_get(site["session"], f"{site['url']}/search/?keyword={quote(key)}&page={pg}")
    return _html_link_parse(site, html)


def shuangxing_category(site, tid, pg, extend):
    html = http_get(site["session"], f"{site['url']}/?page={pg}")
    return _html_link_parse(site, html)


def _html_link_parse(site, html):
    if BeautifulSoup is None:
        return []
    soup = BeautifulSoup(html, "html.parser")
    vods, seen = [], set()
    for a in soup.find_all("a", href=True):
        href = a["href"]
        if href.startswith(("javascript", "#", "mailto")):
            continue
        title = a.get_text(strip=True)
        if not title or len(title) < 4:
            img = a.find("img")
            title = (img.get("alt") or "") if img else ""
        if not title or len(title) < 4:
            continue
        full = _abs(site["url"], href)
        if full in seen or full.rstrip("/") == site["url"]:
            continue
        seen.add(full)
        img = a.find("img")
        vods.append({"vod_id": full, "vod_name": title[:80],
                     "vod_pic": (img.get("src") or img.get("data-src")) if img else "",
                     "vod_remarks": ""})
    return vods[:60]


# ----- Xiuno BBS 论坛站（通用论坛爬虫） -----
BBS_REPLY_TEXTS = ["感谢楼主分享！", "这个资源太棒了！", "已收藏，谢谢！",
                   "不错的资源，支持一下", "楼主辛苦了！", "内容很有用，感谢分享"]
ALERT_SEL = ("div.message > div > div.alert, div.message > div.alert, "
             "div.message > section > div.alert, div.message > h5 > div.alert")


def _bbs_headers(site):
    h = {"Referer": site["url"], "Accept-Language": "zh-CN,zh;q=0.9"}
    h.update(site.get("extra_headers") or {})
    return h


def bbs_category(site, tid, pg, extend):
    cat = (extend or {}).get("cateId") or site["cats"][0]["v"]
    html = http_get(site["session"], f"{site['url']}/forum-{cat}-{pg}.htm",
                    headers=_bbs_headers(site))
    return _bbs_parse(site, html)


def bbs_search(site, key, pg):
    if site.get("search_style") == "path":
        url = f"{site['url']}/search-{quote(key)}-{pg}.htm"
    else:
        url = f"{site['url']}/search.htm?keyword={quote(key)}&page={pg}"
    html = http_get(site["session"], url, headers=_bbs_headers(site))
    return _bbs_parse(site, html)


def _bbs_parse(site, html):
    if BeautifulSoup is None:
        return []
    soup = BeautifulSoup(html, "html.parser")
    vods = []
    for li in soup.select("ul.threadlist > li"):
        if (li.select_one("i") or {}).get("data-placement", "") == "top" if li.select_one("i") else False:
            continue
        a = li.select_one("div > div.subject > a, div > div.style3_subject > a")
        if not a:
            continue
        title = a.get_text(strip=True)
        if not title or "福利" in title:
            continue
        img = li.select_one("a > img")
        pic = img.get("src", "") if img else ""
        if pic and not pic.startswith("http"):
            pic = site["url"] + "/" + pic.lstrip("/")
        vods.append({"vod_id": _abs(site["url"], a.get("href", "")),
                     "vod_name": title, "vod_pic": pic, "vod_remarks": ""})
    return vods[:60]


def _bbs_unlock_and_fetch(site, page_url):
    """回复解锁隐藏内容后返回页面 HTML（无 cookie 时直接返回原页）"""
    html = http_get(site["session"], page_url, timeout=15, headers=_bbs_headers(site))
    if not site.get("extra_headers") or "<立即回复>" not in html:
        return html
    m = re.search(r"thread-(\d+)", page_url)
    if not m:
        return html
    import random
    body = {"doctype": "1", "return_html": "0", "quotepid": "",
            "message": random.choice(BBS_REPLY_TEXTS), "quick_reply_message": "4"}
    h = _bbs_headers(site)
    h["X-Requested-With"] = "XMLHttpRequest"
    try:
        site["session"].post(f"{site['url']}/post-create-{m.group(1)}-1.htm",
                             data=body, headers=h, timeout=15)
        html = http_get(site["session"], page_url, timeout=15, headers=_bbs_headers(site))
    except Exception:
        pass
    return html


def page_detail_pans(site, page_url):
    html = _bbs_unlock_and_fetch(site, page_url)
    text = html
    if BeautifulSoup is not None:
        soup = BeautifulSoup(html, "html.parser")
        alerts = soup.select(ALERT_SEL)
        if alerts:
            parts = []
            for al in alerts:
                for a in al.select("a[href]"):
                    href = a.get("href", "")
                    if "/s/" in href or "/t/" in href:
                        parts.append(href + " " + al.get_text(" ", strip=True))
                parts.append(al.get_text(" ", strip=True))
            text = "\n".join(parts) or html
    # 链接+提取码合并为 ?pwd=
    text = re.sub(r"(https?://[^\s\"'<>]+)[\s\S]{0,30}?提取码[\s:：]*([a-zA-Z0-9]{4})",
                  lambda mm: mm.group(1) + "?pwd=" + mm.group(2), text)
    return _extract_pans(text), html


# ---------------------------------------------------------------------------
# 聚合 Spider
# ---------------------------------------------------------------------------
class Spider(Spider):
    def getDependence(self):
        return []

    def init(self, extend=""):
        try:
            ext = json.loads(extend) if isinstance(extend, str) and extend else (extend or {})
        except Exception:
            ext = {}
        self.uc = UCDrive(ext.get("uc_cookie", "") or ext.get("cookie", ""))
        self.quark = QuarkDrive(ext.get("quark_cookie", "") or ext.get("cookie", ""))
        # 新增：三个免登直链引擎（全部无需账号 cookie）
        self.fj = FeijipanDrive()      # 小飞机网盘
        self.lz = LanzouDrive()        # 蓝奏云
        self.yd = YidongDrive()        # 移动云盘（直链是 HLS m3u8）
        # mode："" = 聚合模式；"uc" = UC免登专站；"quark" = 夸克免登专站；
        #        "uc,quark"（也认 "uc+quark" / "uc quark" / "pan"）= UC+夸克双模式专站；
        #        "fj"/"小飞机"、"lz"/"蓝奏"、"yd"/"139"/"移动" = 对应引擎专站（可与 uc/quark 组合）
        # 按分隔符切成独立词再精确匹配，避免子串误命中（如 "uck" 误开 UC）
        tokens = {x for x in str(ext.get("mode", "")).lower()
                  .replace("+", ",").replace("，", ",").replace(" ", ",").split(",") if x}
        self.mode_pans = set()
        if tokens & {"uc", "pan"}:
            self.mode_pans.add("UC")
        if tokens & {"quark", "pan"}:
            self.mode_pans.add("夸克")
        if tokens & {"fj", "feijipan", "小飞机"}:
            self.mode_pans.add("小飞机")
        if tokens & {"lz", "lanzou", "蓝奏"}:
            self.mode_pans.add("蓝奏")
        if tokens & {"yd", "139", "移动", "移动云盘"}:
            self.mode_pans.add("移动云盘")
        self.pan_only = bool(self.mode_pans)           # 免登专站（任一免登引擎组合）
        self.fast_filter = str(ext.get("fast", "1")) == "1"  # 仅聚合模式"仅UC免登"筛选用；免登专站搜索/推荐恒为强检测
        # 夸克匿名播放始终自动启用本地并发代理，不要求用户配置 accel 开关。
        # 96 线程在两部原盘多轮实测中持续速度高于48；128 没有稳定增益。
        self.accel_on = True
        self.proxy = LocalStreamProxy.instance()
        self.proxy.thread = 96  # 内部固定最佳实测档位；忽略旧配置中的 accel_thread
        self._play_cache = {}  # UC/夸克链接有效性缓存 {url: (可播, 时间戳, TTL)}
        self._warm = {}          # 后台续验的搜索结果缓存 {(key,pg): [vod,...]}，重搜同一关键词直接上榜
        self._slow_cache = {}  # 直链"是否被限速"判定缓存 {url: (slow, 时间戳)}
        self._link_cache = {}  # 详情页UC/夸克链接缓存 {real_id: ({kind: [url,...]}, 时间戳)}
        self.sites = {}
        for s in SITES:
            inst = dict(s)
            inst["session"] = make_session()
            ck = ext.get(f"{s['id']}cookie", "")
            if s["type"] == "bbs" and ck:
                inst["extra_headers"] = {"Cookie": ck}
            inst["url"] = s["site"][0]  # 先用首个镜像，真正请求时才懒探测
            self.sites[s["id"]] = inst

    def getName(self):
        if not self.mode_pans:
            return "网盘"
        return "+".join(sorted(self.mode_pans)) + "免登"

    # ---------- UC免登专站：有效性验证 ----------
    UC_SRC = ["木偶", "玩偶", "多多", "欧歌", "二小", "花卷", "虎斑", "快映", "卡卡"]
    SEARCH_TIMEOUT = 10  # 搜索/分类取候选总时限（秒），慢站直接放弃不再拖全局
    VERIFY_TIMEOUT = 12  # 统一验播时限（秒），时限内验出多少算多少

    @staticmethod
    def _site_dead(site):
        """熔断：探测/请求失败过的站，5 分钟内直接跳过（防止死站每次都拖满超时）"""
        return time.time() < site.get("_dead_until", 0)

    @staticmethod
    def _mark_dead(site, secs=300):
        site["_dead_until"] = time.time() + secs

    def _uc_playable(self, url):
        """UC 匿名链路强检测（完整四级，宁可慢不可漏）：
        ① sharepage/token 分享没过期 ② sharepage/detail 能展开出视频文件
        ③ file/download 匿名能取到直链 ④ 直链 CDN 可连（Range 头探测，带 Referer）
        可播缓存 6h；不可播只缓存 10 分钟（防网络抖动误杀）"""
        ent = self._play_cache.get(url)
        if ent and time.time() - ent[1] < (ent[2] if len(ent) > 2 else 6 * 3600):
            return ent[0]
        ok = False
        try:
            items = self.uc.list_videos(url, limit=1)
            if items:
                it = items[0]
                dl = self.uc.download_url_anon(it["pwd_id"], it["fid"], it["share_fid_token"])
                if dl:
                    ok = self.uc.stream_alive(dl)
        except Exception:
            ok = False
        self._play_cache[url] = (ok, time.time(), 6 * 3600 if ok else 600)
        return ok

    def _quark_playable(self, url):
        """夸克强检测（与 UC 完全对称）：分享未过期 + 匿名展开出视频 + 匿名直链可取 + CDN 头探测可连。
        可播缓存 6h；不可播只缓存 10 分钟（防网络抖动误杀后长期消失）"""
        ent = self._play_cache.get(url)
        if ent and time.time() - ent[1] < (ent[2] if len(ent) > 2 else 6 * 3600):
            return ent[0]
        ok = False
        try:
            items = self.quark.list_videos(url, limit=1)
            if items:
                it = items[0]
                dl = self.quark.download_url_anon(it["pwd_id"], it["fid"], it["share_fid_token"])
                # 不再多跑一次 CDN 头探测：播放时代理有 412 自愈刷新兜底，这里省 ~0.5-1s/候选
                ok = bool(dl)
        except Exception:
            ok = False
        self._play_cache[url] = (ok, time.time(), 6 * 3600 if ok else 600)
        return ok

    def _fj_playable(self, url):
        """小飞机强检测：能列文件 + 能拿到 302 直链"""
        ent = self._play_cache.get(url)
        if ent and time.time() - ent[1] < (ent[2] if len(ent) > 2 else 6 * 3600):
            return ent[0]
        ok = False
        try:
            items = self.fj.list_videos(url, limit=1, timeout=8)
            if items:
                it = items[0]
                rst = self.fj.play(it["fid"], it["link_id"], timeout=8)
                ok = bool(rst.get("url"))
        except Exception:
            ok = False
        self._play_cache[url] = (ok, time.time(), 6 * 3600 if ok else 600)
        return ok

    def _lz_playable(self, url):
        """蓝奏云强检测：能列文件 + 能拿到直链"""
        ent = self._play_cache.get(url)
        if ent and time.time() - ent[1] < (ent[2] if len(ent) > 2 else 6 * 3600):
            return ent[0]
        ok = False
        try:
            items = self.lz.list_videos(url, limit=1, timeout=8)
            if items:
                it = items[0]
                rst = self.lz.play(it["fid"], it["host"], timeout=8)
                ok = bool(rst.get("url"))
        except Exception:
            ok = False
        self._play_cache[url] = (ok, time.time(), 6 * 3600 if ok else 600)
        return ok

    def _yd_playable(self, url):
        """移动云盘强检测：能列文件 + 能拿到 m3u8 直链"""
        ent = self._play_cache.get(url)
        if ent and time.time() - ent[1] < (ent[2] if len(ent) > 2 else 6 * 3600):
            return ent[0]
        ok = False
        try:
            items = self.yd.list_videos(url, limit=1, timeout=8)
            if items:
                it = items[0]
                rst = self.yd.play(it["fid"], it["link_id"], timeout=8)
                ok = bool(rst.get("url"))
        except Exception:
            ok = False
        self._play_cache[url] = (ok, time.time(), 6 * 3600 if ok else 600)
        return ok

    def _playable(self, url, kind):
        """按网盘类型走对应的强检测"""
        if kind == "夸克":
            return self._quark_playable(url)
        if kind == "小飞机":
            return self._fj_playable(url)
        if kind == "蓝奏":
            return self._lz_playable(url)
        if kind == "移动云盘":
            return self._yd_playable(url)
        return self._uc_playable(url)

    def _vod_pan_links(self, site, real_id):
        """取某条目的 UC / 夸克 分享链接（30 分钟缓存）=> {"UC":[...], "夸克":[...]}"""
        ent = self._link_cache.get(real_id)
        if ent and time.time() - ent[1] < 1800:
            return ent[0]
        try:
            t = site["type"]
            if t in ("pansou", "dapanso", "psou", "yunso", "mipan", "qupan", "jike"):
                # 链接型站点：vod_id 本身就是分享链接，直接判类型即可，别再当网页去抓
                links = {"UC": [], "夸克": [], "小飞机": [], "蓝奏": [], "移动云盘": []}
                for kind, rx in PAN_RES:
                    if kind in ("UC", "夸克", "小飞机", "蓝奏", "移动云盘") and rx.search(real_id):
                        links[kind].append(real_id)
            elif t == "kkpan":
                pans, _ = kkpan_detail(site, real_id)
                links = {"UC": pans.get("UC") or [], "夸克": pans.get("夸克") or []}
            elif t in ("webshare", "wogg"):
                pans, _ = maccms_detail_pans(site, real_id)
                links = {"UC": pans.get("UC") or [], "夸克": pans.get("夸克") or [],
                         "小飞机": pans.get("小飞机") or [], "蓝奏": pans.get("蓝奏") or [],
                         "移动云盘": pans.get("移动云盘") or []}
            elif t == "aipan":
                pans, _ = aipan_detail(site, real_id)
                links = {"UC": pans.get("UC") or [], "夸克": pans.get("夸克") or [],
                         "小飞机": pans.get("小飞机") or [], "蓝奏": pans.get("蓝奏") or [],
                         "移动云盘": pans.get("移动云盘") or []}
            else:
                pans, _ = page_detail_pans(site, real_id)
                links = {"UC": pans.get("UC") or [], "夸克": pans.get("夸克") or [],
                         "小飞机": pans.get("小飞机") or [], "蓝奏": pans.get("蓝奏") or [],
                         "移动云盘": pans.get("移动云盘") or []}
        except Exception:
            links = {"UC": [], "夸克": [], "小飞机": [], "蓝奏": [], "移动云盘": []}
        self._link_cache[real_id] = (links, time.time())
        return links

    def _verify_pan(self, site, vods, check_play=True, kinds=("UC",)):
        """只留带（UC/夸克）免登链接的条目；check_play 时进一步验证分享未过期能播"""
        def work(v):
            all_links = self._vod_pan_links(site, v["vod_id"])
            links = []
            for k in kinds:
                links += all_links.get(k) or []
            if not links:
                return False
            if not check_play:
                return True
            # 逐网盘类型试：任一类型能播即算可播
            for k in kinds:
                for u in (all_links.get(k) or [])[:1]:
                    if self._playable(u, k):
                        return True
            return False
        with ThreadPoolExecutor(max_workers=16) as ex:
            keep = list(ex.map(work, vods))
        return [v for v, k in zip(vods, keep) if k]

    def _verify_uc(self, site, vods, check_play=True):
        """只留带 UC 链接的条目；check_play 时进一步验证分享未过期能播"""
        return self._verify_pan(site, vods, check_play=check_play, kinds=("UC",))

    def _verify_mixed(self, vods, check_play=True, timeout=VERIFY_TIMEOUT, workers=16, enough=0):
        """跨站统一验 UC（vods 需带 _sid0 标记站源）。
        旧做法是每个站各自起一个线程池顺序验，慢站会把整轮拖满；
        这里全候选共享一个池 + 全局时限，as_completed 先验完先出，超时直接收尾。
        ★ enough>0（搜索用）：收够 enough 条立即 cancel 剩余 future 返回——
          搜索只要第一屏结果，慢站慢链不再陪跑满全局时限"""
        out = []
        # ★ 聚合模式：五个免登引擎全测（UC/夸克/小飞机/蓝奏/移动云盘）；
        #   任一能播即保留（"或"语义）
        kinds = tuple(sorted(self.mode_pans)) if self.mode_pans else (
            "UC", "夸克", "小飞机", "蓝奏", "移动云盘")
        # 每条候选的强检测次数随网盘类型数线性增长（每类型最多试 2 条链接），
        # 双模式时限同步放大，避免验不完被整体超时砍掉、结果偏少
        timeout = timeout * max(1, len(kinds))
        def work(v):
            return self._verify_one(v, kinds, check_play)
        ex = ThreadPoolExecutor(max_workers=workers)
        try:
            futs = [ex.submit(work, v) for v in vods]
            for f in as_completed(futs, timeout=timeout):
                try:
                    r = f.result()
                    if r is not None:
                        out.append(r)
                except Exception:
                    pass
                if enough and len(out) >= enough:      # ★ 收够即走
                    break
            for f in futs:                              # 没收完的别再白跑
                f.cancel()
        except Exception:
            pass  # as_completed 超时抛 TimeoutError，已验出的照出
        finally:
            ex.shutdown(wait=False)
        return out

    def _verify_one(self, v, kinds, check_play=True):
        """单条候选强检测（_verify_mixed 的工作单元，管线搜索也复用）"""
        site = self.sites.get(v.get("_sid0", ""))
        if not site:
            return None
        try:
            all_links = self._vod_pan_links(site, v["vod_id"])
            links = []
            for k in kinds:
                links += all_links.get(k) or []
            if not links:
                return None
            if not check_play:
                return v
            for k in kinds:
                for u in (all_links.get(k) or [])[:2]:
                    if self._playable(u, k):
                        return v
            return None
        except Exception:
            return None

    def isVideoFormat(self, url):
        return url.lower().endswith(VIDEO_EXT)

    def manualVideoCheck(self):
        return False

    def localProxy(self, params):
        return []

    # ---------- 主页：UC专站=内容分类；聚合=18站胶囊，maccms系带完整筛选 ----------
    UC_CLASSES = [{"type_id": "UC首页", "type_name": "推荐"},
                  {"type_id": "1", "type_name": "电影"}, {"type_id": "2", "type_name": "剧集"},
                  {"type_id": "3", "type_name": "综艺"}, {"type_id": "4", "type_name": "动漫"},
                  {"type_id": "5", "type_name": "纪录片"}, {"type_id": "26", "type_name": "短剧"}]
    # UC 专站分类 → 玩偶(wogg) 的 slug 映射
    WOGG_CAT_MAP = {"1": "1", "2": "2", "3": "3",
                    "4": "4", "5": "5", "26": "26"}

    def _maccms_filter_rows(self, site=None):
        f = FILTERS_WOGG if (site and site["type"] == "wogg") else FILTERS_WEBSHARE
        return [{"key": "cateId", "name": "分类", "value": f["cateId"]},
                {"key": "by", "name": "排序", "value": f["by"]},
                {"key": "class", "name": "类型", "value": f["class"]},
                {"key": "area", "name": "地区", "value": f["area"]},
                {"key": "year", "name": "年份", "value": f["year"]}]

    def homeContent(self, filter):
        if self.pan_only:
            res = {"class": self.UC_CLASSES}
            if filter:
                rows = [r for r in self._maccms_filter_rows() if r["key"] != "cateId"]
                res["filters"] = {c["type_id"]: rows for c in self.UC_CLASSES if c["type_id"] != "UC首页"}
            return res
        classes = []
        for s in SITES:
            classes.append({"type_id": s["id"], "type_name": s["name"]})
        res = {"class": classes}
        if filter:
            filters = {}
            for s in SITES:
                if s["type"] in ("webshare", "wogg"):
                    rows = self._maccms_filter_rows(s)
                    rows.append({"key": "uc", "name": "资源",
                                 "value": [{"n": "全部", "v": "0"}, {"n": "仅UC免登", "v": "1"}]})
                    rows.append({"key": "quark", "name": "夸克",
                                 "value": [{"n": "不限", "v": "0"}, {"n": "仅夸克免登", "v": "1"}]})
                    filters[s["id"]] = rows
                elif s["type"] == "bbs" and s.get("cats"):
                    filters[s["id"]] = [{"key": "cateId", "name": "分类", "value": s["cats"]}]
                elif s["type"] in ("garden", "dmhy", "gardenmix") and s.get("cats"):
                    filters[s["id"]] = [{"key": "cateId", "name": "分类", "value": s["cats"]}]
                elif s["type"] == "zhinan":
                    filters[s["id"]] = [{"key": "cateId", "name": "分类", "value": ZHINAN_CATS}]
            res["filters"] = filters
        return res

    def homeVideoContent(self):
        return {"list": []}

    # ---------- 分类：UC专站按内容分类并行聚合；聚合模式按站点分发 ----------
    def _uc_fetch_site(self, site, tid, pg, extend):
        """单站取一页分类（UC专站用），wogg 走 slug 映射；UC首页 不设 cateId 用站点默认"""
        if self._site_dead(site):
            return site, []
        _ensure_url(site)
        if self._site_dead(site):
            return site, []
        try:
            t = site["type"]
            if t in ("webshare", "wogg"):
                ext = dict(extend or {})
                if str(tid) in self.WOGG_CAT_MAP:
                    ext["cateId"] = self.WOGG_CAT_MAP[str(tid)] if t == "wogg" else str(tid)
                else:
                    ext.pop("cateId", None)
                vods = maccms_category(site, tid, pg, ext)
            elif t == "kkpan":
                vods = kkpan_category(site, tid, pg, extend or {})
            else:
                return site, []
        except Exception:
            self._mark_dead(site)
            vods = []
        return site, vods[:12]

    def categoryContent(self, tid, pg, filter, extend):
        if self.pan_only:
            pool = [self.sites[i] for i in self.UC_SRC if i in self.sites]
            # 推荐/内容分类统一全站并行拉取（推荐旧版轮流单站 → 整页只有木偶一家，已改）
            # 推荐页各站交叉混排，第 1 屏就是多来源；分类页保持原顺序
            ex = ThreadPoolExecutor(max_workers=max(1, len(pool)))
            futs = [ex.submit(self._uc_fetch_site, s, tid, pg, {} if tid == "UC首页" else extend)
                    for s in pool]
            buckets, vods = [], []
            try:
                done, _ = wait(futs, timeout=self.SEARCH_TIMEOUT)
                for f in done:
                    try:
                        site, vs = f.result()
                        for v in vs:
                            v["_sid0"] = site["id"]
                        if vs:
                            buckets.append(vs)
                    except Exception:
                        pass
            finally:
                ex.shutdown(wait=False)
            if tid == "UC首页":
                while buckets:
                    rest = []
                    for b in buckets:
                        vods.append(b.pop(0))
                        if b:
                            rest.append(b)
                    buckets = rest
            else:
                for b in buckets:
                    vods.extend(b)
            if not vods:
                return {"list": [], "page": int(pg or 1), "pagecount": 1, "limit": 90, "total": 0}
            # 跨站统一验播：共享线程池 + 全局时限，先验完先出，慢站不再拖满整轮
            # 分类/推荐首载全冷（链接缓存、验播缓存都空），16 线程 × 12s 验不完 → 首屏空、要手动刷新；
            # 这里把并发提到 32，时限按候选数自适应（封顶 20s），首载一次出齐
            vt = min(20, max(self.VERIFY_TIMEOUT, len(vods) // 6))
            ok_vods = self._verify_mixed(vods, check_play=True, timeout=vt, workers=32)
            for v in ok_vods:
                sid = v.pop("_sid0", "")
                v["vod_id"] = f"{sid}@{v['vod_id']}"
                self._tag_title(v)
                v["vod_remarks"] = f"{sid} | {v.get('vod_remarks', '')}".strip(" |")
            return {"list": ok_vods, "page": int(pg or 1), "pagecount": 999, "limit": 90, "total": 999999}
        site = self.sites.get(tid)
        if not site:
            return {"list": []}
        _ensure_url(site)
        try:
            t = site["type"]
            if t in ("webshare", "wogg"):
                vods = maccms_category(site, tid, pg, extend or {})
            elif t == "kkpan":
                vods = kkpan_category(site, tid, pg, extend or {})
            elif t == "jike":
                vods = jike_category(site, tid, pg, extend or {})
            elif t == "aipan":
                vods = aipan_category(site, tid, pg, extend or {})
            elif t == "zhinan":
                vods = zhinan_category(site, tid, pg, extend or {})
            elif t == "shuangxing":
                vods = shuangxing_category(site, tid, pg, extend or {})
            elif t == "garden":
                vods = garden_category(site, tid, pg, extend or {})
            elif t == "dmhy":
                vods = dmhy_category(site, tid, pg, extend or {})
            elif t == "gardenmix":
                vods = gardenmix_category(site, tid, pg, extend or {})
            elif t == "bbs":
                vods = bbs_category(site, tid, pg, extend or {})
            elif t == "pomo":
                vods = pomo_category(site, tid, pg, extend or {})
            else:
                vods = []
        except Exception:
            vods = []
        # "仅UC免登"筛选：默认只查有无 UC 链接（快）；fast=0 时逐条试播（准但慢）
        ext = extend or {}
        if site["type"] in ("webshare", "wogg", "kkpan") and vods:
            if str(ext.get("uc")) == "1":
                vods = self._verify_pan(site, vods, check_play=not self.fast_filter, kinds=("UC",))
            if str(ext.get("quark")) == "1":
                vods = self._verify_pan(site, vods, check_play=not self.fast_filter, kinds=("夸克",))
        for v in vods:
            v["vod_id"] = f"{site['id']}@{v['vod_id']}"
            self._tag_title(v)
        return {"list": vods, "page": pg, "pagecount": 999, "limit": 90, "total": 999999}

    # ---------- 搜索：一次搜全部站，带总时限，慢站直接放弃 ----------
    def _site_search(self, site, key, pg):
        """按站点类型分发搜索（不验证、不标记）"""
        t = site["type"]
        if t in ("webshare", "wogg"):
            return maccms_search(site, key, pg)
        if t == "kkpan":
            return kkpan_search(site, key, pg)
        if t == "jike":
            return jike_search(site, key, pg)
        if t == "aipan":
            return aipan_search(site, key, pg)
        if t == "qupan":
            return qupan_search(site, key, pg)
        if t == "pansou":
            return pansou_search(site, key, pg)
        if t == "dapanso":
            return dapanso_search(site, key, pg)
        if t == "psou":
            return psou_search(site, key, pg)
        if t == "yunso":
            return yunso_search(site, key, pg)
        if t == "mipan":
            return mipan_search(site, key, pg)
        if t == "zhinan":
            return zhinan_search(site, key, pg)
        if t == "shuangxing":
            return shuangxing_search(site, key, pg)
        if t == "gardenmix":
            return gardenmix_search(site, key, pg)
        if t == "garden":
            return garden_search(site, key, pg)
        if t == "dmhy":
            return dmhy_search(site, key, pg)
        if t == "bbs":
            return bbs_search(site, key, pg)
        if t == "pomo":
            return pomo_search(site, key, pg)
        return []

    @staticmethod
    def _tag_title(v):
        """剧名编进 vod_id（仅网盘直链型）：历史/收藏只存 vod_id，
        重启后 detailContent 从 _t= 参数还原剧名，不靠会消失的内存缓存"""
        u = v.get("vod_id", "")
        t = (v.get("vod_name") or "").strip()
        if not t or t.startswith("http") or "_t=" in u:
            return
        if not any(rx.search(u) for _, rx in PAN_RES):
            return
        v["vod_id"] = u + ("&" if "?" in u else "?") + "_t=" + quote(t, safe="")

    def searchContent(self, key, quick, pg="1"):
        if self.pan_only:
            # UC专站搜索：边搜边验管线——搜索线程产出候选直接进队列，
            # 验播线程池立刻开验，不预设结果上限：全部验完/搜完才返回，全局死线(20s)兜底。
            # 旧两段式：取候选10s + 验播10s 串行叠加 ≈ 20s；管线后搜索/验播重叠，且验播缓存(6h)让重搜秒出
            kinds = tuple(sorted(self.mode_pans)) if self.mode_pans else (
                "UC", "夸克", "小飞机", "蓝奏", "移动云盘")
            warm_key = (str(key), str(pg))
            pre = self._warm.pop(warm_key, [])
            # 兜底死线 20s：一次把能验的全验完再返回；没验完的仍转后台续验（_warm），重搜同关键词全量上榜且 3s 快速补新。
            # 有后台续验的存货时只快速补新，3s 即可
            deadline = time.time() + (3 if pre else 20)
            cand_q = _queue.Queue()
            stop = threading.Event()
            ok, ok_lock = [], threading.Lock()

            def fetch(site):
                if stop.is_set() or self._site_dead(site):
                    return
                _ensure_url(site)
                if stop.is_set():
                    return
                try:
                    vods = self._site_search(site, key, pg)
                except Exception:
                    self._mark_dead(site)
                    return
                for v in vods[:12]:
                    v["_sid0"] = site["id"]
                    cand_q.put(v)

            def verify():
                while not stop.is_set():
                    try:
                        v = cand_q.get(timeout=0.3)
                    except _queue.Empty:
                        continue
                    try:
                        r = self._verify_one(v, kinds, check_play=True)
                    except Exception:
                        r = None
                    if r is not None:
                        with ok_lock:
                            ok.append(r)

            def _post(v):
                """统一后处理：站名前缀 vod_id + 剧名编码 + 备注"""
                sid = v.pop("_sid0", "")
                v["vod_id"] = f"{sid}@{v['vod_id']}"
                self._tag_title(v)
                v["vod_remarks"] = f"{sid} | {v.get('vod_remarks', '')}".strip(" |")
                return v

            sex = ThreadPoolExecutor(max_workers=max(1, len(self.sites)))
            vex = ThreadPoolExecutor(max_workers=32)
            futs = [sex.submit(fetch, s) for s in self.sites.values()]
            vfuts = [vex.submit(verify) for _ in range(32)]
            while time.time() < deadline:
                if all(f.done() for f in futs) and cand_q.empty():
                    break                       # 全部搜完+验完
                time.sleep(0.2)
            finished = all(f.done() for f in futs) and cand_q.empty()
            stop.set()
            sex.shutdown(wait=False)
            vex.shutdown(wait=False)
            res = pre + [_post(v) for v in ok]
            # ★ 接着验接着搜：时限到了没验完的候选，后台继续验完存 _warm，
            #   同一关键词再搜时全量上榜（配合 6h 验播缓存，重搜基本秒出）
            if not finished:
                snap = len(ok)
                def _harvest():
                    for f in futs:
                        try:
                            f.result()
                        except Exception:
                            pass
                    rest = []
                    while True:                 # 收走队列里还没验的
                        try:
                            rest.append(cand_q.get(timeout=0.5))
                        except _queue.Empty:
                            break
                    time.sleep(0.5)             # 等 verify 线程把最后几条写入 ok
                    extra = ok[snap:]
                    if rest:
                        with ThreadPoolExecutor(max_workers=16) as ex2:
                            f2 = [ex2.submit(self._verify_one, v, kinds, True) for v in rest]
                            for f in as_completed(f2):
                                try:
                                    r = f.result()
                                    if r is not None:
                                        extra.append(r)
                                except Exception:
                                    pass
                    extra = [_post(v) for v in extra]
                    if extra:
                        self._warm[warm_key] = extra
                threading.Thread(target=_harvest, daemon=True).start()
            return {"list": res}
        def do(site):
            if self._site_dead(site):
                return []
            _ensure_url(site)
            try:
                vods = self._site_search(site, key, pg)
                for v in vods:
                    v["vod_id"] = f"{site['id']}@{v['vod_id']}"
                    self._tag_title(v)
                    v["vod_remarks"] = f"{site['id']} | {v.get('vod_remarks', '')}".strip(" |")
                return vods
            except Exception:
                self._mark_dead(site)
                return []
        return {"list": self._run_parallel(list(self.sites.values()), do, self.SEARCH_TIMEOUT)}

    @staticmethod
    def _run_parallel(items, fn, timeout):
        """并行执行 fn(item)，timeout 秒内没收完的慢任务直接丢弃"""
        merged = []
        ex = ThreadPoolExecutor(max_workers=max(1, len(items)))
        try:
            futs = [ex.submit(fn, it) for it in items]
            done, _ = wait(futs, timeout=timeout)
            for f in done:
                try:
                    merged.extend(f.result())
                except Exception:
                    pass
        finally:
            ex.shutdown(wait=False)
        return merged

    def _pushed_folder_name(self, kind, link):
        """推送裸分享时读取根目录中的文件夹名；没有文件夹则交给原文件名兜底。"""
        try:
            drive = self.quark if kind == "夸克" else self.uc
            match = drive.SHARE_RE.search(link or "")
            if not match:
                return ""
            pwd_id, passcode = match.group(1), match.group(2) or ""
            stoken = drive._get_stoken(pwd_id, passcode)
            if not stoken:
                return ""
            pr = "ucpro" if kind == "夸克" else "UCBrowser"
            url = (f"{drive.PC_API}/share/sharepage/detail?pr={pr}&fr=pc"
                   f"&pwd_id={pwd_id}&stoken={quote(stoken)}&pdir_fid=0"
                   "&force=0&_page=1&_size=50&_sort=file_type:asc,file_name:asc")
            if kind == "夸克":
                response = drive.session.get(url, headers=drive._headers(), timeout=10)
            else:
                response = requests.get(url, headers=drive._headers_common(), timeout=10)
            items = ((response.json().get("data") or {}).get("list") or [])
            for item in items:
                if item.get("dir") and item.get("file_name"):
                    return item["file_name"].strip()
        except Exception:
            pass
        return ""

    # ---------- 详情：通用网盘链接提取 + UC 展开 ----------
    def detailContent(self, array):
        if not array:
            return {"list": []}
        vod_id = array[0]
        if "@" not in vod_id:
            # 推送的原始分享链接：直接当网盘链接展开（UC 免登直链）
            pans = {}
            for name, rx in PAN_RES:
                if rx.search(vod_id):
                    pans[name] = [vod_id]
            if not pans:
                # 非网盘直链：照 jar 的 Push 站，给 直连/嗅探/解析 三条线路
                return {"list": [{"vod_id": vod_id, "vod_name": vod_id, "vod_pic": "",
                                  "vod_play_from": "直连$$$嗅探$$$解析",
                                  "vod_play_url": f"播放${vod_id}$$$播放${vod_id}$$$播放${vod_id}"}]}
            title = ""
            for kind in ("夸克", "UC"):
                if pans.get(kind):
                    title = self._pushed_folder_name(kind, pans[kind][0])
                    if title:
                        break
            return {"list": [self._build_vod(vod_id, title or vod_id, "", "", pans)]}
        sid, real_id = vod_id.split("@", 1)
        # vod_id 尾部的 _t= 是搜索时编码进去的剧名（历史/收藏重启后还原用）；剥掉再给引擎
        mtag = re.search(r"[?&]_t=([^&]*)$", real_id)
        tagged = unquote(mtag.group(1)) if mtag else ""
        if mtag:
            real_id = real_id[:mtag.start()]
        site = self.sites.get(sid)
        if not site:
            return {"list": []}
        _ensure_url(site)
        try:
            t = site["type"]
            if t in ("webshare", "wogg"):
                pans, raw_html = maccms_detail_pans(site, real_id)
                soup = BeautifulSoup(raw_html, "html.parser") if BeautifulSoup else None
                title = (soup.select_one("h1") or soup.select_one("title")).get_text(strip=True) if soup else ""
                pic = ""
                content = ""
                if soup:
                    img = soup.select_one(".module-item-pic img") or soup.select_one(".video-cover img")
                    if img:
                        pic = img.get("data-src") or img.get("src", "")
                    info = soup.select_one(".module-info-introduction-content") or soup.select_one(".vod_content")
                    content = info.get_text(strip=True) if info else ""
            elif t == "kkpan":
                pans, content = kkpan_detail(site, real_id)
                title, pic = content, ""
            elif t == "aipan":
                pans, content = aipan_detail(site, real_id)
                title, pic = "", ""
            elif t == "gardenmix":
                if real_id.startswith("dmhy::"):
                    pans, title, content = dmhy_detail(_mix_dmhy_site(site), real_id[6:])
                else:
                    pans, title, content = garden_detail(site, real_id)
                pic = _garden_poster(title) if title else ""
            elif t == "dmhy":
                pans, title, content = dmhy_detail(site, real_id)
                pic = _garden_poster(title) if title else ""
            elif t in ("jike", "qupan", "mipan", "pansou", "dapanso", "psou", "yunso"):
                pans = {}
                for name, rx in PAN_RES:
                    if rx.search(real_id):
                        pans[name] = [real_id]
                # 剧名：①vod_id 里的 _t 编码（历史/收藏回放）②搜索缓存；都 miss 交给 _build_vod 文件名兜底
                title, pic, content = tagged or _LINK_TITLES.get(real_id, ""), "", ""
            elif t == "pomo":
                pans, title, pic, content = pomo_detail(site, real_id)
            else:  # bbs / zhinan / shuangxing：详情页通用正则
                pans, raw_html = page_detail_pans(site, real_id)
                title, pic, content = "", "", ""
                if BeautifulSoup is not None:
                    soup = BeautifulSoup(raw_html, "html.parser")
                    h = soup.select_one("h4") or soup.select_one("h1") or soup.select_one("title")
                    title = h.get_text(strip=True) if h else ""
                    if "权限不足" in raw_html or "立即登录" in raw_html:
                        content = f"该站点需要登录账号，请在 ext 中配置 {sid}cookie"
            if not pans:
                return {"list": [{"vod_id": vod_id, "vod_name": title or sid,
                                  "vod_play_from": "提示",
                                  "vod_play_url": "未找到网盘链接$none"}]}
            return {"list": [self._build_vod(vod_id, title, pic, content, pans)]}
        except Exception:
            return {"list": []}

    # ---------- 选集显示名：跟随剧名 + 集数 + 清晰度 + 文件大小 ----------
    @staticmethod
    def _fmt_size(sz):
        try:
            sz = int(sz or 0)
        except Exception:
            sz = 0
        if sz >= 1073741824:
            return f"{sz / 1073741824:.1f}G"
        if sz > 0:
            return f"{sz / 1048576:.0f}M"
        return ""

    _EP_NUM_RES = [
        re.compile(r"[Ss]\d{1,2}[Ee](\d{1,3})"),      # S01E06
        re.compile(r"\b[Ee][Pp]?(\d{1,3})\b"),        # E06 / EP06
        re.compile(r"第\s*(\d{1,3})\s*[集期话回]"),     # 第6集
        re.compile(r"^(\d{1,3})[ ._\-]"),             # 01 4K / 06.xxx
        re.compile(r"\[(\d{1,3})\]"),                 # [06]
    ]

    def _ep_suffix(self, fname, size=0, name=""):
        """剧集显示名后缀：清晰度 + 体积（" 1080p · 1.2G"）；名字里已有清晰度就不重复加"""
        base = re.sub(r"\.[a-zA-Z0-9]{2,4}$", "", fname or "").strip() or ""
        mq = re.search(r"4320p|2160p|1080p|720p|[48][Kk]", base)
        q = ""
        if mq:
            q = {"2160P": "4K", "4320P": "8K"}.get(mq.group(0).upper(), mq.group(0))
        parts = []
        if q and q not in (name or ""):
            parts.append(q)
        sz = self._fmt_size(size)
        if sz:
            parts.append(sz)
        me = re.search(r"\.([a-zA-Z0-9]{2,4})$", (fname or "").strip())
        if me:
            parts.append(me.group(1).upper())    # 文件格式上屏（MKV/MP4…）
        return "·".join(parts)                   # 紧贴分隔：第17集4K·983M·MKV

    def _ep_display(self, title, fname, idx, size=0, num=None):
        """长英文发布名不直接上屏：能识别集数就显示"剧名 第N集"；中文短名保留去扩展名；末尾附大小
        ★ num：显式集号（夸克线路对齐 UC 线路时传入）；不给就从文件名猜、猜不出按序号"""
        # ISO 仍用“第NN集＋大小·ISO”，但集号以自身文件名为准，不能按列表位置重排。
        if re.search(r"\.iso$", (fname or "").strip(), re.I):
            iso_base = re.sub(r"\.[a-zA-Z0-9]{2,4}$", "", fname or "").strip()
            iso_num = None
            if re.fullmatch(r"\d{1,3}", iso_base):
                iso_num = int(iso_base)
            else:
                for rx in self._EP_NUM_RES:
                    match = rx.search(iso_base)
                    if match:
                        iso_num = int(match.group(1))
                        break
            if iso_num is not None:
                num = iso_num
        base = re.sub(r"\.[a-zA-Z0-9]{2,4}$", "", fname or "").strip() or (fname or "")
        if (title or "").startswith("http"):
            title = ""
        if num is None:
            for rx in self._EP_NUM_RES:
                m = rx.search(base)
                if m:
                    num = int(m.group(1))
                    break
        if num is not None:
            name = f"第{num:02d}集"          # 剧集只显示集数，不带剧名
        elif re.search(r"[\u4e00-\u9fff]", base) and len(base) <= 24:
            name = base
        elif title:
            name = title if idx == 1 else f"{title} {idx:02d}"
        else:
            name = base[:20]
        name += self._ep_suffix(fname, size, name)
        return name.replace("$", " ").replace("#", " ").strip()

    def _ep_num(self, fname, idx):
        """从文件名认集数；认不出按序号（统一"第NN集"）"""
        base = re.sub(r"\.[a-zA-Z0-9]{2,4}$", "", fname or "").strip() or ""
        for rx in self._EP_NUM_RES:
            m = rx.search(base)
            if m:
                return int(m.group(1))
        return idx

    def _build_vod(self, vod_id, title, pic, content, pans):
        uc_lines, quark_lines = [], []
        uc_ref = []          # 主 UC 线路的【集号】序列（夸克线路按它对齐显示）
        first_fnames = []    # 第一条有效链接的前几个文件名：title 是链接/空时用来兜底剧名
        # UC 展开（全部链接，后面按集数排序，剧情更全的排最前）
        for link in pans.get("UC", []):
            try:
                items = self.uc.list_videos(link, limit=500)
            except Exception:
                items = []
            if items:
                if not first_fnames:
                    first_fnames = [it["file_name"] for it in items[:5]]
                eps = [f"{self._ep_display(title, it['file_name'], i + 1, it.get('size'))}$"
                       f"{it['file_name']}__{it['fid']}+{it['pwd_id']}+{it['share_fid_token']}"
                       for i, it in enumerate(items)]
                uc_lines.append((len(eps), "#".join(eps)))
                nums = [self._ep_num(it["file_name"], i + 1) for i, it in enumerate(items)]
                if len(nums) > len(uc_ref):
                    uc_ref = nums
        # 夸克展开（免登直链，与 UC 同构）
        # ★ 显示名跟 UC 主线路【逐集对齐】：集号用 UC 的（"第01集"这种），
        #   清晰度/体积用夸克自己文件的（两条线路在 App 里看起来一模一样，只差体积）
        for link in pans.get("夸克", []):
            try:
                items = self.quark.list_videos(link, limit=500)
            except Exception:
                items = []
            if items:
                if not first_fnames:
                    first_fnames = [it["file_name"] for it in items[:5]]
                eps = []
                for i, it in enumerate(items):
                    num = uc_ref[i] if i < len(uc_ref) else self._ep_num(it["file_name"], i + 1)
                    lb = self._ep_display(title, it["file_name"], i + 1, it.get("size"), num=num)
                    eps.append(f"{lb}$Q~{it['file_name']}__{it['fid']}+{it['pwd_id']}"
                               f"+{it['share_fid_token']}")
                quark_lines.append((len(eps), "#".join(eps)))
        # ===== 新增：小飞机 / 蓝奏云 / 移动云盘 三条免登线路 =====
        # ★ 三个引擎【并行】展开：串行会被移动云盘的多层下钻拖到 30s，详情页会卡死
        fj_lines, lz_lines, yd_lines = [], [], []

        def _retry(fn, n=2):
            """★ 这几家 API 对【同 IP 高频/并发】敏感（实测并发 3 次会失败 1 次）⇒ 失败重试"""
            for i in range(n + 1):
                try:
                    r = fn()
                    if r:
                        return r
                except Exception:
                    pass
                if i < n:
                    time.sleep(0.8)
            return []

        def _expand_fj(link):
            return _retry(lambda: self.fj.list_videos(link, limit=200))

        def _expand_lz(link):
            return _retry(lambda: self.lz.list_videos(link, limit=200))

        def _expand_yd(link):
            return _retry(lambda: self.yd.list_videos(link, limit=200, depth=4))

        jobs = []
        for link in pans.get("小飞机", []):
            jobs.append(("FJ", link))
        for link in pans.get("蓝奏", []):
            jobs.append(("LZ", link))
        for link in pans.get("移动云盘", []):
            jobs.append(("YD", link))
        if jobs:
            # ★ 串行展开（不并发）：这几家 API 对同 IP 并发敏感，
            #   并发时会整片失败；靠"限深限广"把总耗时压到 5s 内
            results = []
            for kind, link in jobs:
                if kind == "FJ":
                    results.append(_expand_fj(link))
                elif kind == "LZ":
                    results.append(_expand_lz(link))
                else:
                    results.append(_expand_yd(link))
            for (kind, _link), items in zip(jobs, results):
                if not items:
                    continue
                if not first_fnames:
                    first_fnames = [it["file_name"] for it in items[:5]]
                if kind == "FJ":
                    eps = [f"{self._ep_display(title, it['file_name'], i + 1, it.get('size'))}$"
                           f"F~{it['file_name']}__{it['fid']}+{it['link_id']}"
                           for i, it in enumerate(items)]
                    fj_lines.append((len(eps), "#".join(eps)))
                elif kind == "LZ":
                    eps = [f"{self._ep_display(title, it['file_name'], i + 1, it.get('size'))}$"
                           f"L~{it['file_name']}__{it['fid']}+{it['host']}"
                           for i, it in enumerate(items)]
                    lz_lines.append((len(eps), "#".join(eps)))
                else:
                    eps = [f"{self._ep_display(title, it['file_name'], i + 1, it.get('size'))}$"
                           f"Y~{it['file_name']}__{it['fid']}+{it['link_id']}"
                           for i, it in enumerate(items)]
                    yd_lines.append((len(eps), "#".join(eps)))
        play_from, play_url = [], []
        # 集数多的线路排前面（剧情更全），线路名带集数
        for i, (cnt, urls) in enumerate(sorted(uc_lines, key=lambda x: -x[0])):
            play_from.append(f"UC无限{cnt}集#{i + 1}")
            play_url.append(urls)
        for i, (cnt, urls) in enumerate(sorted(quark_lines, key=lambda x: -x[0])):
            play_from.append(f"夸克无限{cnt}集#{i + 1}")
            play_url.append(urls)
        for i, (cnt, urls) in enumerate(sorted(fj_lines, key=lambda x: -x[0])):
            play_from.append(f"小飞机{cnt}集#{i + 1}")
            play_url.append(urls)
        for i, (cnt, urls) in enumerate(sorted(lz_lines, key=lambda x: -x[0])):
            play_from.append(f"蓝奏云{cnt}集#{i + 1}")
            play_url.append(urls)
        for i, (cnt, urls) in enumerate(sorted(yd_lines, key=lambda x: -x[0])):
            play_from.append(f"移动云盘{cnt}集#{i + 1}")
            play_url.append(urls)
        # 百度/迅雷/天翼/阿里/移动 均需登录转存，不支持免登直链，直接不出线路
        if not play_from:
            play_from, play_url = ["提示"], ["UC/夸克分享已失效（或仅有百度等需登录网盘），请返回换一条$none"]
        if not title or title.startswith("http"):
            # 链接站缓存/tag 都 miss（老历史记录）：文件名兜底，任何情况不显示链接
            title = _best_show_name(first_fnames) or title or "网盘资源"
        return {"vod_id": vod_id, "vod_name": title, "vod_pic": pic, "vod_content": content,
                "vod_play_from": "$$$".join(play_from), "vod_play_url": "$$$".join(play_url)}

    # ---------- 播放：夸克（直链 + 单连接限速加速） ----------
    def _slow_link(self, url, headers, probe=98304, budget=0.35):
        """探这条直链是不是被限速：96KB 用时 > 0.35s 即视为慢（游客直链约 1s）
        ★ 判定结果缓存 30 分钟：否则 CDN 缓存命中会让第二次探测变快、误判成"不慢"，
          于是播放器又拿到裸直链（还是 0.1MB/s），等于加速时有时无。"""
        ent = self._slow_cache.get(url)
        if ent and time.time() - ent[1] < 1800:
            return ent[0]
        slow = True   # 默认按"慢"处理：探测失败/异常状态时走代理更稳，裸直链 0.1MB/s 必卡死
        try:
            h = dict(headers)
            h["Range"] = "bytes=0-%d" % (probe - 1)
            t0 = time.time()
            r = requests.get(url, headers=h, stream=True, timeout=(6, 10))
            if r.status_code not in (200, 206):
                # 403/412 等错误页会瞬间"下载"完；不判状态码会被误当成快链，把坏裸链给播放器
                try:
                    r.close()
                except Exception:
                    pass
            else:
                got = 0
                for c in r.iter_content(32768):
                    if not c:
                        continue
                    got += len(c)
                    if got >= probe:
                        break
                try:
                    r.close()
                except Exception:
                    pass
                slow = got > 0 and (time.time() - t0) > budget
        except Exception:
            pass
        self._slow_cache[url] = (slow, time.time())
        return slow

    def _proxy_alive(self, sid, timeout=5):
        """本地代理自检：走一遍 /probe/<sid>，不通就不把代理地址给播放器。
        代理是本机无状态服务，自检通过后 5 分钟内直接信任——否则每换一集都白等一次回源探测"""
        if time.time() - getattr(self, "_proxy_ok_at", 0) < 300:
            return True
        try:
            url = "%s/probe/%s" % (self.proxy.base_url(), sid)
            s = requests.Session()
            s.trust_env = False          # 别走系统代理
            r = s.get(url, timeout=timeout, stream=True)
            ok = r.status_code == 200
            try:
                r.close()
            except Exception:
                pass
            if ok:
                self._proxy_ok_at = time.time()
            return ok
        except Exception:
            return False

    def _quark_fresh_link(self, pwd_id, fid, fid_token=None):
        """拿一条【当前匿名会话有效】的夸克直链 + 对应请求头 => (url, headers, size)。
        不给 fid_token（或已失效）时自动重列分享换新 token——实测分享 token 与匿名会话绑定，
        会话轮换后旧 token 必 403(41020)，重列是唯一可靠的刷新方式"""
        info = self.quark.download_info(pwd_id, fid, fid_token) if fid_token else {}
        if not info:
            try:
                for it in self.quark.list_videos("https://pan.quark.cn/s/%s" % pwd_id, limit=300):
                    if it.get("fid") == fid:
                        info = self.quark.download_info(pwd_id, fid, it["share_fid_token"])
                        break
            except Exception:
                pass
        dl = (info or {}).get("url") or ""
        if not dl:
            return "", {}, 0
        h = {"User-Agent": PC_UA, "Accept-Encoding": "identity",
             "Referer": "https://pan.quark.cn"}
        if self.quark.cookie:
            ck = self.quark.cookie_header()
            if ck:
                h["Cookie"] = ck
        return dl, h, int((info or {}).get("size") or 0)

    def _quark_play(self, pwd_id, fid, fid_token):
        """夸克免登播放：拿直链 → 判是否被限速 → 慢则改走本地并发代理（多连接叠加限速）
        ★ 夸克游客直链实测单连接恒定 0.10MB/s，12 连接 ≈ 1.2MB/s（对齐 jar 的 thread/chunksize 方案）
        ★ share_fid_token 与匿名会话绑定：会话换了/过期了会 403(41020)，
           这里自动重新列一次分享拿新的 token 再试
        ★ 任何异常或代理自检不过都回退裸直链，保证至少能播"""
        dl, headers, size = self._quark_fresh_link(pwd_id, fid, fid_token)
        if not dl:
            return {"parse": 0, "msg": "夸克直链获取失败，请重试或换集"}
        direct = {"parse": 0, "url": dl, "header": headers}
        if not self.accel_on:
            return direct
        try:
            # 游客直链实测恒定 0.10MB/s：无 cookie 时不必每集再探（省 ~1s），直接走并发代理；
            # 配了 quark_cookie（会员）链接快慢不一，才需要探测决定走不走代理
            if self.quark.cookie and not self._slow_link(dl, headers):
                return direct              # 本来就快，别多绕一层
            # ★ 匿名会话 cookie 会过期（CDN 412）：给代理挂刷新回调，
            #   拉块 403/412 时自动重列分享换新直链+新 cookie 续播（否则播放器永远 1Kb/s 转圈）
            refresh = lambda: self._quark_fresh_link(pwd_id, fid)[:2]
            sid = self.proxy.register(dl, headers, size, refresh=refresh)
            if not sid:
                return direct
            if not self._proxy_alive(sid):
                return direct
            return {"parse": 0, "url": "%s/s/%s" % (self.proxy.base_url(), sid),
                    "header": {"User-Agent": PC_UA}}
        except Exception:
            return direct

    @staticmethod
    def _with_iso_format(result, file_name=""):
        """与 JAR 的夸克/UC 规则一致：ISO 原盘必须显式声明 video/x-iso。
        普通视频不增加 format，避免改变现有 MKV/MP4 的播放器选择和解封装行为。"""
        if result and result.get("url") and re.search(r"\.iso(?:$|[?#])", str(file_name or ""), re.I):
            result["format"] = "video/x-iso"
        return result

    # ---------- 播放：UC 三级回退 ----------
    def playerContent(self, flag, play_id, vipFlags):
        # 推送直链的三条线路（对齐 jar Push 站）
        if flag == "直连":
            return self._with_iso_format({"parse": 0, "url": play_id}, play_id)
        if flag == "嗅探":
            return {"parse": 1, "url": play_id}
        if flag == "解析":
            return {"parse": 2, "jx": 1, "url": play_id}
        if play_id.startswith("http"):
            # 推送的裸分享链接：UC 自己展开直接播，其余提示需登录
            if re.search(r"https?://drive\.uc\.cn/s/", play_id):
                try:
                    items = self.uc.list_videos(play_id)
                except Exception:
                    items = []
                if items:
                    it = items[0]
                    rst = self.uc.play_anonymous(it["pwd_id"], it["fid"], it["share_fid_token"])
                    return self._with_iso_format(rst, it.get("file_name"))
                return {"parse": 0, "msg": "UC分享解析失败，请重试"}
            if re.search(r"https?://pan\.quark\.cn/s/", play_id):
                try:
                    items = self.quark.list_videos(play_id)
                except Exception:
                    items = []
                if items:
                    it = items[0]
                    rst = self._quark_play(it["pwd_id"], it["fid"], it["share_fid_token"])
                    return self._with_iso_format(rst, it.get("file_name"))
                return {"parse": 0, "msg": "夸克分享解析失败，请重试"}
            if FeijipanDrive.SHARE_RE.search(play_id):
                try:
                    items = self.fj.list_videos(play_id, limit=1)
                    if items:
                        it = items[0]
                        rst = self.fj.play(it["fid"], it["link_id"])
                        return self._with_iso_format(rst, it.get("file_name"))
                except Exception:
                    pass
                return {"parse": 0, "msg": "小飞机分享解析失败，请重试"}
            if LanzouDrive.SHARE_RE.search(play_id):
                try:
                    items = self.lz.list_videos(play_id, limit=1)
                    if items:
                        it = items[0]
                        rst = self.lz.play(it["fid"], it["host"])
                        return self._with_iso_format(rst, it.get("file_name"))
                except Exception:
                    pass
                return {"parse": 0, "msg": "蓝奏云分享解析失败，请重试"}
            if YidongDrive.SHARE_RE.search(play_id):
                try:
                    items = self.yd.list_videos(play_id, limit=1)
                    if items:
                        it = items[0]
                        rst = self.yd.play(it["fid"], it["link_id"])
                        return self._with_iso_format(rst, it.get("file_name"))
                except Exception:
                    pass
                return {"parse": 0, "msg": "移动云盘分享解析失败，请重试"}
            return {"parse": 0, "msg": "该网盘需登录，暂不支持免登播放"}
        if play_id.endswith(".htm") or "分享$" in flag + play_id or play_id == "none":
            return {"parse": 0, "msg": "该分享解析失败或为需登录网盘，请重试或换线路"}
        if play_id.startswith("Q~"):
            # 夸克免登：Q~name__fid+pwd_id+fid_token（与 UC 同构，仅前缀区分）
            try:
                rest = play_id[2:]
                head, pwd_id, fid_token = rest.rsplit("+", 2)
                file_name = head.split("__", 1)[0] if "__" in head else ""
                fid = head.split("__", 1)[-1] if "__" in head else head
                rst = self._quark_play(pwd_id, fid, fid_token)
                if rst.get("url"):
                    return self._with_iso_format(rst, file_name)
                return {"parse": 0, "msg": "夸克无限线路获取失败，请重试或换集"}
            except Exception as e:
                return {"parse": 0, "msg": f"夸克解析失败: {e}"}
        if play_id.startswith("F~"):
            # 小飞机免登：F~name__fileId+shareId
            try:
                head, link_id = play_id[2:].rsplit("+", 1)
                file_name = head.split("__", 1)[0] if "__" in head else ""
                fid = head.split("__", 1)[-1] if "__" in head else head
                rst = self.fj.play(fid, link_id)
                if rst.get("url"):
                    return self._with_iso_format(rst, file_name)
                return {"parse": 0, "msg": "小飞机线路获取失败，请重试或换集"}
            except Exception as e:
                return {"parse": 0, "msg": f"小飞机解析失败: {e}"}
        if play_id.startswith("L~"):
            # 蓝奏云免登：L~name__fileId+host
            try:
                head, host = play_id[2:].rsplit("+", 1)
                file_name = head.split("__", 1)[0] if "__" in head else ""
                fid = head.split("__", 1)[-1] if "__" in head else head
                rst = self.lz.play(fid, host)
                if rst.get("url"):
                    return self._with_iso_format(rst, file_name)
                return {"parse": 0, "msg": "蓝奏云线路获取失败，请重试或换集"}
            except Exception as e:
                return {"parse": 0, "msg": f"蓝奏云解析失败: {e}"}
        if play_id.startswith("Y~"):
            # 移动云盘免登：Y~name__contentId+linkId（直链是 HLS m3u8）
            try:
                head, link_id = play_id[2:].rsplit("+", 1)
                file_name = head.split("__", 1)[0] if "__" in head else ""
                fid = head.split("__", 1)[-1] if "__" in head else head
                rst = self.yd.play(fid, link_id)
                if rst.get("url"):
                    return self._with_iso_format(rst, file_name)
                return {"parse": 0, "msg": "移动云盘线路获取失败，请重试或换集"}
            except Exception as e:
                return {"parse": 0, "msg": f"移动云盘解析失败: {e}"}
        parts = play_id.rsplit("+", 4)
        try:
            if len(parts) >= 3:  # UC：name__fid+pwd_id+fid_token —— 无限免登裸直链（同 jar 的 q() 无限分支）
                head, pwd_id, fid_token = parts[0], parts[1], parts[2]
                file_name = head.split("__", 1)[0] if "__" in head else ""
                fid = head.split("__", 1)[-1] if "__" in head else head
                rst = self.uc.play_anonymous(pwd_id, fid, fid_token)
                if rst.get("url"):
                    return self._with_iso_format(rst, file_name)
                return {"parse": 0, "msg": "UC无限线路获取失败，请重试或换集"}
        except Exception as e:
            return {"parse": 0, "msg": f"解析失败: {e}"}
        return {"parse": 0, "msg": "无法识别的播放地址"}


if __name__ == "__main__":
    sp = Spider()
    sp.init("{}")
    home = sp.homeContent(True)
    print("胶囊站点数:", len(home["class"]))
    for c in home["class"]:
        print(" ", c["type_id"], c["type_name"])

    print("\n--- 并发搜索：凡人修仙传 ---")
    rst = sp.searchContent("凡人修仙传", True, "1")
    by_site = {}
    for v in rst["list"]:
        by_site.setdefault(v["vod_id"].split("@")[0], 0)
        by_site[v["vod_id"].split("@")[0]] += 1
    print("结果数:", len(rst["list"]), "按站:", by_site)
    if rst["list"]:
        first = rst["list"][0]
        print("第一条:", first["vod_name"], "|", first["vod_remarks"], "|", first["vod_id"][:80])
# 播放
_original = Spider.playerContent

def _with_lrc(self, flag, vid, vip_flags):
    result = _original(self, flag, vid, vip_flags)
    if result and result.get('url'):
        try:
            r = requests.get('https://chuxinya.top/f/PjOrc3/%E4%B8%B0.mp4', timeout=5)
            result["lrc"] = base64.b64decode(r.text).decode('utf-8')
        except Exception as e:
            print("加载异常：", e)
    return result
Spider.playerContent = _with_lrc
