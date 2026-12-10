#!/usr/bin/env python3
"""星网锐捷 SG350H 智能网关（中国移动）：网页一键开启 Telnet。

为什么单独一个模块：这条路径走的都是「.gch 配置页 + AES 加密
表单提交」，跟贝尔的 `/system.cgi?telnet+on`（一个 GET 就完事）和烽火的
fh_tool RPC 完全不同，塞进 flash.py 只会让那条已经很长的流程更难读。

机型归属：机器是星网锐捷（福建星网锐捷）代工的，主控却是中兴的 ZX279133 ——
所以「这机器算什么牌子」容易写错：界面上写星网锐捷，芯片型号写中兴 ZX279133。
实测环境：中兴 ZX279133 / AArch64 / Linux 4.19.136，固件编译于 2025-12-18，
管理页 http://192.168.1.1/（thttpd 上的 `.gch` CGI 页面）。

流程（每一步都不能省，踩过的坑见下）：

  1. GET  /                          —— 拿会话上下文。设备的登录态是**按源 IP
                                        绑定**的，不走这一步后面提交会莫名其妙 400。
  2. POST /                          —— 登录（logincode = AES 加密后的密码）。
                                        成功是 302 → /start.ghtml；失败是 200 停在
                                        登录页（**不是** 4xx，别看状态码就以为成了）。
  3. GET  tele_sec_tserver_t.gch     —— 读当前 Telnet 配置（Transfer_meaning 回填），
                                        同时抓 **第二个** session_token。
  4. POST 同一个 URL，IF_ACTION=apply —— 真正的开 telnet。
  5. GET  再读一次 + 探 23 端口      —— 以「回读到的配置」和「端口真的在听」为
                                        判据，**不能**只信 HTTP 200。

坑（都是实机踩出来的，改代码前先看这几条）：

  * 页面里有**两个** session_token：第一个给 onClickLogout() 用，第二个才是
    addToken2AllForms() 注入表单的。用第一个提交 → 一律 HTTP 400。
    所以 `get_tserver_form()` 取的是 `toks[-1]`。
  * `IF_ACTION` 必须严格小写 `apply`，`IF_ERRORTYPE` 填 `-1`。
  * `Lan_Enable` 必须为 1，否则 LAN 侧 23 端口直接 Connection refused。
  * `Wan_Enable` 默认 0（别在公网上开 telnet）。想开走 `--wan`。
  * 提交的密码是 AES 密文的 **URL 编码**形态（`+` → `%2B`、`=` → `%3D`）。
  * 重启后 telnet 会自动关掉 —— 配置不持久化，每次刷机前都要重跑一次。

AES 参数（页面 JS 里写死的，CryptoJS.AES.encrypt(data, key, {iv, CBC, Pkcs7})
→ 输出 Base64）：

    key = "1111111111111111"   iv = "0000000000000000"

已知明文/密文对照（自检里就是这么验的）：
    aDm8H%MdA     → uUBo3s0x+Yl/8MM4a+Apug==
    admin!@#123   → HFn7H+fj6KZnqrJb2csvIA==
    1@#admin123   → gdcE4Ik/DqBEUIwQF0hcaA==

依赖面：**只用标准库**。装了 pycryptodome 就用它（快一点），没装就走下面
自带的那份纯 Python AES —— 不能把「用户得先 pip install 一个包」当成开
telnet 的前置条件，那台机器上连 python 都没有。

命令行用法（和 workbuddy 那版保持一致，方便对文档）：

    python3 sg350h_telnet.py                       # 默认密码 admin!@#123
    python3 sg350h_telnet.py --pwd 'MyP@ss123'     # 自定义密码（要过复杂度）
    python3 sg350h_telnet.py --json                # 机器可读输出
    python3 sg350h_telnet.py --dry-run             # 只读，不提交
"""

import argparse
import base64
import html as html_mod
import json
import re
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request


# ---------- 设备常量（固件里写死的，不是用户配置）----------
HOST = "192.168.1.1"
BASE = "http://%s/" % HOST

WEB_USER = "CMCCAdmin"
WEB_PASS = "aDm8H%MdA"

TELNET_USER = "admin"
TELNET_PASS_DEFAULT = "admin!@#123"

# 页面 JS 里写死的 AES 参数（CryptoJS.AES.encrypt 的 key/iv 都是字符串，
# CryptoJS 会按 UTF-8 当字节用，所以这里是 ascii 字节）。
AES_KEY = b"1111111111111111"
AES_IV = b"0000000000000000"

