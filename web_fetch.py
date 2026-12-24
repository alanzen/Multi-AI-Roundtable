"""
web_fetch.py
抓取一个网页链接，提取正文文字，去掉脚本/样式/导航这些噪音内容。
返回的纯文本会走和"文本附件"完全一样的流程——直接拼进问题里发给所有模型，
所有模型看到的是同一份资料，不存在"这家模型联网了、那家没联网"的信息不对等问题。

不是完整的爬虫/RAG系统，只做够用的事：
- 限制抓取大小（防止意外下载一个巨大文件把token和内存都吃光）
- 限制返回的文字长度（7个模型一起收到超长网页内容，token成本会成倍上升）
- 基本的错误提示（超时、404、非HTML内容等）
- 只允许连接公网地址，防止被利用来探测本机/内网服务（SSRF）
"""

import ipaddress
import os

import requests
from requests.adapters import HTTPAdapter
from urllib3.connection import HTTPConnection, HTTPSConnection
from urllib3.connectionpool import HTTPConnectionPool, HTTPSConnectionPool
from bs4 import BeautifulSoup

from i18n import t

MAX_BYTES = 3 * 1024 * 1024   # 单个网页最多读取3MB原始内容，超过就拒绝
MAX_CHARS = 6000              # 提取出的正文最多保留这么多字符，超过截断
TIMEOUT_SECONDS = 15

_HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; MultiAIRoundtable/1.0; +local-tool)"
}

_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_FAKE_IP = ipaddress.ip_network("198.18.0.0/15")


class BlockedAddress(Exception):
    """目标不是公网地址"""


def _is_public(addr: str) -> bool:
    ip = ipaddress.ip_address(addr.split("%")[0])
    if ip.version == 6:
        # 这几种IPv6地址内嵌了IPv4地址，要按里面的IPv4判断
        inner = ip.ipv4_mapped or ip.sixtofour
        if inner is None and ip in _NAT64:
            inner = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
        if inner is not None:
            ip = inner
    if ip.version == 4 and ip in _FAKE_IP:
        # Clash等代理软件的fake-ip模式会把所有域名解析到这个网段，需要手动放行
        return os.getenv("FETCH_ALLOW_FAKE_IP", "").strip() == "1"
    return ip.is_global and not ip.is_multicast


class _GuardMixin:
    """
    在连接建立之后、发出任何请求内容之前，检查实际连上的IP。
    不能只在请求前解析一次域名：跳转后的地址、两次解析结果不同（DNS重绑定）都能绕过那种检查。
    """

    def _new_conn(self):
        sock = super()._new_conn()
        if not _is_public(sock.getpeername()[0]):
            sock.close()
            raise BlockedAddress()
        return sock


class _GuardedHTTPConnection(_GuardMixin, HTTPConnection):
    pass


class _GuardedHTTPSConnection(_GuardMixin, HTTPSConnection):
    pass


class _GuardedHTTPPool(HTTPConnectionPool):
    ConnectionCls = _GuardedHTTPConnection


class _GuardedHTTPSPool(HTTPSConnectionPool):
    ConnectionCls = _GuardedHTTPSConnection


class _GuardedAdapter(HTTPAdapter):
    def init_poolmanager(self, *args, **kwargs):
        super().init_poolmanager(*args, **kwargs)
        self.poolmanager.pool_classes_by_scheme = {"http": _GuardedHTTPPool, "https": _GuardedHTTPSPool}


def _get(url: str) -> requests.Response:
    session = requests.Session()
    session.trust_env = False   # 不走环境变量里的代理，否则检查到的只是代理的IP
    session.mount("http://", _GuardedAdapter())
    session.mount("https://", _GuardedAdapter())
    return session.get(url, headers=_HEADERS, timeout=TIMEOUT_SECONDS, stream=True)


def fetch_url(url: str, lang: str = "zh") -> dict:
    """
    抓取并提取网页正文。
    返回 {"url": 原链接, "title": 页面标题, "text": 提取出的正文, "truncated": 是否被截断}
    抓取失败时抛出 ValueError（消息是给用户看的中文说明），调用方直接把消息展示出来即可。
    """
    if not url.startswith(("http://", "https://")):
        raise ValueError(t(lang, "wf_scheme"))

    try:
        resp = _get(url)
    except BlockedAddress:
        raise ValueError(t(lang, "wf_blocked"))
    except requests.exceptions.Timeout:
        raise ValueError(t(lang, "wf_timeout", n=TIMEOUT_SECONDS))
    except requests.exceptions.RequestException as e:
        raise ValueError(t(lang, "wf_fail", err=e))

    if resp.status_code != 200:
        raise ValueError(t(lang, "wf_status", code=resp.status_code))

    raw = resp.raw.read(MAX_BYTES + 1, decode_content=True)
    if len(raw) > MAX_BYTES:
        raise ValueError(t(lang, "wf_too_big", mb=MAX_BYTES // (1024 * 1024)))

    content_type = resp.headers.get("content-type", "")

    if "html" not in content_type.lower():
        # 非HTML内容（纯文本、json等），没有HTML的<meta charset>可以参考，
        # 依次尝试常见编码，都失败就用utf-8硬解（替换掉解不出来的字符）
        title = url
        text = _decode_best_effort(raw)
    else:
        # 关键点：直接把原始字节交给BeautifulSoup，而不是自己先猜编码解码成字符串。
        # requests的 resp.encoding 在服务器没有在HTTP头里声明charset时，
        # 会按RFC默认猜成 ISO-8859-1——但很多中文网站是在HTML的<meta charset>里
        # 声明编码（比如gbk/gb2312），不在HTTP头里，这种情况resp.encoding必猜错，
        # 导致中文内容解码成乱码。BeautifulSoup接收bytes时会用内置的编码探测
        # （看<meta charset>、BOM、内容特征），对中文编码的识别率高得多。
        soup = BeautifulSoup(raw, "html.parser")
        title = soup.title.string.strip() if (soup.title and soup.title.string) else url

        for tag in soup(["script", "style", "nav", "header", "footer", "noscript", "svg", "form"]):
            tag.decompose()

        # 只从<body>里提取正文，避免<title>之类<head>里的文字被误当成"正文内容"
        # （比如一个纯图片页面，标题不该被误判为"提取到了有效内容"）
        extraction_target = soup.body if soup.body else soup
        text = extraction_target.get_text(separator="\n")
        lines = [line.strip() for line in text.splitlines()]
        text = "\n".join(line for line in lines if line)

    if not text.strip():
        raise ValueError(t(lang, "wf_empty"))

    truncated = len(text) > MAX_CHARS
    if truncated:
        text = text[:MAX_CHARS]

    return {"url": url, "title": title, "text": text, "truncated": truncated}


def _decode_best_effort(raw: bytes) -> str:
    """给非HTML内容用的编码探测：依次尝试常见编码，都不行就utf-8硬解（替换解不出的字符）"""
    for enc in ("utf-8", "gbk", "big5"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")
