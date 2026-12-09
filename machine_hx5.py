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

import hashlib
import os
import re
import sys
import tempfile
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


def _looks_like_model(title: str) -> bool:
    """网页标题是不是「像个机型名」。

    **真机踩到过**：设备被重置后网页只剩一个登录壳，标题是 `133`，
    直接拿来当机型名会把「设备: 133（?）」写进备份清单和日志，
    下次「同序列号才跳过备份」的判定也跟着失效。规则很简单：
    至少 3 个字符、必须含字母（机型名都带字母：HX5-9saLite / SG350H）。
    """
    t = (title or "").strip()
    return len(t) >= 3 and re.search(r"[A-Za-z]", t) is not None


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
    def _product_name(self):
        """机型档案里的产品名（`models.py` 的 `product=`，缺省退回界面全名）。"""
        m = getattr(getattr(self.f, "PROFILE", None), "model", None)
        return (getattr(m, "product", "") or getattr(m, "name", "") or "").strip()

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
            if title and _looks_like_model(title):
                _put("ModelName", title)
                print(f"[*] 已从网页标题读取机型：{title}"
                      f"（HTTP {status}）")
            elif title:
                _put("ModelDetected", title)
                print(f"[*] 网页标题 {title!r} 不像机型名（页面没渲染完整？），"
                      f"型号改用机型档案里的名字")
        except Exception as e:  # noqa: BLE001
            print(f"[*] 读取网页标题失败（{e}），型号可能为空。")

        # 1b) 兜底：设备自报不可用时，用机型档案里的产品名。
        #     用户明确要求「device.json 要能看出是什么机型」——
        #     空白或 "133" 都不算记录，产品名是随程序走的稳定值。
        _put("ModelName", self._product_name())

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
                        mac = ln.upper()
                        _put("MacAddress", mac)
                        # 第二字节最低位 = 1 表示本地管理地址：这台机器被重置后
                        # paramtag 空了，br0 的 MAC 每次启动都会变（实测每次不同），
                        # 所以**不能**拿它当设备身份（否则每次都判成新设备、重传 500 MiB）。
                        try:
                            if int(mac.split(":")[0], 16) & 0x02:
                                _put("MacAddressNote",
                                     "本地管理地址（非烧录 MAC），每次启动可能变化，"
                                     "不作为设备身份")
                        except ValueError:
                            pass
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

    # ==== 刷机：把过渡系统写进 A 槽 mtd3 ==============================
    #
    # 为什么能这么做（原理与 SG350H 相同，官方 ZWRT 文档走的是 TTL+TFTP）：
    #   · 原厂 zxboot 是双槽：BootImageNum=0 时先试 A 槽 kernel0(mtd3)，
    #     起不来会自动退回 B 槽 kernel1(mtd6) 的原厂内核；
    #   · 过渡系统是 initramfs，整个跑在内存里，重启就没了；
    #   · 全过程不碰 mtd1(boot/U-Boot)、mtd2(parameter tags)、
    #     mtd7(others 里的 ZXICVID)、mtd14(光模块校准)，
    #     所以最坏情况只是「重启回到原厂系统」，不是砖。
    #
    # **和 SG350H 的两处关键差异，别照抄那边的代码：**
    #
    #   1. HX5 原厂实测 BootImageNum 就是 0x00000000（本来就在 A 槽），
    #      所以正常情况根本不改 mtd7；
    #   2. HX5 的 mtd7 头部比 SG350H 少三个字段（没有 MlUpCloseState /
    #      Image0Status / Image1Status），**绝对不能拿 sg350h-mtd7.bin
    #      写进 HX5**。真需要改槽号时就地改设备自己那份的两个字段。

    def find_hx5_file(self, filename):
        """按「exe 同目录 → _MEIPASS → 本模块目录 → 当前目录」找刷机文件。

        参数可以是裸文件名，也可以是带路径的（用户把文件放在别处时，
        config.ini 里直接写绝对路径就行）。带路径时先按原样找。
        """
        name = (filename or "").strip()
        if not name:
            return ""
        if os.path.isabs(name) or os.sep in name or (os.altsep and os.altsep in name):
            if os.path.isfile(name):
                return name
            name = os.path.basename(name)
        cands = []
        exe_dir = os.path.dirname(os.path.abspath(sys.argv[0] or "."))
        cands.append(exe_dir)
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            cands.append(meipass)
        cands.append(os.path.dirname(os.path.abspath(self.f.__file__)))
        cands.append(os.getcwd())
        for d in cands:
            p = os.path.join(d, name)
            if os.path.isfile(p):
                return p
        return ""

    def _hx5_ascii_copy(self, src, ascii_name):
        """把（可能是中文名的）文件复制成纯 ASCII 名，放进临时目录。

        为什么要复制：HTTP 服务器按 URL 取文件，中文名要 URL 编码，
        busybox 的 curl 那边对 `%E8%BF%87...` 这种转义在各版本上表现不一致
        （实测有的版本直接把文件名当字面量）。复制成 ASCII 名最省事。
        """
        import shutil
        import tempfile
        tmpdir = tempfile.mkdtemp(prefix="hx5_")
        dst = os.path.join(tmpdir, ascii_name)
        shutil.copyfile(src, dst)
        return tmpdir, dst

    def _hx5_file_size(self, tn, remote_path):
        """返回设备上某文件的字节数；读不到返回 -1。"""
        out = self.f.run_cmd(tn, f"wc -c < {remote_path} 2>/dev/null", timeout=30)
        m = re.search(r"\b(\d{2,})\b", out)
        return int(m.group(1)) if m else -1

    def _hx5_upload(self, tn, local_ip, srv_port, url_name, remote_path,
                    expect_size, timeout=900):
        """让设备用 curl 把主机上的文件下到 remote_path，并核对字节数。"""
        print(f"[*] 上传到设备: {remote_path}（{expect_size} 字节）...")
        if not self.f.device_has_curl(tn):
            print("[!] 设备上没有 curl，无法用 HTTP 方式上传。")
            return False
        self.f.drain(tn)   # 先排空：残留的 `~ $` 会让等待立刻返回空输出
        tn.write(f"curl -s -o {remote_path} "
                 f"http://{local_ip}:{srv_port}/{url_name}\n".encode())
        if not self.f.wait_shell_prompt(tn, timeout=timeout):
            print("[!] 下载超时。")
            self.f.firewall_help(srv_port, local_ip, reason="上传刷机文件时设备没连上来。")
            return False
        got = self._hx5_file_size(tn, remote_path)
        if got != expect_size:
            print(f"[!] 设备上的文件大小不符：收到 {got}，期望 {expect_size}。")
            print("[!] 未向任何分区写入数据，设备状态未改变。")
            return False
        print(f"[✓] 上传完成（{got} 字节）")
        return True

    def _hx5_profile_blank(self, tn):
        """mtd7 第一个块是不是空的（全 FF）。

        真机上遇到过：过渡系统起不来、zxboot 自愈去改这个块，在「擦掉 → 写入」
        之间断电，块就留在擦除态。这时 strings 什么都读不到，必须让用户先用
        U-Boot 重建，绝不能当成「命令没跑通」重试擦写。
        """
        out = self.f.run_cmd(
            tn, "dd if=/dev/mtd7 bs=512 count=1 2>/dev/null "
                "| tr -d '\\000\\377' | wc -c", timeout=20)
        m = re.search(r"(?<![\w=])(\d+)\s*$", out.strip())
        return bool(m) and int(m.group(1)) == 0

    def _hx5_explain_missing_profile(self, tn):
        """读不到 BootImageNum 时，把现场说清楚（尤其是「块被清空」这种）。"""
        if self._hx5_profile_blank(tn):
            print("[✗] mtd7 第一个 128 KiB 块是空的（全 FF）：启动配置丢了。")
            print("    这台机器踩过一次：过渡系统起不来 → zxboot 自愈去改这个块 →")
            print("    在「擦掉」和「写入」之间断电，块就留在擦除态。")
            print("    设备此时没有槽号可读，本工具不知道从哪启动，也不会去猜着擦写。")
            print("    恢复只能在 U-Boot（串口）里做，直接重建这 94 字节的文本：")
            print("      mtd7 起始 0x4200000（+0x20000 一块），ZXICVID 在 0x4600000；")
            print("      dd if=/dev/mtd7 … 读不到东西时，用 `mw.l` 按字节写回")
            print("      UpModeInfo/BootImageNum/DownloadState/LastBooting 四个字段。")
            print("    完整命令见 README「HX5 profile 丢了怎么救」。")
        else:
            print("[!] strings 里没有 BootImageNum，但块不是空的。")
            print("    先手动看一眼：dd if=/dev/mtd7 bs=512 count=1 | hexdump -C")
            print("    内容和 README 里写的四个字段对不上就别动 NAND。")

    def _hx5_read_boot_slot(self, tn):
        """读 mtd7 头部的 BootImageNum，返回 (槽号, 头行, flag_type 文本)。

        0 = 优先 A 槽 mtd3，1 = 优先 B 槽 mtd6，读不到返回 (None, "", "")。
        """
        head = ""
        for cmd in ("strings /dev/mtd7 2>/dev/null | head -3",
                    "dd if=/dev/mtd7 bs=512 count=1 2>/dev/null "
                    "| tr -c '[:print:]' '\\n' | head -3"):
            out = self.f.run_cmd(tn, cmd, timeout=30)
            m = re.search(r"BootImageNum=(0x[0-9a-fA-F]+|\d+)", out)
            if m:
                # 只留真正那一行：run_cmd 返回的是原始回显，把命令和提示符
                # 一起打印出来很难看（真机上实测 head 里混着 `~ $`）。
                head = next((ln.strip() for ln in out.splitlines()
                             if "BootImageNum=" in ln), out.strip())
                raw = m.group(1)
                slot = None
                try:
                    slot = int(raw, 16) if raw.lower().startswith("0x") \
                        else int(raw.lstrip("0") or "0", 10)
                except ValueError:
                    slot = None
                flag = ""
                fout = self.f.run_cmd(tn, "cat /tagparam/flag_type 2>/dev/null",
                                      timeout=20)
                cand = [ln.strip() for ln in fout.splitlines() if ln.strip()]
                cur = [ln for ln in cand if re.match(r"^current\s*:", ln)]
                if cur:
                    flag = cur[0]
                elif cand:
                    flag = cand[0]
                return slot, head, flag
        return None, head, ""

    def hx5_ensure_boot_slot(self, tn, local_ip):
        """确认启动槽。HX5 正常就是 A 槽，所以这一步通常什么都不做。

        返回 (可以继续?, 是否改动过 mtd7)。
        """
        print("\n" + "-" * 56)
        print("[*] 确认启动槽（mtd7 头部的 BootImageNum）")
        print("-" * 56)
        slot, head, flag = self.f._hx5_read_boot_slot(tn)
        if head:
            print(f"    {head}")
        if flag:
            print(f"    /tagparam/flag_type: {flag}"
                  f"（这里的 current 是状态计数，不是槽号）")

        if slot is None:
            self._hx5_explain_missing_profile(tn)
            print("[!] 读不出 BootImageNum，为安全起见不继续（一个字节都没写）。")
            return False, False

        if slot == 0:
            print("[✓] BootImageNum=0x00000000：设备本来就从 A 槽启动，"
                  "不需要改 mtd7。")
            return True, False

        if slot != 1:
            print(f"[!] BootImageNum=0x{slot:x} 不是预期的 0 或 1，为安全起见不继续。")
            return False, False

        print("[!] BootImageNum=0x00000001：这台设备之前被切到 B 槽。")
        print("[!] 不改成 A 槽的话，重启会进 B 槽原厂系统，进不了过渡系统。")
        print("[*] 就地改设备自己那份 mtd7 头（只碰第一个 128 KiB 擦除块），")
        print("    不用 sg350h-mtd7.bin —— HX5 的头部字段比 SG350H 少三个，")
        print("    拿 SG350H 那份写进来会破坏未知字段。")
        return self._hx5_patch_slot(tn, local_ip)

    def hx5_set_boot_slot(self, tn, local_ip, target):
        """把启动槽改成 target：0 = A 槽（我们写进 mtd3 的系统），1 = B 槽（原厂）。

        用途有两个方向：
          · 刷完过渡系统后回原厂（1）—— 之前说「本工具不代做」，现在代做；
          · 过渡系统起不来、但网络还在时切回 B 槽救回来（0 反向同理）。

        只改 mtd7 第一个 128 KiB 擦除块里的两个 ASCII 字段，6 MiB 的其它内容
        （含 0x400000 处的 ZXICVID）一个字节都不动，也不碰其它分区。
        改完要重启（reboot）才生效 —— 调用方负责。
        """
        print("\n" + "-" * 56)
        print(f"[*] 改启动槽（mtd7 头部的 BootImageNum → {target}）")
        print("-" * 56)
        if target not in (0, 1):
            print(f"[!] 只支持 0（A 槽 mtd3）或 1（B 槽 mtd6），收到 {target}。")
            return False

        slot, head, flag = self.f._hx5_read_boot_slot(tn)
        if head:
            print(f"    现在: {head}")
        if flag:
            print(f"    /tagparam/flag_type: {flag}"
                  f"（current 是状态计数，不是槽号）")

        if slot is None:
            self._hx5_explain_missing_profile(tn)
            print("[!] 读不出 BootImageNum，为安全起见不改（一个字节都没写）。")
            return False
        if slot == target:
            print(f"[✓] 现在就是槽 {target}，不需要改 mtd7。")
            return True

        who = "A 槽（mtd3，过渡系统/新系统）" if target == 0 else \
            "B 槽（mtd6，原厂系统）"
        print(f"[!] 要把启动槽从 {slot} 改成 {target}：{who}")
        print("[*] 只碰 mtd7 第一个 128 KiB 擦除块的两个字段，其它分区不动。")
        ok, _changed = self._hx5_patch_slot(tn, local_ip, target)
        if not ok:
            print("[✗] 改启动槽失败，mtd7 已是原样（回滚过）。")
            return False
        print(f"[✓] 启动槽已改成 {target}，重启后生效。")
        return True

    def _hx5_erase_head_block(self, tn, head_bytes: int = 0x20000) -> bool:
        """只擦 mtd7 的第一个擦除块（128 KiB），不碰 ZXICVID 那一段。

        **真机实测：这台机器的 busybox 里没有 `flash_erase`**
        （`sh: flash_erase: not found`，RC=127），但 `/bin/mtd_debug` 在。
        所以按顺序试两个工具，谁先成功用谁：

          flash_erase <dev> 0 1                 mtd-utils 的常见写法
          mtd_debug erase <dev> 0 <len>         HX5 实测可用

        擦完**读回来确认是 0xFF** —— NAND 上「返回 0 但没真擦」也见过，
        返回码不能当证据（和端口泄漏那次立的规矩一样：状态要用读回证明）。
        """
        dev = f"/dev/mtd{self.f.HX5_MTD7_MTD}"
        done = None
        for cmd in (f"flash_erase {dev} 0 1",
                    f"mtd_debug erase {dev} 0 {head_bytes}"):
            tool = cmd.split()[0]
            out = self.f.run_cmd(tn, f"{cmd}; echo ERASE_RC=$?", timeout=180)
            m = re.search(r"ERASE_RC=(\d+)", out)
            rc = int(m.group(1)) if m else -1
            if rc == 0:
                done = tool
                break
            if rc != 127 and "not found" not in out:
                print(f"[!] 擦除失败（{tool}，RC={rc}）：{out.strip()[-200:]}")
                print("[!] mtd7 未改动，已中止。")
                return False
            print(f"[!] 设备上没有 {tool}，换下一个工具 ...")
        if done is None:
            print("[!] flash_erase 与 mtd_debug 都不可用 —— 无法只擦一个块。")
            print("[!] mtd7 未改动，已中止；可用 TTL/TFTP 路线，"
                  "或先在设备上补齐 mtd-utils。")
            return False
        print(f"[✓] 已擦除第 0 块（{done}）")

        # 读回确认：前 512 字节必须全是 0xFF
        want = hashlib.sha256(b"\xff" * 512).hexdigest()
        out = self.f.run_cmd(
            tn, f"dd if={dev} bs=512 count=1 2>/dev/null | sha256sum", timeout=60)
        m = re.search(r"\b([0-9a-f]{64})\b", out)
        if not m or m.group(1) != want:
            print(f"[!] 擦除后读回不是全 0xFF（{m.group(1) if m else '无输出'}）")
            print("[!] 已中止，未写入。请检查 NAND 状态或改用 TTL。")
            return False
        print("[✓] 擦除已由读回确认（前 512 字节全 FF）")
        return True

    def _hx5_patch_slot(self, tn, local_ip, target=0):
        """把 mtd7 头里的 BootImageNum / LastBooting 就地改成 target（0 或 1）。

        做法：读出第一个擦除块（128 KiB）→ 主机上改两个 ASCII 字段 →
        传回去 → flash_erase 只擦第 0 块 → nandwrite -s 0 写回 →
        回读比对。整片 6 MiB 的其它内容（含 0x400000 处的 ZXICVID）
        一个字节都不动。
        """
        head_bytes = self.f.HX5_MTD7_HEAD_BYTES
        dev_head = "/tmp/hx5_mtd7_head.bin"
        orig_sha = None
        tmpdir = ""
        try:
            # 1) 先取一份原样到设备 /tmp（回滚用）
            print(f"[*] 读取 mtd7 前 {head_bytes} 字节 ...")
            out = self.f.run_cmd(
                tn, f"dd if=/dev/mtd{self.f.HX5_MTD7_MTD} of={dev_head} "
                    f"bs=4096 count={head_bytes // 4096} 2>&1 | tail -1; "
                    f"echo DD_RC=$?", timeout=120)
            if "DD_RC=0" not in out:
                print(f"[!] 读取 mtd7 失败：{out.strip()[-200:]}")
                return False, False
            got = self._hx5_file_size(tn, dev_head)
            if got != head_bytes:
                print(f"[!] 备份大小不符（{got}，应为 {head_bytes}），不继续。")
                return False, False
            out = self.f.run_cmd(tn, f"sha256sum {dev_head}", timeout=60)
            m = re.search(r"\b([0-9a-f]{64})\b", out)
            orig_sha = m.group(1) if m else None
            print(f"[✓] 已留存原 mtd7 头部（{got} 字节"
                  f"{'，sha256 ' + orig_sha if orig_sha else ''}）")

            # 2) 把这 128 KiB 拉回主机
            tmpdir = tempfile.mkdtemp(prefix="hx5_slot_")
            with self.f.start_temp_server(serve_dir=tmpdir, recv_dir=tmpdir,
                                          local_ip=local_ip,
                                          allow_ip=self.f.NET.router_ip) as srv:
                print(f"[*] 主机临时 HTTP 服务器: http://{local_ip}:{srv.port}")
                self.f.drain(tn)
                tn.write(f"dd if={dev_head} bs=4096 2>/dev/null | "
                         f"curl -s -T - http://{local_ip}:{srv.port}/mtd7_head.bin\n"
                         .encode())
                if not self.f.wait_shell_prompt(tn, timeout=180):
                    print("[!] 拉取 mtd7 头部超时。")
                    return False, False
                local_head = os.path.join(tmpdir, "mtd7_head.bin")
                if not os.path.isfile(local_head) or \
                        os.path.getsize(local_head) != head_bytes:
                    print("[!] 主机没收到完整的 128 KiB，不继续。")
                    return False, False

                raw = open(local_head, "rb").read()
                want = b"0x%08x" % target
                patched = re.sub(rb"BootImageNum=0x[0-9a-fA-F]+",
                                 b"BootImageNum=" + want, raw, count=1)
                patched = re.sub(rb"LastBooting=0x[0-9a-fA-F]+",
                                 b"LastBooting=" + want, patched, count=1)
                if patched == raw:
                    print("[!] 没能在头部找到 BootImageNum 字段，不继续。")
                    return False, False
                dst = os.path.join(tmpdir, "mtd7_head_new.bin")
                open(dst, "wb").write(patched)
                new_sha = hashlib.sha256(patched).hexdigest()
                print(f"[✓] 已改好头部（{new_sha}）")

                if not self._hx5_upload(tn, local_ip, srv.port, "mtd7_head_new.bin",
                                        "/tmp/hx5_mtd7_new.bin", head_bytes,
                                        timeout=180):
                    return False, False
            # 3) 校验传上去的内容
            out = self.f.run_cmd(tn, "sha256sum /tmp/hx5_mtd7_new.bin", timeout=60)
            m = re.search(r"\b([0-9a-f]{64})\b", out)
            if not m or m.group(1) != new_sha:
                print(f"[!] 设备上的新头部校验失败（{m.group(1) if m else '无输出'}）")
                print("[!] 未擦除、未写入任何分区。")
                return False, False

            # 4) 只擦第 0 个擦除块，再按偏移写回
            if not self._hx5_erase_head_block(tn, head_bytes):
                return False, False
            print(f"[*] nandwrite -s 0 -p /dev/mtd{self.f.HX5_MTD7_MTD} ...")
            out = self.f.run_cmd(
                tn, f"nandwrite -s 0 -p /dev/mtd{self.f.HX5_MTD7_MTD} "
                    f"/tmp/hx5_mtd7_new.bin; echo WRITE_RC=$?", timeout=300)
            if "WRITE_RC=0" not in out:
                print(f"[!] 写回头部失败：{out.strip()[-300:]}")
                self._hx5_restore_slot(tn, dev_head, orig_sha)
                return False, False

            # 5) 回读比对
            self.f.run_cmd(tn, "sync", timeout=60)
            out = self.f.run_cmd(
                tn, f"dd if=/dev/mtd{self.f.HX5_MTD7_MTD} bs=4096 "
                    f"count={head_bytes // 4096} 2>/dev/null | sha256sum", timeout=180)
            m = re.search(r"\b([0-9a-f]{64})\b", out)
            if not m or m.group(1) != new_sha:
                print(f"[!] 回读不符（{m.group(1) if m else '无输出'}），回滚 ...")
                self._hx5_restore_slot(tn, dev_head, orig_sha)
                return False, False
            who = "A 槽（mtd3）" if target == 0 else "B 槽（mtd6，原厂）"
            print(f"[✓] mtd7 头部已改好，启动槽指向 {who}。")
            self.f.run_cmd(tn, "rm -f /tmp/hx5_mtd7_new.bin", timeout=30)
            return True, True
        finally:
            if tmpdir:
                import shutil
                shutil.rmtree(tmpdir, ignore_errors=True)

    def _hx5_restore_slot(self, tn, dev_head, orig_sha):
        """把原样的 mtd7 头部写回去（回滚）。"""
        if not orig_sha:
            print("[!] 没有原头部哈希，无法自动回滚。请接 TTL 处理。")
            return False
        print("[*] 回滚 mtd7 头部 ...")
        if not self._hx5_erase_head_block(tn, self.f.HX5_MTD7_HEAD_BYTES):
            print("[!] 回滚擦除失败，原头部还在 /tmp，可手工写回或接 TTL。")
            return False
        out = self.f.run_cmd(
            tn, f"nandwrite -s 0 -p /dev/mtd{self.f.HX5_MTD7_MTD} {dev_head}; "
                f"echo WRITE_RC=$?", timeout=300)
        if "WRITE_RC=0" not in out:
            print(f"[!] 回滚写入失败：{out.strip()[-200:]}")
            return False
        self.f.run_cmd(tn, "sync", timeout=60)
        out = self.f.run_cmd(
            tn, f"dd if=/dev/mtd{self.f.HX5_MTD7_MTD} bs=4096 "
                f"count={self.f.HX5_MTD7_HEAD_BYTES // 4096} 2>/dev/null | sha256sum",
            timeout=180)
        m = re.search(r"\b([0-9a-f]{64})\b", out)
        if not m or m.group(1) != orig_sha:
            print(f"[!] 回滚后校验不符（{m.group(1) if m else '无输出'}），请接 TTL。")
            return False
        print("[✓] 已回滚：mtd7 头部恢复原状。")
        return True

    def _hx5_parse_vid_hexdump(self, out, dev, off):
        """从 hexdump -C 的输出里取前 16 字节，校验 ZXICVID 标记并读 VID。"""
        for line in out.splitlines():
            if "|" not in line:
                continue
            toks = re.findall(r"\b[0-9a-fA-F]{2}\b", line.split("|")[0])
            if len(toks) < 16:
                continue
            data = bytes(int(t, 16) for t in toks[:16])
            if data[:8] != self.f.HX5_VID_MAGIC:
                return None, (f"{dev} +0x{off:x} 不是 ZXICVID 标记"
                              f"（读到 {data[:8].hex()}），没法判断 VID")
            vid = int.from_bytes(data[8:12], "little")
            if vid in (0, 0xFFFFFFFF):
                return None, f"{dev} +0x{off:x} 的 VID 是占位值 0x{vid:08x}"
            return vid, f"{dev} +0x{off:x} = ZXICVID，VID 0x{vid:08x}"
        return None, (f"读不到 {dev} +0x{off:x} 的内容"
                      "（hexdump 没输出？分区读失败）")

    def _hx5_read_zxic_vid(self, tn):
        """读板子的 ZXIC SOFT VID（mtd7 +0x400000 的 4 字节小端）。

        U-Boot 启动时会把 VID 打在串口日志上，再拿它去 FIT 里找
        `conf@<VID>` 配置节点；找不到就
        `Could not find configuration node` / `ERROR: can't get kernel image!`，
        然后回退 B 槽原厂系统 —— 也就是「刷完重启还是原厂」。
        返回 (vid | None, 说明)。

        两种读法都试：原厂 busybox 的 hexdump 不一定带 `-s`，所以优先用
        `dd ... skip=` 管道（dd 走 lseek，不会真读 4 MiB）。
        """
        dev = f"/dev/mtd{self.f.HX5_VID_MTD}"
        off = self.f.HX5_VID_OFFSET
        cmds = (
            f"dd if={dev} bs=1 skip={off} count=16 2>/dev/null | hexdump -C",
            f"hexdump -C -s {off} -n 16 {dev} 2>/dev/null",
        )
        last = f"读 {dev} +0x{off:x} 失败（命令都没输出）"
        for cmd in cmds:
            try:
                out = self.f.run_cmd(tn, cmd, timeout=60)
            except Exception as e:  # noqa: BLE001
                last = f"读 {dev} +0x{off:x} 失败（{e!r}）"
                continue
            vid, note = self._hx5_parse_vid_hexdump(out, dev, off)
            if vid is not None:
                return vid, note
            last = note
            if "不是 ZXICVID 标记" in note:
                # 命令生效、位置也对，只是这块板子这个位置不是 VID → 别换命令再试了
                return None, note
        return None, last

    def _hx5_fit_conf_names(self, payload):
        """FIT 里有哪些 conf@XXXXXXXX 配置节点（载荷前 16 MiB 扫一遍）。"""
        return sorted({m.decode("ascii")
                       for m in re.findall(rb"conf@[0-9a-fA-F]{8}",
                                           payload[:16 << 20])})

    def _hx5_check_payload(self, path):
        """检查过渡固件是不是「zxboot 认得的中兴包」。

        2026-12-07 真机实验确认的格式（两次独立样本互证）：
          0x00  16 字节魔数 99..44..55..aa
          0x24  镜像名（ASCII，如 "ImmortalWrt "）
          0x50  1
          0x54  总长 = 480 + 载荷长
          0x58  载荷长
          0x5c  480（头长）
          0x60  crc32(载荷)
          0x68  总长（与 0x54 重复）
          0x70..0x88  分区地址常量（0x200000/0x2000000/0x2200000/…）
          0x110 crc32(头[0x14:0x110])   ← 头自身的校验，改任何字段都要重算
          其余为厂商字符串 / 0xFF 填充

        直接把裸 FIT（d00dfeed 在第 0 字节）写进 mtd3 是**起不来**的：
        zxboot 会当它没有合法头、跳过 A 槽回退 B 槽（真机遇到过两次）。
        所以这里必须要求「480 字节头 + FIT」，并且把两个 CRC 都算一遍。
        """
        import struct
        import zlib

        size = os.path.getsize(path)
        with open(path, "rb") as fp:
            head = fp.read(480)
            body = fp.read(0x100000 - 480)
        if head[:16] != self.f.HX5_TRANSITION_MAGIC:
            if self.f.HX5_FIT_MAGIC in head + body:
                return False, (
                    "缺少中兴 480 字节头（FIT 直接在第 0 字节）：这种裸 FIT 写进 "
                    "mtd3 后 zxboot 会拒绝加载、直接回退 B 槽原厂系统。\n"
                    "    请用 python3 hx5_pack_initramfs.py --fit 你的裸FIT.bin "
                    "打包成带头镜像（头模板取自备份里的 mtd3），再指定那个文件。")
            return False, ("既没有中兴 480 字节头、前 1 MiB 里也找不到 FIT 魔数 "
                           "d0 0d fe ed，这不像 initramfs.itb，拒绝写入。")
        total, payload, hdrsz = struct.unpack_from("<3I", head, 0x54)
        crc_payload = struct.unpack_from("<I", head, 0x60)[0]
        dup_total = struct.unpack_from("<I", head, 0x68)[0]
        crc_head = struct.unpack_from("<I", head, 0x110)[0]
        if hdrsz != 480:
            return False, f"头长字段是 {hdrsz}，不是 480，不是这种格式。"
        if payload <= 0:
            return False, "头里写的载荷长是 0，文件不对。"
        if 480 + payload > size:
            return False, (f"头里写的载荷长 {payload} 超过文件实际大小 {size}，"
                           "文件被截断了。")
        # 载荷 CRC：按头里的长度算（厂商样本里允许尾部有几百字节slack，
        # 实测 zxboot 只看这 payload 字节，多出来的尾巴会被忽略）
        crc = 0
        with open(path, "rb") as fp:
            fp.seek(480)
            left = payload
            while left > 0:
                chunk = fp.read(min(1 << 20, left))
                if not chunk:
                    break
                left -= len(chunk)
                crc = zlib.crc32(chunk, crc)
        crc &= 0xffffffff
        if crc != crc_payload:
            return False, (f"载荷 CRC 不符（头里 {crc_payload:#010x} / 实算 "
                           f"{crc:#010x}）：文件在打包后被改过。")
        want_head = zlib.crc32(head[0x14:0x110]) & 0xffffffff
        if want_head != crc_head:
            return False, (f"头 CRC 不符（头里 {crc_head:#010x} / 实算 "
                           f"{want_head:#010x}）：改过头字段但没重算校验。")
        # 头的魔数对了还要确认后面的确是 FIT
        if body[:4] != self.f.HX5_FIT_MAGIC:
            return False, ("480 字节头后面不是 FIT（找不到 d0 0d fe ed），"
                           "这不像 initramfs.itb。")
        extra = size - (480 + payload)
        tail = f"，尾部 {extra} 字节不在头的范围内（zxboot 会忽略）" if extra else ""
        with open(path, "rb") as fp:
            fp.seek(480)
            confs = self._hx5_fit_conf_names(fp.read())
        conf_txt = ("；FIT 配置节点: " + ", ".join(confs)) if confs else "；FIT 里没找到 conf@ 节点"
        return True, (f"{size} 字节 / {size / 1048576:.2f} MiB，"
                      f"中兴 480 字节头 + FIT，两个 CRC 都对得上{tail}{conf_txt}")

    def hx5_vid_report(self, tn):
        """只读体检：设备 VID + 固件里的 conf@ 节点（不写任何分区）。

        刷机流程里已经有一道硬闸（hx5_flash_transition），这里把同一份判断
        单独暴露出来，方便在真机上先看清楚再决定刷不刷：
          · 设备到底报什么 VID（mtd7 +0x400000 的 16 字节原样打出来）；
          · 现在启动槽是哪个（改槽/救回原厂时用得上）；
          · 本机固件的两个 CRC 过不过、里面有哪些 conf@ 变体。
        返回 True 表示「能对上、可以刷」，False 表示有问题（退出码非 0）。
        """
        f = self.f
        print("\n" + "-" * 56)
        print("[*] 只读体检：设备 VID + 过渡固件里的配置节点")
        print("    这个模式不写、不擦、不重启，只读。")
        print("-" * 56)

        vid, note = self._hx5_read_zxic_vid(tn)
        print(f"[*] 设备侧（{f.HX5_VID_MTD} 号分区 +0x{f.HX5_VID_OFFSET:x}）")
        raw = f.run_cmd(
            tn, f"hexdump -C -s {f.HX5_VID_OFFSET} -n 16 /dev/mtd{f.HX5_VID_MTD}",
            timeout=60)
        for line in (raw or "").splitlines():
            line = line.strip()
            # run_cmd 的原始回显里混着命令本身和提示符（真机是 `~ $`），
            # 只挑十六进制行打印，别把 shell 噪声当成数据。
            if not line or "hexdump" in line or line.endswith("$"):
                continue
            print(f"    {line}")
        if vid is None:
            print(f"[!] {note}")
            print("    读不到 VID 时工具不会拦刷机，但也就没法核对 conf@；")
            print("    如果启动日志报 Could not find configuration node，就是这里。")
        else:
            print(f"[✓] {note}")

        try:
            slot, head, flag = self._hx5_read_boot_slot(tn)
            print(f"[*] 当前启动槽: {slot}"
                  f"（{'A 槽 mtd3' if slot == 0 else 'B 槽 mtd6 原厂'}）")
            if head:
                print(f"    mtd7 头部: {head}")
            if flag:
                print(f"    /tagparam/flag_type: {flag}"
                      "（启动计数，不是槽号）")
        except Exception as e:  # noqa: BLE001
            print(f"[!] 启动槽读不出来：{e!r}")

        path = f.find_hx5_file(f.HX5_TRANSITION_FILE)
        if not path:
            print(f"\n[!] 本机找不到过渡固件 {f.HX5_TRANSITION_FILE}")
            print("    （文件名/路径可在 config.ini 的 [hx5] transition_file 里改）")
            print("[*] 本次只报了设备侧信息；把固件放到程序同目录再跑一次即可比对。")
            return vid is not None

        print(f"\n[*] 本机固件: {os.path.basename(path)}")
        print(f"    大小 {os.path.getsize(path)} 字节，sha256 {f._sha256sum(path)}")
        ok, why = self._hx5_check_payload(path)
        if not ok:
            print(f"[✗] 固件体检不通过：{why}")
            print("[✗] 这个文件刷进去起不来，先修固件（见 README）。")
            return False
        print(f"[✓] 固件体检通过：{why}")

        with open(path, "rb") as fp:
            fp.seek(480)
            confs = self._hx5_fit_conf_names(fp.read())
        if not confs:
            print("[✗] FIT 里一个 conf@ 节点都没找到，这不像能启动的 FIT。")
            return False
        print(f"    固件里的配置节点: {', '.join(confs)}")

        if vid is None:
            print("\n[!] 设备 VID 读不到，没法确认哪个节点是它的；"
                  "按上面列表自己核对一下。")
            return True
        want = f"conf@{vid:08x}"
        if want in confs:
            print(f"\n[✓] 对得上：设备 VID 0x{vid:08x} → 固件里有 {want}。")
            print("[✓] 可以刷（刷机流程里还会再核一次）。")
            return True
        print(f"\n[✗] 对不上：设备 VID 0x{vid:08x} 需要 {want}，"
              f"固件里只有 {', '.join(confs)}。")
        print("    → 这样刷进去 zxboot 会报 Could not find configuration node，")
        print("      重启仍然回原厂。修法：")
        print(f"      · 重编固件时把 DEVICE_DTS_CONFIG 改成 0x{vid:08x}；或")
        print(f"      · 把 FIT 里的 conf@ 名字换成 {want}，再用")
        print("        python3 hx5_pack_initramfs.py --fit … 套上 480 字节头。")
        return False

    def hx5_flash_transition(self, tn, local_ip):
        """把过渡系统（initramfs）写进 A 槽 mtd3。

        只写这一个分区：B 槽 mtd6 的原厂内核一个字节都不动，所以即使这张
        过渡系统起不来，zxboot 也会自动退回原厂系统。
        """
        print("\n" + "-" * 56)
        print(f"[*] 刷过渡系统到 mtd{self.f.HX5_TRANSITION_MTD}（A 槽 kernel0）")
        print("-" * 56)

        path = self.f.find_hx5_file(self.f.HX5_TRANSITION_FILE)
        if not path:
            print(f"[!] 找不到过渡固件 {self.f.HX5_TRANSITION_FILE}")
            print("[!] 请把 ZWRT 的 "
                  "immortalwrt-zte-zx279133-cmdc_hx5-9salite-initramfs.itb")
            print(f"    复制到本工具同目录并改名为 {self.f.HX5_TRANSITION_FILE}")
            print("    （也可以在 config.ini 的 [hx5] transition_file 里写绝对路径）")
            return False

        ok, note = self._hx5_check_payload(path)
        if not ok:
            print(f"[!] {note}")
            return False

        size = os.path.getsize(path)
        part_size = self.f.MTD_SIZES.get(self.f.HX5_TRANSITION_MTD)
        if part_size and size > part_size:
            print(f"[!] 固件 {size} 字节 > mtd{self.f.HX5_TRANSITION_MTD} "
                  f"容量 {part_size} 字节，放不下。")
            return False

        print(f"    文件: {os.path.basename(path)}（{note}）")
        vid, vid_note = self._hx5_read_zxic_vid(tn)
        if vid is None:
            print(f"[!] {vid_note}")
            print("    没法核对 FIT 里的配置节点，只能照刷；如果启动日志报")
            print("    「Could not find configuration node」，那就是这里没对上。")
        else:
            with open(path, "rb") as fp:
                fp.seek(480)
                confs = self._hx5_fit_conf_names(fp.read())
            want = f"conf@{vid:08x}"
            print(f"    本机: {vid_note}")
            if want not in confs:
                print(f"[✗] 固件里没有本机 VID 对应的配置节点 {want}")
                print(f"    固件里只有: {', '.join(confs) if confs else '（一个 conf@ 都没找到）'}")
                print("    → 这样刷进去 zxboot 会报 Could not find configuration node，")
                print("      重启仍然回原厂系统。**未擦除、未写入任何分区。**")
                print("    修法见 README「编译这一版固件时的坑」：重编时把")
                print(f"    DEVICE_DTS_CONFIG 改成 0x{vid:08x}（conf@{vid:08x}），")
                print("    或者把 FIT 里的 conf@ 名字换成它，再用 hx5_pack_initramfs.py 套头。")
                return False
            print(f"[✓] 固件里有本机配置节点 {want}（FIT 共 {len(confs)} 个 conf@ 变体）")
        print(f"    目标: /dev/mtd{self.f.HX5_TRANSITION_MTD}（A 槽，{part_size} 字节）")
        print(f"    B 槽 /dev/mtd{self.f.HX5_TRANSITION_MTD + 3}（原厂内核）不会被改动。")

        expected_sha = self.f._sha256sum(path)
        tmpdir, _copy = self._hx5_ascii_copy(path, "hx5_initramfs.bin")
        try:
            with self.f.start_temp_server(serve_dir=tmpdir, recv_dir=tmpdir,
                                          local_ip=local_ip,
                                          allow_ip=self.f.NET.router_ip) as srv:
                print(f"[*] 主机临时 HTTP 服务器: http://{local_ip}:{srv.port}")
                ok, _ = self.f.probe_host_reachable(tn, local_ip, srv.port)
                if not ok:
                    print("[!] 设备连不上这个地址，先不写入。")
                    self.f.firewall_help(srv.port, local_ip)
                    return False
                free = self.f.run_cmd(tn, "df -k /tmp | tail -n 1", timeout=30)
                if free.strip():
                    print(f"    设备 /tmp: {free.strip()}")
                if not self._hx5_upload(tn, local_ip, srv.port, "hx5_initramfs.bin",
                                        self.f.HX5_TRANSITION_REMOTE, size,
                                        timeout=900):
                    return False
        finally:
            import shutil
            shutil.rmtree(tmpdir, ignore_errors=True)

        print("[*] 校验设备上的文件 ...")
        out = self.f.run_cmd(tn, f"sha256sum {self.f.HX5_TRANSITION_REMOTE}",
                             timeout=600)
        m = re.search(r"\b([0-9a-f]{64})\b", out)
        if not m or m.group(1) != expected_sha:
            print(f"[!] 设备上的文件校验失败（{m.group(1) if m else '无输出'}）")
            print("[!] 未擦除、未写入任何分区。")
            return False
        print("[✓] 校验通过（传输过程没有损坏）")

        print(f"[*] flash_eraseall /dev/mtd{self.f.HX5_TRANSITION_MTD} ...（32 MiB，慢）")
        out = self.f.run_cmd(
            tn, f"flash_eraseall /dev/mtd{self.f.HX5_TRANSITION_MTD}; echo ERASE_RC=$?",
            timeout=600)
        if "ERASE_RC=0" not in out:
            print(f"[!] 擦除失败：{out.strip()[-300:]}")
            print("[!] A 槽现在可能是空的：重跑本工具即可，B 槽原厂还在。")
            return False

        print(f"[*] nandwrite -p /dev/mtd{self.f.HX5_TRANSITION_MTD} ..."
              f"（请勿断电）")
        out = self.f.run_cmd(
            tn, f"nandwrite -p /dev/mtd{self.f.HX5_TRANSITION_MTD} "
                f"{self.f.HX5_TRANSITION_REMOTE}; echo WRITE_RC=$?", timeout=1800)
        if "WRITE_RC=0" not in out:
            print(f"[!] 写入失败：{out.strip()[-300:]}")
            print("[!] 重跑本工具即可；B 槽原厂内核仍在。")
            return False
        print("[✓] 写入完成")

        print(f"[*] 回读 /dev/mtd{self.f.HX5_TRANSITION_MTD} 校验 ...")
        self.f.run_cmd(tn, "sync", timeout=120)
        blocks = (size + 4095) // 4096
        out = self.f.run_cmd(
            tn, f"dd if=/dev/mtd{self.f.HX5_TRANSITION_MTD} bs=4096 "
                f"count={blocks} 2>/dev/null | head -c {size} | sha256sum",
            timeout=900)
        m = re.search(r"\b([0-9a-f]{64})\b", out)
        got = m.group(1) if m else None
        if got != expected_sha:
            print(f"[!] 回读校验失败：{got or '(无输出)'}")
            print(f"[!] 期望: {expected_sha}")
            print("[!] 重跑本工具；仍然不行就接 TTL 恢复。B 槽原厂内核未被改动。")
            return False
        print("[✓] mtd3 回读校验通过")

        out = self.f.run_cmd(
            tn, f"hexdump -C -n 16 /dev/mtd{self.f.HX5_TRANSITION_MTD}", timeout=60)
        for line in out.strip().splitlines():
            if re.search(r"[0-9a-f]{2}\s", line):
                print(f"    {line.strip()}")

        self.f.run_cmd(tn, f"rm -f {self.f.HX5_TRANSITION_REMOTE}", timeout=30)
        return True

    def _hx5_trigger_reboot(self, tn):
        """让设备真的重启，并确认连接确实断了。

        真机上踩到的坑：先 `run_cmd(tn, "sync")`、再单独 `tn.write(b"reboot\\n")`
        时，这条 reboot **会被吞掉**（设备根本没重启，流程却以为发了，
        于是用户以为「刷完没反应」）。改成一条命令里带 sync + reboot，
        然后一直读到连接断开为止；读不到断开就明确警告，让人手动重启。
        """
        try:
            tn.write(b"sync; reboot\n")
            flush = getattr(tn, "flush", None)
            if callable(flush):
                flush()
        except Exception as e:  # noqa: BLE001
            print(f"[!] 发送 reboot 失败（{e!r}），请手动重启设备。")
            return False
        deadline = time.time() + 30
        while time.time() < deadline:
            try:
                chunk = tn.read_some() if hasattr(tn, "read_some") else b""
            except Exception:  # noqa: BLE001
                chunk = b""
            if not chunk:
                # telnet 会话随重启断开时 read 会拿不到数据/抛异常
                time.sleep(0.5)
                try:
                    tn.write(b"")
                except Exception:  # noqa: BLE001
                    print("[✓] 设备已断开（正在重启）")
                    return True
                continue
        print("[!] 30 秒内没看到设备断开：自动重启可能没生效。")
        print("    请手动断电重插（或按复位键），再等 1~2 分钟访问 http://192.168.1.1/")
        return False

    def hx5_flash_flow(self, tn, local_ip):
        """HX5 刷机总流程：确认启动槽 → 写过渡系统到 mtd3 → 重启。

        只碰 mtd3（必要时加上 mtd7 的**第一个**擦除块）；
        mtd1（boot/U-Boot）、mtd2（parameter tags）、mtd14（光模块校准）
        以及 mtd7 里 0x400000 处的 ZXICVID 全都不会被触碰。
        """
        ok, patched = self.f.hx5_ensure_boot_slot(tn, local_ip)
        if not ok:
            print("\n[✗] 启动槽没处理好，已中止，未刷写 mtd3。")
            return False

        if not self.f.hx5_flash_transition(tn, local_ip):
            print("\n[✗] 过渡系统刷写未完成。")
            if patched:
                print("[!] mtd7 头已经被改成 A 槽，而 A 槽这张过渡系统没写成功 ——")
                print("    下次启动会先试 A 槽、失败后自动退回 B 槽原厂系统。")
                print("    想彻底恢复原状，重跑本工具；或接 TTL 处理。")
            return False

        print("\n" + "=" * 56)
        print("[✓] 过渡系统已写入 A 槽（mtd3）。")
        print("=" * 56)

        print("\n[*] 重启设备进入过渡系统 ...")
        print("    （双启动分区 + 原装 U-Boot 未动，重启是安全的；不需要拔电）")
        self._hx5_trigger_reboot(tn)

        print("\n下一步（本工具不代做）：")
        print("  1. 设备重启后过渡系统跑在内存里，等 1~2 分钟，")
        print("     浏览器打开 http://192.168.1.1/（root，无密码）")
        print("  2. 在过渡系统里 sysupgrade 刷正式固件：")
        print("       immortalwrt-zte-zx279133-cmdc_hx5-9salite-squashfs-sysupgrade.bin")
        print("     命令行：sysupgrade -n /tmp/那个文件")
        print("     （它会写 kernel1 + 建 211 MiB 跨段 UBI，重启后从 kernel1 起）")
        print("  3. 重启时串口出现 `search kernel0 image failed` 是正常的：")
        print("     原厂 zxboot 会自动从 kernel1 启动正式系统。")
        print("")
        print("[!] 想回原厂：把 mtd7 头的 BootImageNum 改回 1（或写回备份的")
        print("    mtd6 原厂分区），本工具不代做。mtd1（U-Boot）从头到尾没被写过。")
        return True
