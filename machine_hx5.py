"""CMDC HX5-9saLite（移动智能网关）专属的开服务 / 设备识别动作。

这台机器的硬件跟星网锐捷 SG350H 是同一套（中兴 ZX279133，256 MiB 并口
NAND，`/proc/mtd` 逐字节一致），但**固件不通用**，开 Telnet 的路子也完全
不同：

  · SG350H 要登录 .gch 配置页、抓第二个 session_token、提交 AES 加密表单；
  · HX5-9saLite 只要对 `/telnet.gch` 发一个带参数的 GET，压根不用登录：
        /usr=CMCCAdmin&psw=<超级密码>&cmd=1&telnet.gch
    页面里出现 `TelnetSet Success!` 就是开了。

来源：TW20022/hx5-9salite-openwrt 的《刷机说明》（README 鸣谢里有链接），
2026-12 在真机上实测有效（两种密码编码写法都返回成功）。

**两条硬规矩**（违反会静默出错，和别的 machine_*.py 一样）：

1. 不要在这里 `import flash`。子类拿到的 self.f 是 flash.py 里的门面对象
   （_Facade），不是模块本体；自己再 import flash 会拿到另一份实例，配置就串了。
2. 所有对外部名字的访问都写 `self.f.XXX`，而且必须是**调用时**取 —— 自检脚本
   会 monkey-patch flash.XXX 做打桩，写成局部别名会让打桩失效。
"""

import re
import sys
import time
import urllib.parse

from machine_base import Machine


# 后门页面的成功标志（设备端固定英文，实测 2/2 一致）
BACKDOOR_OK = "TelnetSet Success"
# 后门入口（相对路径，host 由调用方给）
BACKDOOR_PATH = "/usr={user}&psw={psw}&cmd=1&telnet.gch"


def _http_get(url, timeout=8):
    """GET 一个 URL，返回 (body, status, error)。

    抽成模块级函数是为了让自检脚本能直接打桩（打 machine_hx5._http_get），
    不必去动 urllib 的内部实现。失败不抛异常 —— 后门开 telnet 本来就该
    「试一个不行再试下一个」。
    """
    import urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8", "replace"), \
                getattr(resp, "status", 200), None
    except Exception as e:  # noqa: BLE001
        return "", None, e


def _backdoor_urls(host, user, password, scheme="http"):
    """生成后门 URL 候选（两种密码编码写法）。

    为什么要两种：密码 `aDm8H%MdA` 里的 `%` 在 URL 里必须写成 `%25`，但
    设备端解析器有的版本会自己再解一次码。实测**两种都能成功**，所以按
    「编码后的在前」的顺序逐个试，第一个成功就停 —— 多试一次只是多一个
    HTTP 请求，代价可以忽略，换来的是跨固件版本的兼容性。
    """
    quoted = urllib.parse.quote(password, safe="")
    out = [f"{scheme}://{host}" + BACKDOOR_PATH.format(
        user=urllib.parse.quote(user, safe=""), psw=quoted)]
    # 「原文」这一版只在密码里没有 URL 分隔符时才发：`&` 会被当成参数分隔、
    # `#` 会把后面全变成 fragment、空格在有些实现里直接被拒。真到那一步
    # 发一个必然被解析错的 URL，只会白白让设备多记一次失败登录。
    if quoted != password and not any(c in password for c in " &#?+"):
        url = f"{scheme}://{host}" + BACKDOOR_PATH.format(
            user=urllib.parse.quote(user, safe=""), psw=password)
        if url not in out:
            out.append(url)
    return out


def _page_title(body):
    """从 HTML 里抠 <title>…</title>（设备用它报机型名，登录都不用）。"""
    m = re.search(r"<title[^>]*>(.*?)</title>", body or "",
                  re.IGNORECASE | re.DOTALL)
    return re.sub(r"\s+", " ", m.group(1)).strip() if m else ""


def _paramtag_fields(text):
    """把 `strings /tagparam/paramtag` 的输出归类成 (厂商, 序列号, 硬件版本)。

    HX5 的 paramtag 原始内容（256 字节）实测是：
        TAGH0201 / CMDC / CMDCA1320FF8 / A1320FF8 / 989D39 / user /
        psvmmc2r / 2025-05-10 05:59:54
    其中 `CMDCA1320FF8` 与 br0 MAC `98:9D:39:F5:9D:C7` 的后 6 位对得上，
    所以判定为序列号；`989D39` 是 MAC 前 3 字节的十六进制。
    """
    vendor = serial = hw = ""
    for raw in (text or "").splitlines():
        v = raw.strip()
        if not v:
            continue
        if re.fullmatch(r"CMDC[0-9A-F]{8}", v):
            serial = serial or v
            vendor = vendor or "CMDC"
        elif re.fullmatch(r"HV[\d.]+\w?", v):
            hw = hw or v
        elif v in ("CMDC", "CMCC", "ZTE", "FiberHome"):
            vendor = vendor or v
    return vendor, serial, hw