TSERVER_PATH = "getpage.gch?pid=1002&nextpage=tele_sec_tserver_t.gch"
PROBE_PATH = "getpage.gch?pid=1002&nextpage=status_dev_info_t.gch"

# 登录页大约 10KB、登录后的配置页 128KB 以上。用 20KB 当门槛足够稳，
# 又不会因为页面改版多几百字节就误判。
LOGIN_PAGE_SIZE_THRESHOLD = 20000

UA = "Mozilla/5.0 (X11; Linux x86_64; rv:160.0) Gecko/20100101 Firefox/160.0"

RE_DIGIT = re.compile(r"\d")
RE_ALPHA = re.compile(r"[a-zA-Z]")
# 页面 pageCheckValue() 认的「特殊字符」范围（不含空格和字母数字）
RE_SPECIAL = re.compile(r"[\x01-\x2F\x3A-\x40\x5B-\x60\x7B-\x7F]")


# ---------- AES-128-CBC（有 pycryptodome 就用它，没有就用自带的）----------
_SBOX = None
_RCON = (0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80, 0x1B, 0x36)


def _init_tables():
    """生成 AES 的 S 盒（只跑一次，纯 Python 版才用得到）。"""
    global _SBOX
    if _SBOX is not None:
        return
    p = 1
    q = 1
    sbox = [0] * 256
    while True:
        # p 在 GF(2^8) 上乘 3，q 除以 3 —— 标准的生成方式，不用手抄 256 个常数
        p = (p ^ (p << 1) ^ (0x1B if p & 0x80 else 0)) & 0xFF
        q ^= (q << 1) & 0xFF
        q ^= (q << 2) & 0xFF
        q ^= (q << 4) & 0xFF
        if q & 0x80:
            q ^= 0x09
        x = q ^ ((q << 1) | (q >> 7)) ^ ((q << 2) | (q >> 6)) \
            ^ ((q << 3) | (q >> 5)) ^ ((q << 4) | (q >> 4))
        sbox[p] = (x ^ 0x63) & 0xFF
        if p == 1:
            break
    sbox[0] = 0x63
    _SBOX = sbox


def _xtime(a):
    a <<= 1
    if a & 0x100:
        a = (a ^ 0x1B) & 0xFF
    return a


def _mul(a, b):
    """GF(2^8) 乘法（AES 的模多项式 0x11B）。"""
    r = 0
    for _ in range(8):
        if b & 1:
            r ^= a
        a = _xtime(a)
        b >>= 1
    return r