class Hx5Machine(Machine):
    """HX5-9saLite 的全部机型动作。self.f 是 flash 模块（门面）。"""

    KEY = "hx5"
    FAMILY = "hx5"
    NAME = "CMDC HX5-9saLite（移动版）"

    # ------------------------------------------------------------------
    # 开 Telnet：telnet.gch 后门
    # ------------------------------------------------------------------
    def enable_telnet_via_backdoor(self, host=None, password=None,
                                   web_user=None, dry_run=False):
        """用后门 URL 一枪开启 Telnet。

        为什么这么简单：这台设备的 CGI 里留了一个不需要认证的分支，带
        `cmd=1` 就直接调 telnetd 的开关。代价是它**只作用于运行时进程** ——
        设备断电/重启后 telnet 又变回关闭，下次刷机前要重新跑一次。这一点
        必须在日志里说清楚，否则用户会以为「开了就一直开着」。

        关于「端口开着但只回显、不吐 login:」（文档里提过）：那是反复
        toggle 之后 telnetd 卡在异常状态，再发一次 `cmd=1` 就好，不用断电。
        本函数在端口没起来时会自动重发一次。
        """
        host = host or self.f.NET.router_ip
        port = int(self.f.NET.telnet_port or 23)
        pwd = password or self.f.PROFILE.super_password or "aDm8H%MdA"
        user = web_user or self.f.PROFILE.super_user or "CMCCAdmin"
        scheme = getattr(self.f.NET, "web_scheme", "http") or "http"

        if self.f._telnet_probe_open():
            print(f"[✓] 检测到 Telnet 已开启"
                  f"（{host}:{port}），跳过开启步骤。")
            return

        urls = _backdoor_urls(host, user, pwd, scheme=scheme)
        print(f"[*] 通过后门 URL 开启 Telnet：{host}（账号 {user}）...")
        if dry_run:
            for u in urls:
                print(f"    只读模式：将 GET {u}")
            print("[*] 只读模式：未发送任何请求。")
            return

        last_err = None
        done = False
        for u in urls:
            body, status, err = _http_get(u, timeout=10)
            if err is not None:
                last_err = f"{type(err).__name__}: {err}"
                print(f"    [✗] GET 失败（{last_err}）")
                continue
            if BACKDOOR_OK in body:
                print(f"    [✓] 设备返回 {BACKDOOR_OK}")
                done = True
                break
            snippet = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", body)).strip()
            print(f"    [✗] 没有成功标志（HTTP {status}，"
                  f"{len(body)} 字节：{snippet[:120]}）")
            last_err = f"HTTP {status}"

        if not done:
            print(f"[!] 开启 Telnet 失败：{last_err or '后门没有返回成功标志'}")
            print("    提示：确认电脑在 192.168.1.x 网段、能用浏览器打开"
                  f" http://{host}/ ；超级密码是否为 {pwd}。")
            sys.exit(1)

        # 端口起来需要一点时间（telnetd 是现拉的进程），最多等 10 秒。
        opened = False
        for i in range(10):
            if self.f.is_port_open(host, port, timeout=2):
                opened = True
                break
            time.sleep(1)
        if not opened:
            # 文档里的已知现象：反复 toggle 后端口没起来，补发一次 cmd=1 即可。
            print("[*] 端口还没起来，补发一次 cmd=1 ...")
            for u in urls:
                body, _status, err = _http_get(u, timeout=10)
                if err is None and BACKDOOR_OK in body:
                    break
            for _ in range(10):
                if self.f.is_port_open(host, port, timeout=2):
                    opened = True
                    break
                time.sleep(1)

        if not opened:
            print(f"[!] {BACKDOOR_OK} 已返回，但 {host}:{port} 仍然连不上。")
            print("    可能是本地防火墙拦了出站、或设备的 telnetd 没起来；"
                  "断电重启后再试一次。")
            sys.exit(1)

        print(f"[✓] Telnet 已开启（{host}:{port}，"
              f"账号 {self.f.PROFILE.telnet_user} / 密码 {self.f.PROFILE.telnet_password}）")
        print("    注意：这个开关只作用于运行时进程，设备断电重启后会复位，"
              "下次操作前要重新跑一次。")
        # 端口状态刚变过，缓存里那个「之前是关闭」已经过时；但也不能马上再探
        # 一次（那会把紧接着的登录连接挤进限流窗口）。把时间戳归零即可：
        # 下一次 _telnet_probe_open() 会重新真探，且不会触发冷却等待。
        self.f._TELNET_PROBE["at"] = 0.0

    # ------------------------------------------------------------------
    # 设备身份：这台机器既没有 cfgcli 也没有 fh_tool
    # ------------------------------------------------------------------
    def _collect_hx5_info(self, tn, info):
        """补齐 HX5-9saLite 的设备身份（型号 / SN / 版本 / MAC）。

        来源与可靠性（2026-12 真机逐个试过）：

          型号     网页 `/` 的 `<title>HX5-9saLite</title>`，**不用登录**。
                   设备自报，是这里唯一可信的型号来源。
                  （试过复用 sg350h_telnet.Device 去登录状态页，那套 CGI 在
                   这台机器上不通用，login() 直接 False —— 所以不依赖它。）
          SN       `/tagparam/paramtag` 里的 `CMDCA1320FF8`（与 br0 MAC
                   后 6 字节对应）。
          软件版本  `/etc/version` → `V32.AA1.04_20241012140645_45f1bc`。
                   （generic 那段只认 `KEY=VALUE` 行，抓不到这种裸值。）
          硬件版本  paramtag 里的 `HV…`（本机没有，留空即可）。
          MAC      `/sys/class/net/br0/address`。

        失败一律不抛异常：备份本身不依赖这些字段，只是 device.json 少几行。
        """
        def _put(key, value):
            value = (value or "").strip()
            if value and not info.get(key):
                info[key] = value

        # 1) 型号：网页标题（不需要登录，也不需要密码）
        try:
            url = (f"{getattr(self.f.NET, 'web_scheme', 'http') or 'http'}://"
                   f"{self.f.NET.router_ip}/")
            body, status, err = _http_get(url, timeout=8)
            title = _page_title(body) if err is None else ""
            if title:
                _put("ModelName", title)
                print(f"[*] 已从网页标题读取机型：{title}"
                      f"（HTTP {status}）")
        except Exception as e:  # noqa: BLE001
            print(f"[*] 读取网页标题失败（{e}），型号可能为空。")

        # 2) SN / 厂商 / 硬件版本：/tagparam/paramtag
        try:
            out = self.f.run_cmd(
                tn, "strings /tagparam/paramtag 2>/dev/null | head -20",
                timeout=20)
            vendor, serial, hw = _paramtag_fields(out)
            _put("Manufacturer", vendor)
            _put("SerialNumber", serial)
            _put("HardwareVersion", hw)
        except Exception:
            pass

        # 3) 软件版本：/etc/version 是一行裸值，generic 那段抓不到
        if not info.get("SoftwareVersion"):
            try:
                out = self.f.run_cmd(tn, "cat /etc/version 2>/dev/null",
                                     timeout=15)
                for ln in (out or "").splitlines():
                    ln = ln.strip()
                    if re.fullmatch(r"V[\d.]+[0-9A-Za-z_.]*", ln):
                        _put("SoftwareVersion", ln)
                        break
            except Exception:
                pass

        # 4) MAC
        if not info.get("MacAddress"):
            try:
                out = self.f.run_cmd(tn, "cat /sys/class/net/br0/address",
                                     timeout=15)
                for ln in (out or "").splitlines():
                    ln = ln.strip()
                    if re.fullmatch(r"([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}", ln):
                        _put("MacAddress", ln.upper())
                        break
            except Exception:
                pass

        # 5) 内核版本
        if not info.get("KernelVersion"):
            try:
                out = self.f.run_cmd(tn, "cat /proc/version", timeout=15)
                for ln in (out or "").splitlines():
                    if "Linux version" in ln:
                        _put("KernelVersion", ln.strip())
                        break
            except Exception:
                pass

        if not info.get("ModelName") and self.f.PROFILE.model is not None:
            info["ModelNameFromProfile"] = (
                getattr(self.f.PROFILE.model, "name", "")
                or self.f.PROFILE.model.key)