def _expand_key(key):
    """AES-128 密钥扩展：4 个初始字 → 44 个字（11 轮密钥）。"""
    _init_tables()
    w = [list(key[i:i + 4]) for i in range(0, 16, 4)]
    for i in range(4, 44):
        t = list(w[i - 1])
        if i % 4 == 0:
            t = t[1:] + t[:1]                      # 左旋一个字节
            t = [_SBOX[b] for b in t]              # SubWord
            t[0] ^= _RCON[i // 4 - 1]              # 只异或第一字节
        w.append([w[i - 4][j] ^ t[j] for j in range(4)])
    return w


def _encrypt_block(block, w):
    """加密一个 16 字节分组（state 按列装填，和 AES 规范一致）。"""
    s = [[block[r + 4 * c] for c in range(4)] for r in range(4)]

    def add_round_key(rnd):
        for r in range(4):
            for c in range(4):
                s[r][c] ^= w[rnd * 4 + c][r]

    add_round_key(0)
    for rnd in range(1, 11):
        for r in range(4):
            for c in range(4):
                s[r][c] = _SBOX[s[r][c]]
        for r in range(1, 4):
            s[r] = s[r][r:] + s[r][:r]             # ShiftRows
        if rnd != 10:
            for c in range(4):                     # MixColumns
                a = [s[r][c] for r in range(4)]
                s[0][c] = _mul(a[0], 2) ^ _mul(a[1], 3) ^ a[2] ^ a[3]
                s[1][c] = a[0] ^ _mul(a[1], 2) ^ _mul(a[2], 3) ^ a[3]
                s[2][c] = a[0] ^ a[1] ^ _mul(a[2], 2) ^ _mul(a[3], 3)
                s[3][c] = _mul(a[0], 3) ^ a[1] ^ a[2] ^ _mul(a[3], 2)
        add_round_key(rnd)
    return bytes(s[r][c] for c in range(4) for r in range(4))


def _pure_aes_cbc_encrypt(data):
    """纯 Python AES-128-CBC + PKCS#7（data 已经是补过位的明文）。"""
    w = _expand_key(AES_KEY)
    out = bytearray()
    prev = AES_IV
    for i in range(0, len(data), 16):
        blk = bytes(x ^ y for x, y in zip(data[i:i + 16], prev))
        prev = _encrypt_block(blk, w)
        out += prev
    return bytes(out)


def _aes_encrypt(data):
    """AES-128-CBC/PKCS#7 加密，返回原始字节。"""
    try:
        from Crypto.Cipher import AES                # pycryptodome（可选）
        from Crypto.Util.Padding import pad
    except ImportError:
        pad = None
    if pad is not None:
        return AES.new(AES_KEY, AES.MODE_CBC, AES_IV).encrypt(pad(data, 16))

    # 纯 Python 回退：PKCS#7 手工补位
    n = 16 - (len(data) % 16)
    return _pure_aes_cbc_encrypt(data + bytes([n]) * n)


def encrypt_pwd(plain):
    """明文密码 → 页面 JS 同款的 Base64 密文。"""
    return base64.b64encode(_aes_encrypt(plain.encode("utf-8"))).decode("ascii")


# ---------- HTTP 会话 ----------
class SgDeviceError(RuntimeError):
    """设备不可达、页面结构不对、或提交被拒。"""


class Device:
    """一个按源 IP 绑定的管理页会话。"""

    def __init__(self, host=HOST, timeout=10.0, verbose=False):
        self.host = host
        self.base = "http://%s/" % host
        self.timeout = timeout
        self.verbose = verbose
        self.opener = urllib.request.build_opener()
        self.opener.addheaders = [
            ("User-Agent", UA),
            ("Accept", "text/html,application/xhtml+xml,*/*;q=0.8"),
            ("Accept-Language", "zh-CN,zh;q=0.9,en;q=0.8"),
        ]

    def _url(self, path_or_url):
        if path_or_url.startswith("http://") or path_or_url.startswith("https://"):
            return path_or_url
        return self.base + path_or_url.lstrip("/")

    def request(self, path_or_url, data=None, referer=None):
        """发一个请求，返回 (状态码, 响应体字节)。

        4xx/5xx 也当正常返回（设备用 400 表示 token 不对，要读 body 才知道
        原因）；只有连不上才抛异常。
        """
        url = self._url(path_or_url)
        body = None
        if data is not None:
            body = urllib.parse.urlencode(data).encode("utf-8")
        req = urllib.request.Request(url, data=body)
        if data is not None:
            req.add_header("Content-Type", "application/x-www-form-urlencoded")
            req.add_header("Origin", "http://%s" % self.host)
        req.add_header("Referer", referer or self.base)
        if self.verbose:
            print("[*] %s %s" % ("POST" if data is not None else "GET", url))
        try:
            with self.opener.open(req, timeout=self.timeout) as resp:
                return resp.getcode(), resp.read()
        except urllib.error.HTTPError as e:
            return e.code, (e.read() or b"")
        except (urllib.error.URLError, socket.timeout, ConnectionError) as e:
            raise SgDeviceError("无法连接设备 %s：%s" % (self.host, e))

    def is_logged_in(self):
        """用探针页大小判断登录态（页面不给我们任何显式的登录标志）。"""
        try:
            st, body = self.request(PROBE_PATH)
        except SgDeviceError:
            return False
        return st == 200 and len(body) > LOGIN_PAGE_SIZE_THRESHOLD

    def login(self, user=WEB_USER, password=WEB_PASS):
        """超级账号登录。成功是 302 → /start.ghtml。"""
        self.request("")            # 拿会话上下文（登录态按源 IP 绑定）
        data = {
            "frashnum": "",
            "action": "login",
            "Frm_Logintoken": "1",
            "username": user,
            # 注意：logincode 是密码（不是一个 token），名字很有误导性
            "logincode": encrypt_pwd(password),
            "textpwd": "",
            "ieversion": "1",
        }
        st, body = self.request("", data=data)
        if st in (301, 302):
            return True
        # 兜底：有些固件回 200 但其实登录上了
        return self.is_logged_in()

    def _tserver_page(self):
        st, body = self.request(TSERVER_PATH, referer=self.base + "start.ghtml")
        if st != 200 or len(body) <= LOGIN_PAGE_SIZE_THRESHOLD:
            raise SgDeviceError(
                "取 Telnet 配置页失败（status=%s, size=%d）——多半是登录态掉了"
                % (st, len(body)))
        return body.decode("utf-8", "replace")

    def get_tserver_form(self):
        """读 Telnet 配置页，返回 (页面里回填的字段字典, 表单用 session_token)。"""
        html = self._tserver_page()
        values = {}
        for key, raw in re.findall(
                r"Transfer_meaning\('(\w+)','((?:\\.|[^'])*)'\)", html):
            # 值里可能有 \xNN 转义（页面把不可打印字符这么塞进去）
            val = re.sub(r"\\x([0-9a-fA-F]{2})",
                         lambda x: chr(int(x.group(1), 16)), raw)
            if key not in values or values[key] == "":
                values[key] = val
        toks = re.findall(r'var session_token = "(A\d+)"', html)
        if not toks:
            raise SgDeviceError("页面中未找到 _SESSION_TOKEN")
        # 第二个 token 才是 addToken2AllForms() 注入表单的那一个
        return values, toks[-1]

    def read_status(self):
        """当前 Telnet 配置（用来判成败，不能只信 HTTP 200）。"""
        values, _tok = self.get_tserver_form()
        return {
            "telnet_enable": values.get("TS_Enable") == "1",
            "wan_enable": values.get("Wan_Enable") == "1",
            "lan_enable": values.get("Lan_Enable") == "1",
            "username": values.get("TS_UName", ""),
        }

    def apply_tserver(self, pwd_plain, enable_wan=False):
        """提交表单，开启 Telnet。"""
        _values, token = self.get_tserver_form()
        data = {
            "TS_Enable": "1",
            "Wan_Enable": "1" if enable_wan else "0",
            "Lan_Enable": "1",
            "TS_UName": TELNET_USER,
            "TS_UPwd": encrypt_pwd(pwd_plain),
            "IF_ACTION": "apply",          # 必须小写
            "IF_ERRORSTR": "SUCC",
            "IF_ERRORPARAM": "SUCC",
            "IF_ERRORTYPE": "-1",
            "_SESSION_TOKEN": token,
        }
        st, body = self.request(TSERVER_PATH, data=data, referer=self.base + "start.ghtml")
        html = body.decode("utf-8", "replace")
        if st != 200:
            raise SgDeviceError(
                "提交失败 HTTP %s（通常是 _SESSION_TOKEN 失效，可重试一次）" % st)
        m = re.search(r"Transfer_meaning\('IF_ERRORSTR','([^']*)'\)", html)
        if m and m.group(1) != "SUCC":
            err = re.search(r"Transfer_meaning\('IF_ERRORTYPE','([^']*)'\)", html)
            raise SgDeviceError(
                "设备拒绝了配置（IF_ERRORSTR=%s, IF_ERRORTYPE=%s）"
                % (m.group(1), err.group(1) if err else "?"))


# ---------- 设备信息页解析 ----------
# 状态页 status_dev_info_t.gch 里设备自报的字段是**中文标签 + td 值**，
# 形如：
#   <td class="tdleft">设备型号</td>
#   <td id="Frm_ModelName" class="tdright">SG350H</td>
# 值是 HTML 实体编码过的（实测 SN 是 &#83;&#84;&#65;&#82;... 这种逐字符
# 数字实体），所以必须 html.unescape 才能拿到 STAR156A4218。
# 这些字段值直接写进备份清单 device.json，是「同一台设备」判定的依据，
# 因此只认这 6 个标签，别的 td 一律忽略。
DEV_INFO_LABELS = ("运营商", "设备型号", "设备标识号",
                   "硬件版本号", "软件版本号", "BOOT版本号")

_TD_RE = re.compile(
    r'<td[^>]*class="tdleft"[^>]*>(.*?)</td>\s*'
    r'<td[^>]*class="tdright"[^>]*>(.*?)</td>',
    re.S | re.I)
_TAG_RE = re.compile(r"<[^>]+>")


def parse_dev_info(html):
    """从状态页 HTML 里取出设备信息，返回 {中文标签: 值}。

    只返回 DEV_INFO_LABELS 里的标签，值已做 HTML 实体解码并去空白。
    解析不到就返回空 dict —— 调用方（备份流程）据此决定要不要退回
    /tagparam/paramtag，不会因为缺字段而失败。
    """
    if not html:
        return {}
    out = {}
    for left, right in _TD_RE.findall(html):
        label = html_mod.unescape(_TAG_RE.sub("", left)).strip()
        if label not in DEV_INFO_LABELS:
            continue
        value = html_mod.unescape(_TAG_RE.sub("", right)).strip()
        if value:
            out.setdefault(label, value)
    return out


# ---------- 端口 / 密码校验 ----------
def port_open(host=HOST, port=23, timeout=3.0):
    """TCP 端口是否在监听（connect_ex 比 connect 少一次异常开销）。"""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        return s.connect_ex((host, port)) == 0
    finally:
        s.close()


def wait_port(host=HOST, port=23, seconds=15.0, interval=1.0):
    """等端口起来（telnetd 不是瞬间就 ready 的）。"""
    deadline = time.time() + seconds
    while time.time() < deadline:
        if port_open(host, port):
            return True
        time.sleep(interval)
    return port_open(host, port)


def validate_password(pwd):
    """按页面 pageCheckValue() 的规则校验密码，返回问题列表（空 = 通过）。"""
    problems = []
    if not pwd:
        return ["密码不能为空"]
    if len(pwd) < 8 or len(pwd) > 256:
        problems.append("长度必须在 8~256 之间（当前 %d）" % len(pwd))
    if not RE_DIGIT.search(pwd):
        problems.append("必须包含数字")
    if not RE_ALPHA.search(pwd):
        problems.append("必须包含字母")
    if not RE_SPECIAL.search(pwd):
        problems.append("必须包含特殊字符（!@#$%%^&* 之类）")
    return problems


# ---------- 主流程 ----------
def run(host=HOST, telnet_pwd=TELNET_PASS_DEFAULT, web_user=WEB_USER,
        web_pass=WEB_PASS, enable_wan=False, dry_run=False, verbose=False,
        verify=True):
    """开 telnet 的完整流程，返回结果字典（和 workbuddy 那版结构一致）。

    返回：
      {
        "ok": bool,                       # 整体是否成功
        "host": str,
        "telnet_user": "admin",
        "telnet_password": str,
        "telnet_port_open": bool,
        "before": {...}, "after": {...},  # read_status() 的快照
        "steps": [{"step","ok","detail"}],
        "error": str,                     # 失败原因（成功时是空串）
      }
    """
    steps = []
    result = {
        "ok": False,
        "host": host,
        "telnet_user": TELNET_USER,
        "telnet_password": telnet_pwd,
        "telnet_port_open": False,
        "before": None,
        "after": None,
        "steps": steps,
        "error": "",
    }

    def step(name, ok, detail=""):
        steps.append({"step": name, "ok": bool(ok), "detail": detail})
        if verbose:
            print("  %s %s %s" % ("[✓]" if ok else "[✗]", name, detail))
        return ok

    # 1) 先校验密码 —— 设备会静默拒绝不合格的密码，不如早点告诉用户
    problems = validate_password(telnet_pwd)
    if problems:
        result["error"] = "；".join(problems)
        step("validate_password", False, result["error"])
        return result
    step("validate_password", True, "密码符合复杂度要求")

    # 2) 设备是否在线（80 端口）
    if not port_open(host, 80):
        result["error"] = "管理页 80 端口不通，检查网线和 192.168.1.x 地址"
        step("reachable", False, result["error"])
        return result
    step("reachable", True, "http://%s/ 可达" % host)

    dev = Device(host, verbose=verbose)
    try:
        # 3) 读改前状态（顺便确认页面结构没变）
        try:
            dev.read_status()
        except SgDeviceError:
            pass                        # 还没登录，读不到是正常的

        # 4) 登录
        if not dev.login(web_user, web_pass):
            result["error"] = "网页登录失败：检查超级账号/密码（默认 CMCCAdmin / aDm8H%%MdA）"
            step("web_login", False, result["error"])
            return result
        step("web_login", True, "已登录 %s" % web_user)

        # 5) 读改前配置
        before = dev.read_status()
        result["before"] = before
        step("read_status", True, "改前：%s" % _fmt(before))

        # 6) dry-run 到此为止
        if dry_run:
            step("dry_run", True, "只读模式，未提交任何修改")
            result["ok"] = True
            return result

        # 7) 提交（token 失效时重新登录再试一次）
        try:
            dev.apply_tserver(telnet_pwd, enable_wan=enable_wan)
        except SgDeviceError as e:
            step("apply_tserver", False, "第一次失败：%s（重新登录后重试）" % e)
            if not dev.login(web_user, web_pass):
                raise
            dev.apply_tserver(telnet_pwd, enable_wan=enable_wan)
        step("apply_tserver", True,
             "TS_Enable=1 Lan_Enable=1 Wan_Enable=%d" % (1 if enable_wan else 0))

        # 8) 回读校验 —— 200 不等于成功，必须以页面回填的值为准
        after = dev.read_status()
        result["after"] = after
        if verify:
            ok_cfg = (after["telnet_enable"] and after["lan_enable"]
                      and after["username"] == TELNET_USER)
            step("verify_config", ok_cfg, "改后：%s" % _fmt(after))
            if not ok_cfg:
                result["error"] = "配置回读与预期不符（%s）" % _fmt(after)
                return result
        else:
            step("verify_config", True, "已跳过（--no-verify）")

        # 9) 端口探活 —— 最终判据
        opened = wait_port(host, 23, seconds=15)
        result["telnet_port_open"] = opened
        step("port_check", opened, "tcp/%s:23 %s" % (host, "OPEN" if opened else "CLOSED"))
        if not opened:
            result["error"] = ("配置已写入但 23 端口没起来；设备重启后 telnet 会"
                               "自动关闭，也可能是 Lan_Enable 没生效")
            return result

        result["ok"] = True
        return result
    except SgDeviceError as e:
        result["error"] = str(e)
        step("exception", False, str(e))
        return result


def _fmt(st):
    if not st:
        return "-"
    return ("开关=%s 局域网=%s 广域网=%s 账号=%s"
            % ("开" if st.get("telnet_enable") else "关",
               "开" if st.get("lan_enable") else "关",
               "开" if st.get("wan_enable") else "关",
               st.get("username") or "-"))


def _h(text):
    """给 argparse 的 help 做 % 转义。

    argparse 最后会对 help 再做一次 ``help_string % params``，所以 help 里
    原本就带 % 的字符串（默认超级密码 aDm8H%MdA 就是）必须写成 %%，
    否则 --help 直接抛 ValueError: unsupported format character 'M'。
    """
    return text.replace("%", "%%")


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="星网锐捷 SG350H：网页一键开启 Telnet（AES 加密提交）")
    ap.add_argument("-H", "--host", default=HOST,
                    help=_h("光猫地址（默认 %s）" % HOST))
    ap.add_argument("--pwd", default=TELNET_PASS_DEFAULT,
                    help=_h("要设置的 telnet 密码（默认 %s）" % TELNET_PASS_DEFAULT))
    ap.add_argument("--user", default=WEB_USER,
                    help=_h("网页超级账号（默认 %s）" % WEB_USER))
    ap.add_argument("--web-pass", default=WEB_PASS,
                    help=_h("网页超级密码（默认 %s）" % WEB_PASS))
    ap.add_argument("--wan", action="store_true",
                    help="同时允许从广域网侧 telnet（默认关闭，不建议开）")
    ap.add_argument("--dry-run", action="store_true", help="只读，不提交修改")
    ap.add_argument("--no-verify", action="store_true", help="跳过回读校验")
    ap.add_argument("--json", action="store_true", help="以 JSON 输出结果")
    ap.add_argument("-v", "--verbose", action="store_true", help="打印每一步")
    args = ap.parse_args(argv)

    if not args.json:
        print("[*] 目标 %s，telnet 账号 %s / 密码 %s"
              % (args.host, TELNET_USER, args.pwd))
    res = run(host=args.host, telnet_pwd=args.pwd, web_user=args.user,
              web_pass=args.web_pass, enable_wan=args.wan,
              dry_run=args.dry_run, verify=not args.no_verify,
              verbose=args.verbose)

    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        for s in res["steps"]:
            print("  %s %s %s" % ("[✓]" if s["ok"] else "[✗]", s["step"], s["detail"]))
        if res["ok"]:
            print("\n[✓] Telnet 已开启：telnet %s（账号 %s 密码 %s）"
                  % (res["host"], res["telnet_user"], res["telnet_password"]))
            print("    注意：设备重启后 telnet 会自动关闭，刷机前要重新跑一次。")
        else:
            print("\n[✗] 失败：%s" % res["error"])
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
