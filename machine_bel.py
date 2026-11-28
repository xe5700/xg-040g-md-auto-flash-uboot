# -*- coding: utf-8 -*-
"""贝尔（XG-040G-MD / XG-140G-MD）的机型动作。

整套网页 CGI（/system.cgi）+ U-Boot 刷写 + stock2ubi 网络恢复都在这里。
烽火和星网锐捷都不走 CGI，所以这些函数只在这个文件里出现。
"""

import os
import re
import sys
import time
import hashlib
import base64
import webbrowser
from machine_base import Machine


class BelMachine(Machine):
    """贝尔 XG-040G-MD 的机型动作。

    硬规矩（与 machine_sg350h.py 相同，改之前先读一遍）：
      1. 不要 import flash —— gui.py 用 spec_from_file_location 加载 flash，
         模块名不注册进 sys.modules，import flash 会拿到另一份实例，配置全串。
      2. 所有外部名字一律写 self.f.XXX，而且必须调用时取；不要写
         "rc = self.f.run_cmd" 这种局部别名，否则自检脚本的 monkey-patch 打不中。
      3. 兄弟函数也一样走 self.f.，不要写 self.other_method（会绕开门面）。
    """

    KEY = "bel"
    FAMILY = "bel"
    NAME = "贝尔 XG-040G-MD"


    def web_base(self):
        """管理网页的根地址（端口随机型变，烽火是 8080）。"""
        return self.f.NET.web_base()


    def _web_get(self, op, url, timeout=10):
        with op.open(url, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8", errors="ignore")


    def _web_post(self, op, url, body=b"data", timeout=10, headers=None):
        """POST 一个 CGI 接口（设备端 cgi 都是这种简单调用）"""
        hdrs = {"Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                "X-Requested-With": "XMLHttpRequest"}
        if headers:
            hdrs.update(headers)
        req = self.f.urllib_request.Request(url, data=body, headers=hdrs)
        try:
            with op.open(req, timeout=timeout) as r:
                return r.status, r.read().decode("utf-8", errors="ignore").strip()
        except self.f.urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8", errors="ignore").strip()


    def _web_login(self):
        """尝试超级账号网页登录，返回 (status, body, opener)；status==299 为成功"""
        base = self.f.web_base()
        cj = self.f.http.cookiejar.CookieJar()
        op = self.f.urllib_request.build_opener(self.f.urllib_request.HTTPCookieProcessor(cj))
        self.f._web_get(op, base + "/")  # 先 GET 首页拿到初始 cookie
        data = self.f.urllib_parse.urlencode(
            {"newMethodLogin": "1", "name": self.f.WEB.username, "pswd": self.f.WEB.password},
            quote_via=self.f.urllib_parse.quote).encode()
        req = self.f.urllib_request.Request(
            base + "/login.cgi", data=data,
            headers={"Content-Type": "application/x-www-form-urlencoded",
                     "X-Requested-With": "XMLHttpRequest"})
        with op.open(req, timeout=10) as resp:
            body = resp.read().decode("utf-8", errors="ignore")
            return resp.status, body, op


    def _web_logout(self, op, quiet=False):
        """主动退出网页登录，释放那个唯一的超级账号会话。"""
        try:
            self.f._web_get(op, self.f.web_base() + "/login.cgi?out")
            if not quiet:
                print("[*] 已退出网页登录（释放会话）")
        except Exception:
            pass


    def _telnet_state(self, op):
        """读取网页上的 Telnet 开关状态（页面 JS: telnet_config.TelnetEnable）"""
        _, page = self.f._web_get(op, self.f.web_base() + "/system.cgi?telnet")
        m = re.search(r"(?<!Factory)TelnetEnable\s*:\s*(\d+)", page)
        return m.group(1) if m else None


    def _csrf_token(self, op, page_url):
        """从页面里抓本次会话的 csrf_token。

        设备端每个 POST 都必须带 csrf_token（页面 ajaxSend 自动追加）。
        实测不带 token 的 POST 会返回 302 且**作废当前会话**，所以抓不到就绝不能硬发。
        """
        try:
            st, page = self.f._web_get(op, page_url)
        except Exception:
            return None
        if st != 200:
            return None
        m = re.search(r"csrf_token=([A-Za-z0-9]+)", page)
        return m.group(1) if m else None


    def reboot_router(self, op=None):
        """通过管理页接口重启光猫。

        ⚠️ 端点必须是 POST /system.cgi?reboot（body 为 data），对应管理页
        「设备重启」按钮：/webs/html_cm/management/reboot.html 里
            url: self.location.pathname + "?reboot", data: 'data'

        曾经误用 /devicemanagement.cgi?reboot —— 那个 cgi 其实是**恢复配置**页，
        只处理 ?restore 与 ?restore_factory（后者=恢复出厂，会清掉超级密码和
        所有配置！）。写错一个参数名就可能变成抹机，所以这里显式注释警示，
        并且只允许调用 ?reboot 这一个 query。

        重启会清掉服务端所有网页会话，也是解开 telnet 认证锁定（300s）的办法。
        重启耗时通常 1~3 分钟，期间设备不可达。
        """
        base = self.f.web_base()
        own = op is None
        if own:
            try:
                status, body, op = self.f._web_login()
            except Exception as e:
                print(f"[!] 重启前登录失败: {e!r}")
                return False
            if status != 299:
                print("[!] 重启前无法登录网页（会话可能被占用）。")
                print("    可先用 telnet 以 root 执行 `rm -f /tmp/cgi_session` 释放槽位。")
                return False

        token = self.f._csrf_token(op, base + "/system.cgi?reboot")
        if not token:
            print("[!] 拿不到 csrf_token，拒绝发送重启请求（裸 POST 会作废会话）。")
            if own:
                self.f._web_logout(op, quiet=True)
            return False

        try:
            st, res = self.f._web_post(
                op, base + "/system.cgi?reboot",
                body=f"data&csrf_token={token}".encode(),
                headers={"Referer": base + "/system.cgi?reboot"})
            print(f"[*] 已调用重启接口 POST /system.cgi?reboot（HTTP {st}: {res!r}）")
        except Exception as e:
            print(f"[!] 重启接口调用失败: {e!r}")
            return False
        if own:
            try:
                self.f._web_get(op, base + "/login.cgi?out")
            except Exception:
                pass

        return self.f._wait_after_reboot()


    def _web_login_with_retry(self, retry_seconds=None, purpose="操作"):
        """获取一个可用的超级账号网页会话，返回 (opener, ok)。

        超级账号同一时间只允许一个网页会话：若它已在别的浏览器登录，会返回
        HTTP 200 + "用户xxx已经登录，请稍后重试"。此时先等待会话超时释放
        （retry_seconds，默认 WEB_SESSION_RETRY），仍不通则询问是否重启光猫
        （重启会清掉所有网页会话，是最可靠的解法）。

        **只有贝尔（移动版）有这条单会话限制。** 烽火的网页后端允许多会话，
        实测从不会返回「已经登录」；所以烽火机型不做长等待、也不弹重启询问 ——
        真登录失败就是账号密码不对，等 40 分钟毫无意义，只会让用户以为卡死。
        """
        if self.f.PROFILE.family == "fh":
            retry_seconds = 0
        if retry_seconds is None:
            retry_seconds = self.f.WEB_SESSION_RETRY
        deadline = time.time() + retry_seconds
        while True:
            try:
                status, body, op = self.f._web_login()
            except Exception as e:
                print(f"[!] 网页登录请求失败: {e!r}")
                break

            if status == 299:
                print(f"[✓] 超级账号登录成功（准备{purpose}）")
                return op, True

            # 登录未通过（HTTP 200 + 登录页）
            if "已经登录" in body:
                if self.f.PROFILE.family == "fh":
                    # 理论上到不了这里；真到了说明这版烽火固件也加了限制。
                    print(f"[!] 超级账号 {self.f.WEB.username} 当前已在网页在线（单会话限制）。")
                    print("[!] 烽火机型一般没有这条限制，请先退出光猫网页上的登录，再重试。")
                    break
                remain = max(0, int(deadline - time.time()))
                if remain > 0:
                    print(f"[!] 超级账号 {self.f.WEB.username} 当前已在网页在线（单会话限制），"
                          f"等待其超时释放 ...（剩余约 {remain // 60} 分钟；Ctrl+C 可随时中止）")
                    time.sleep(min(self.f.WEB_SESSION_POLL, remain))
                    continue
                # 等了很久仍被占用 → 询问是否重启光猫强行清掉所有会话
                print(f"[!] 等待 {retry_seconds // 60} 分钟后网页会话仍被占用。")
                print("[!] 提示：重启光猫会立刻清掉所有网页会话，也是解开 telnet "
                      "认证锁定的办法（本工具用管理页的 /system.cgi?reboot 接口）。")
                try:
                    ans = input("现在重启光猫吗？输入 YES 执行：").strip()
                except EOFError:
                    ans = ""
                if ans == "YES":
                    if self.f.reboot_router():
                        print(f"[*] 重启完成，重新尝试{purpose} ...")
                        deadline = time.time() + retry_seconds
                        continue
                    print("[!] 重启未成功或设备未恢复。")
                break
            m = re.search(r"<font[^>]*>(.*?)</font>", body, re.S)
            print(f"[!] 网页登录失败：{m.group(1).strip() if m else '未知错误（HTTP ' + str(status) + '）'}"
                  f"，请检查 WEB.username / WEB.password 是否与光猫一致。")
            break
        return None, False


    def enable_telnet_via_web(self, retry_seconds=None):
        """通过超级账号网页接口自动开启 Telnet（免拆机）。

        原理（XG-040G-MD 移动版"中国移动 HGW"管理页，已实测）：
          1) login.cgi 接受明文 POST（无需浏览器那套 RSA/AES 加密）：
             newMethodLogin=1&name=超级账号&pswd=超级密码，HTTP 299 表示登录成功；
          2) system.cgi?telnet 只返回配置页，真正开启是页面 JS 发出的
             POST /system.cgi?telnet+on  （注意 + 必须是字面量，不能编码成 %2B；
              设备端不校验页面里的 csrf_token），成功时返回 "Factory Telnet on !"。
          3) 开启后主动 login.cgi?out 退出，释放这个唯一会话。
        """
        if self.f.is_port_open(self.f.NET.router_ip, self.f.NET.telnet_port):
            print(f"[✓] 检测到 Telnet 已开启（{self.f.NET.router_ip}:{self.f.NET.telnet_port}），跳过网页开启步骤。")
            return

        base = self.f.web_base()
        print(f"[*] 通过超级账号登录网页（{self.f.WEB.username}）自动开启 Telnet ...")
        op, ok = self.f._web_login_with_retry(retry_seconds, purpose="开启 Telnet")
        if ok:
            try:
                print(f"[*] 当前 Telnet 开关状态: {self.f._telnet_state(op)}")
            except Exception:
                pass
            try:
                st, res = self.f._web_post(op, base + "/system.cgi?telnet+on")
                print(f"[*] POST system.cgi?telnet+on -> HTTP {st} {res!r}")
            except Exception as e:
                print(f"[!] system.cgi?telnet+on 请求失败: {e!r}")
            # 等待 telnetd 起来
            telnet_ok = False
            for _ in range(15):
                time.sleep(1)
                if self.f.is_port_open(self.f.NET.router_ip, self.f.NET.telnet_port):
                    telnet_ok = True
                    break
            try:
                print(f"[*] 开启后页面状态字段: {self.f._telnet_state(op)}")
            except Exception:
                pass
            self.f._web_logout(op)
            if not telnet_ok:
                print(f"[!] 操作后 Telnet（{self.f.NET.router_ip}:{self.f.NET.telnet_port}）仍未开启，"
                      f"请确认该型号/固件支持本方式，或手动到网页开启。")
                sys.exit(1)
            print("[✓] Telnet 已开启")
            return

        print("[✗] 无法自动开启 Telnet。请手动操作后重试：")
        print("    1) 浏览器登录 http://192.168.1.1（超级账号 " + self.f.WEB.username + " / 超级密码）")
        print("    2) 管理页 → 设备管理 → 设备重启（清掉占用中的网页会话）")
        print("    3) Telnet 设置页点「开启」按钮，或直接运行本工具（检测到 23 端口已开会自动跳过网页步骤）")
        sys.exit(1)


    def enable_ftp_via_web(self, retry_seconds=None):
        """通过超级账号网页接口自动开启 FTP 服务（su 提权的前提）。

        为什么必须开 FTP：提权账号 user_ftp 只在 FTP 服务启用后由 IGD FTP Server
        动态注入 /etc/passwd；没开 FTP 时 `su user_ftp` 会报 su: unknown user user_ftp，
        拿不到 root，也就无法读 /dev/mtd*（dd 会被 busybox 直接拒绝）。

        原理（/storage.cgi 就是管理页的"FTP 服务器"页面，已实测）：
          1) GET /storage.cgi，从页面里抓 csrf_token（每次会话不同）；
          2) POST /storage.cgi?ftp_config，body 为 ftp_en=true&csrf_token=<token>，
             需带 Referer: http://<ip>/storage.cgi；
          3) 回读页面 FtpEnable 字段确认；端口 21 约 1 秒内变为 OPEN。

        注意：**不带 csrf_token 的 POST 会返回 302 并作废当前会话**，所以必须抓取。
        """
        if self.f.is_port_open(self.f.NET.router_ip, self.f.FTP_PORT):
            print(f"[✓] 检测到 FTP 已开启（{self.f.NET.router_ip}:{self.f.FTP_PORT}），跳过网页开启步骤。")
            return

        base = self.f.web_base()
        print(f"[*] 通过超级账号登录网页（{self.f.WEB.username}）自动开启 FTP ...")
        op, ok = self.f._web_login_with_retry(retry_seconds, purpose="开启 FTP")
        if not ok:
            print("[✗] 无法自动开启 FTP。请手动操作后重试：")
            print("    浏览器登录 http://192.168.1.1 → 存储/FTP 页面 → 勾选「FTP 服务器」并保存")
            sys.exit(1)

        try:
            _, page = self.f._web_get(op, base + "/storage.cgi")
            m = re.search(r"csrf_token=([A-Za-z0-9]+)", page)
            if not m:
                print("[!] 没能从 /storage.cgi 页面里抓到 csrf_token，无法安全提交。")
                self.f._web_logout(op)
                sys.exit(1)
            token = m.group(1)
            cur = re.search(r"FtpEnable\s*:\s*(\d+)", page)
            print(f"[*] 当前 FTP 开关状态: {cur.group(1) if cur else '未知'}")

            body = f"ftp_en=true&csrf_token={token}".encode()
            req = self.f.urllib_request.Request(
                base + "/storage.cgi?ftp_config", data=body,
                headers={"Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                         "X-Requested-With": "XMLHttpRequest",
                         "Referer": base + "/storage.cgi"})
            with op.open(req, timeout=15) as r:
                st = r.status
                r.read()
            print(f"[*] POST storage.cgi?ftp_config (ftp_en=true) -> HTTP {st}")

            ftp_ok = False
            for _ in range(20):
                time.sleep(1)
                if self.f.is_port_open(self.f.NET.router_ip, self.f.FTP_PORT):
                    ftp_ok = True
                    break
            try:
                _, page2 = self.f._web_get(op, base + "/storage.cgi")
                m2 = re.search(r"FtpEnable\s*:\s*(\d+)", page2)
                print(f"[*] 开启后页面状态字段: {m2.group(1) if m2 else '未知'}")
            except Exception:
                pass
        finally:
            self.f._web_logout(op)

        if not ftp_ok:
            print(f"[!] 操作后 FTP（{self.f.NET.router_ip}:{self.f.FTP_PORT}）仍未开启。")
            print("[!] 没有 FTP 就无法用 su user_ftp 提权，备份/刷写都无法进行。")
            sys.exit(1)
        print("[✓] FTP 已开启（su user_ftp 提权路径已就绪）")


    def flash_uboot(self, tn, local_ip, model_name="", part_number=""):
        """用 HTTP 上传 U-Boot 并 dd 写入 /dev/mtdblock0，然后回读校验（危险操作）

        model_name / part_number 是设备自报的机型与物料号（collect_device_info
        拿到的 ModelName / PartNumber）。传进来是为了在**写任何字节之前**拦掉
        已知会变砖的机型，见 check_uboot_flash_allowed()。
        """
        # === 第一道闸：机型/物料号黑名单 ===
        # 放在最前面，连 curl 检测都不做 —— 黑名单机型不该有任何上传动作。
        allowed, reason, _warn = self.f.check_uboot_flash_allowed(model_name, part_number)
        if not allowed:
            print(f"\n[✗] 已中止：{reason}")
            print("[✗] 未向设备写入任何数据。")
            sys.exit(1)

        print("[*] 上传 U-Boot 并使用 dd 写入 /dev/mtd0 ...")

        if not self.f.device_has_curl(tn):
            print("[!] 设备上没有 curl，无法使用 HTTP 方式上传 U-Boot。")
            sys.exit(1)

        uboot_size = os.path.getsize(self.f.UBOOT_FILE)
        with self.f.start_temp_server(serve_dir=".", recv_dir=".", local_ip=local_ip,
                               allow_ip=self.f.NET.router_ip) as srv:
            print(f"[*] 主机临时 HTTP 服务器: http://{local_ip}:{srv.port}")
            ok, _ = self.f.probe_host_reachable(tn, local_ip, srv.port)
            if not ok:
                print("[!] 光猫连不上这个地址，先不下载 U-Boot。")
                self.f.firewall_help(srv.port, local_ip)
                sys.exit(1)
            tn.write(f"curl -s -o /tmp/uboot.bin http://{local_ip}:{srv.port}/{self.f.UBOOT_FILE}\n".encode())
            if not self.f.wait_for(tn, "#", timeout=120):
                print("[!] U-Boot 下载超时")
                self.f.firewall_help(srv.port, local_ip, reason="下载 U-Boot 时设备没连上来。")
                sys.exit(1)

        print("[*] 校验 U-Boot 文件...")
        tn.write(b"sha512sum /tmp/uboot.bin\n")
        ret = self.f.read_until_prompt(tn, ["#".encode()], timeout=30)
        lines = [l for l in ret.split("\n") if l.strip()]
        print("   ", lines[0] if lines else "(无输出)")
        if not lines or not lines[0].startswith(self.f.EXPECTED_SHA512):
            print("[!] U-Boot 校验失败，可能你使用的不是自带的tcboot镜像，程序将继续运行。")
        else:
            print("[✓] U-Boot 校验通过")
            # sys.exit(1)

        # === 关键：使用 dd 写入 /dev/mtdblock0 ===
        # 为什么写完不能立刻回读判定（实测踩过）：
        #   /dev/mtdblock0 是**块设备**，dd 写下去的数据先落到 block 层的页缓存，
        #   dd 退出（close）只保证把数据交给 mtdblock，**不保证**已经写进 flash
        #   芯片：mtdblock 由内核的 mtd_blktrans 线程异步完成擦除+写入，dd 返回时
        #   写请求可能还在队列里。而校验用的 /dev/mtd0 是**字符设备**，直接读芯片
        #   （不走块层缓存），所以这时读回来的还是旧数据，要等一会儿才变成新数据。
        #   ⇒ 写完马上读一次就断言失败属于误判，必须轮询等待。
        # 对策：写完先 sync 推一次，然后**轮询回读**直到哈希匹配或超时。
        tn.write(b"dd if=/tmp/uboot.bin of=/dev/mtdblock0; echo DD_RC=$?\n")
        ret = self.f.read_until_prompt(tn, ["#".encode()], timeout=120)
        m = re.search(r"DD_RC=(\d+)", ret)
        if m and m.group(1) != "0":
            print(f"[!] dd 写入失败（返回码 {m.group(1)}），未做后续校验。")
            sys.exit(1)

        if not self.f.verify_mtd_hash(tn, 0, self.f.EXPECTED_SHA512, label="U-Boot"):
            print("[!] 请想办法手动还原回去，以免你的光猫变成砖。")
            sys.exit(1)

        print("[✓] 刷写完成！")


    def check_uboot_flash_allowed(self, model_name, part_number=""):
        """判断当前机型能否刷 tcboot.bin，返回 (allowed, reason, is_warning_only)。

        allowed=False  → 必须中止（黑名单，实测会变砖）
        allowed=True, is_warning_only=True → 放行但要警告（没验证过的机型）
        allowed=True, is_warning_only=False → 正常放行（已知可用）

        **为什么按机型而不是按 MAC/SN 判断**：tcboot 能不能用取决于机器的
        U-Boot 布局与运营商版本，跟单台设备的 MAC 无关；而机型名是设备自己
        从 cfgcli 报上来的，用户改不了，比让用户选下拉框可靠。

        **两条独立证据**（任一命中黑名单就拦）：
          1. `ModelName` —— 主证据，来自 cfgcli/TR069，实测 MF 报 XG-040G-MF
          2. `PartNumber` —— 板级物料号，工厂区烧的，比 TR069 更底层；
             ModelName 读不出来时靠它兜底

        model_name 和 part_number 都为空时按「未知机型」处理 —— 只警告不拦。
        理由：读不到机型名通常是因为设备刚重启 / cfgcli 暂时不可用，直接拒绝
        会让正常的 MD 用户也刷不了；而真正的黑名单机型（MF）是能正常报出
        机型名和物料号的。
        """
        # 只接受「像设备型号」的值：纯 ASCII 字母数字/连字符/下划线/空格。
        # 为什么要过滤：机型档案的中文名（「烽火 HG5585F CT（电信版）」）也可能
        # 顺着 device.json 传进来。它不是设备型号，拿去比对黑名单永远不匹配，
        # 却会让「未知机型 → 警告」这条分支失效 —— 等于静默放行。所以这里
        # 直接把它当成「读不到型号」处理。
        raw = (model_name or "").strip()
        if raw and not all(c.isascii() and (c.isalnum() or c in "-_ ") for c in raw):
            raw = ""
        norm = self.f._norm_model_name(raw)
        part = (part_number or "").strip().upper()

        # --- 证据 1：机型名黑名单 ---
        for bad in self.f.UBOOT_FLASH_BLOCKED_MODELS:
            if norm and norm == self.f._norm_model_name(bad):
                return False, (
                    f"本机是 {raw}，**禁止**刷入 tcboot.bin！\n\n"
                    f"已有用户给 {bad} 刷 tcboot 后直接变砖，\n"
                    "只能拆机接串口进 XMODEM 模式救砖（耗时且不保证成功）。\n\n"
                    "tcboot.bin 只适配贝尔 XG-040G-MD / XG-140G-MD（移动版）。"), False

        # --- 证据 2：物料号黑名单（机型名读不到时的兜底）---
        for bad in self.f.UBOOT_FLASH_BLOCKED_PARTNUMBERS:
            if part and part == bad.upper():
                shown = raw or "读不到机型名"
                return False, (
                    f"本机物料号 {part}（{shown}）属于 **禁止** 刷 tcboot 的批次！\n\n"
                    "实测该物料号对应的机型是 XG-040G-MF，\n"
                    "刷 tcboot 后直接变砖，只能拆机接串口进 XMODEM 救砖。\n\n"
                    "tcboot.bin 只适配贝尔 XG-040G-MD / XG-140G-MD（移动版）。"), False

        # --- 未验证机型：放行但警告 ---
        for untested in self.f.UBOOT_FLASH_UNTESTED_MODELS:
            if norm and norm == self.f._norm_model_name(untested):
                return True, (
                    f"本机是 {raw} —— 这个机型**没有验证过**能否用 tcboot.bin。\n\n"
                    f"{untested} 和 {self.f.UBOOT_FLASH_BLOCKED_MODELS[0]} 都是 AN7583 芯片，\n"
                    f"而 tcboot.bin 是给 AN7581（XG-040G-MD / XG-140G-MD）编的；\n"
                    f"{self.f.UBOOT_FLASH_BLOCKED_MODELS[0]} 已经实测刷了必砖，\n"
                    f"{untested} 目前只是没人试过。\n\n"
                    "如果继续，出问题只能拆机用 XMODEM 救砖。"), True

        # --- 两个字段都读不到：未知机型，警告 ---
        if not norm and not part:
            return True, (
                "读不到设备机型名和物料号，无法确认 tcboot.bin 是否适用本机。\n"
                "tcboot.bin 只适配贝尔 XG-040G-MD / XG-140G-MD（移动版）；\n"
                "XG-040G-MF 实测刷入后变砖，只能拆机用 XMODEM 救砖。"), True

        return True, "", False


    def verify_mtd_hash(self, tn, index, expected_sha, label=None,
                        timeout=None, interval=None):
        """回读 /dev/mtd{index} 并校验 SHA512，**轮询等待写入生效**。

        写 mtdblock 后数据要过一会儿才真正进 flash（见 flash_uboot 注释），
        所以这里不能读一次就下结论：循环「sync → dd 回读 → sha512sum」直到
        匹配或超时。返回 True/False。

        注意读取用 /dev/mtdN（字符设备，直读芯片）而不是 /dev/mtdblockN
        （块设备，会命中 mtdblock 自己的缓存，可能读到还没写下去的旧数据）。
        """
        if label is None:
            label = f"mtd{index}"
        if timeout is None:
            timeout = self.f.FLASH_VERIFY_TIMEOUT
        if interval is None:
            interval = self.f.FLASH_VERIFY_INTERVAL

        print(f"[*] 回读 /dev/mtd{index} 校验 {label}（数据生效有延迟，最多轮询 "
              f"{timeout} 秒，每 {interval} 秒一次）...")
        deadline = time.time() + timeout
        attempt = 0
        while True:
            attempt += 1
            # sync 把 block 层脏页推给 mtdblock，并促使它尽快写入芯片
            self.f.run_cmd(tn, "sync", timeout=60)

            self.f.drain(tn)   # 先排空，否则上一步的 '#' 会让 expect 立刻返回空输出
            tn.write(f"dd if=/dev/mtd{index} of=/tmp/_verify_mtd{index}.bin "
                     f"2>/dev/null; sha512sum /tmp/_verify_mtd{index}.bin\n".encode())
            ret = self.f.read_until_prompt(tn, ["#".encode()], timeout=120)
            m = re.search(r"\b([0-9a-f]{128})\b", ret)
            got = m.group(1) if m else None
            print(f"    第 {attempt} 次回读: {got or '(无输出)'}")

            if got == expected_sha:
                print(f"[✓] {label} 校验通过（第 {attempt} 次回读）")
                return True

            if time.time() >= deadline:
                print(f"[!] {label} 校验失败：轮询 {timeout} 秒后回读仍与期望不符"
                      f"（最后一次: {got or '(无输出)'}）。")
                return False
            print(f"[!] 第 {attempt} 次回读仍是旧数据，{interval} 秒后重试 ...")
            time.sleep(interval)


    def find_stock2ubi(self, path=None):
        """定位 an758x-stock2ubi 可执行文件，返回绝对路径；找不到返回 None。

        查找顺序（同 find_resource 的思路：**工具目录优先**，方便用户自行替换）：
          1. 显式 --stock2ubi-file 指定的路径（绝对路径直接用）
          2. exe 所在目录（PyInstaller 打包后，二进制跟 exe 放一起）
          3. 打包资源目录 sys._MEIPASS
          4. 本模块所在目录（源码运行时就是项目根）
          5. 当前工作目录
        """
        names = [path] if path else [self.f.STOCK2UBI_FILE]
        roots = []
        if getattr(sys, "frozen", False):
            roots.append(os.path.dirname(os.path.abspath(sys.executable)))
            _mp = getattr(sys, "_MEIPASS", None)
            if _mp:
                roots.append(_mp)
        roots.append(os.path.dirname(os.path.abspath(self.f.__file__)))
        roots.append(os.getcwd())

        for name in names:
            if not name:
                continue
            if os.path.isabs(name):
                if os.path.isfile(name):
                    return name
                continue
            for root in roots:
                cand = os.path.join(root, name)
                if os.path.isfile(cand):
                    return os.path.abspath(cand)
        return None


    def run_stock2ubi(self, tn, local_ip, filepath, ignore_kernel=False,
                      open_browser=True):
        """上传 an758x-stock2ubi 到设备 /tmp、chmod +x、后台运行，等 3333 端口起来。

        这一步只负责「把工具送上去并跑起来」。真正刷 U-Boot 的动作在它自己的网页里
        （http://设备IP:3333/）：先备份需要保留的分区，再上传对应机型的
        preloader.bin（不要用 firstblock.bin，成砖率高）和 AN758x U-Boot 的
        bl31-u-boot.fip，
        重启后访问 http://192.168.0.1/ 继续安装。本工具不代劳那部分 ——
        那是 pbs05/an758x-stock2ubi 的界面，由它自己实现最可靠。

        设备侧是 aarch64 静态 ELF，不依赖固件里的库；启动时会检查内核 release
        是否为 5.4.55（本机型正好是），--ignore-kernel-version 可跳过该检查。
        """
        fname = os.path.basename(filepath)
        fdir = os.path.dirname(os.path.abspath(filepath)) or "."
        size = os.path.getsize(filepath)
        local_sha = self.f._sha256sum(filepath)
        print(f"[*] an758x-stock2ubi: {filepath}（{size} 字节）")
        print(f"    SHA256 {local_sha}")

        if not self.f.device_has_download(tn):
            print("[!] 设备上既没有 curl 也没有 wget，无法把 an758x-stock2ubi 送上去。")
            sys.exit(1)

        # --- 0. 先杀掉可能还在跑的旧实例 ---
        # 必须在**上传之前**杀：Linux 不允许覆盖正在运行的可执行文件，
        # 否则 wget 报 `can't open '...': Text file busy`（实测踩过）。
        # 之前 killall 放在 chmod 之后，用户重复点按钮就必然失败。
        self.f.run_cmd(tn, "killall an758x-stock2ubi 2>/dev/null; echo KILLED", timeout=30)
        if self.f.is_port_open(self.f.NET.router_ip, self.f.STOCK2UBI_PORT, timeout=2):
            # 还没退干净：等它把 3333 让出来（最多 10 秒），否则新实例绑不上
            print(f"[*] 旧实例仍在占用 {self.f.STOCK2UBI_PORT}，等待退出...")
            deadline = time.time() + 10
            while time.time() < deadline and self.f.is_port_open(
                    self.f.NET.router_ip, self.f.STOCK2UBI_PORT, timeout=2):
                time.sleep(1)

        # --- 1. 上传到 /tmp（curl 或 wget，见 device_download）---
        # 下到 .new 再 mv：即使旧进程刚被 SIGTERM、还没完全退出，mv 只是改目录项，
        # 不会碰旧 inode，所以不会被 Text file busy 拦住。
        dl_tmp = self.f.STOCK2UBI_REMOTE + ".new"
        with self.f.start_temp_server(serve_dir=fdir, recv_dir=".", local_ip=local_ip,
                               allow_ip=self.f.NET.router_ip) as srv:
            print(f"[*] 主机临时 HTTP 服务器: http://{local_ip}:{srv.port}")
            ok, _ = self.f.probe_host_reachable(tn, local_ip, srv.port)
            if not ok:
                print("[!] 光猫连不上这个地址，先不上传 stock2ubi。")
                self.f.firewall_help(srv.port, local_ip)
                sys.exit(1)
            url = f"http://{local_ip}:{srv.port}/{self.f.urllib_parse.quote(fname)}"
            out = self.f.device_download(tn, url, dl_tmp, timeout=180)
            if "DL_RC=0" not in (out or ""):
                print(f"[!] an758x-stock2ubi 上传失败：{(out or '').strip()[-300:]}")
                self.f.firewall_help(srv.port, local_ip,
                              reason="上传 stock2ubi 时设备没连上来。")
                sys.exit(1)
        out = self.f.run_cmd(tn, f"mv -f {dl_tmp} {self.f.STOCK2UBI_REMOTE}; echo MV_RC=$?",
                      timeout=30)
        if "MV_RC=0" not in (out or ""):
            print(f"[!] 无法把文件放到 {self.f.STOCK2UBI_REMOTE}：{(out or '').strip()[-300:]}")
            sys.exit(1)

        # --- 2. 校验大小与 SHA256（1MB 左右，传坏了要立刻发现）---
        out = self.f.run_cmd(tn, f"ls -l {self.f.STOCK2UBI_REMOTE}; sha256sum {self.f.STOCK2UBI_REMOTE}",
                      timeout=60)
        print("   ", (out or "").strip().replace("\n", "\n    "))
        m = re.search(r"\b([0-9a-f]{64})\b", out or "")
        if not m or m.group(1) != local_sha:
            print(f"[!] 上传校验失败：期望 {local_sha}，设备上得到 {m.group(1) if m else '(无输出)'}")
            sys.exit(1)
        print("[✓] 上传校验通过（SHA256 一致）")

        # --- 3. 加执行权限 ---
        self.f.run_cmd(tn, f"chmod +x {self.f.STOCK2UBI_REMOTE}", timeout=30)

        # --- 4. 后台运行 ---
        # 旧实例在第 0 步已经杀过了；这里不再重复 killall（刚 mv 上来的新文件
        # 还没运行，杀了也没意义）。
        args = ""
        if ignore_kernel:
            args += " --ignore-kernel-version"
            print("[*] 已加 --ignore-kernel-version（跳过内核 release 5.4.55 检查）")
        log = "/tmp/an758x-stock2ubi.log"
        # nohup + 重定向 + </dev/null：telnet 断开时不给它发 SIGHUP，也不会因
        # stdin 关闭而退出，所以工具能在会话结束后继续在后台跑。
        launch = (f"nohup {self.f.STOCK2UBI_REMOTE}{args} "
                  f"--listen 0.0.0.0:{self.f.STOCK2UBI_PORT} >{log} 2>&1 </dev/null & "
                  f"echo S2U_PID=$!")
        print(f"[*] 后台启动: {launch}")
        out = self.f.run_cmd(tn, launch, timeout=30)
        pid_m = re.search(r"S2U_PID=(\d+)", out or "")
        print(f"[*] 进程 PID: {pid_m.group(1) if pid_m else '(未取到)'}")

        # --- 5. 等 3333 端口起来 ---
        print(f"[*] 等待 {self.f.STOCK2UBI_PORT} 端口就绪（最多 {self.f.STOCK2UBI_WAIT} 秒）...")
        deadline = time.time() + self.f.STOCK2UBI_WAIT
        ready = False
        while time.time() < deadline:
            if self.f.is_port_open(self.f.NET.router_ip, self.f.STOCK2UBI_PORT, timeout=3):
                ready = True
                break
            time.sleep(2)

        log_out = self.f.run_cmd(tn, f"tail -n 20 {log}", timeout=30) or ""
        log_out = log_out.strip()
        if log_out:
            print("[*] an758x-stock2ubi 启动日志:")
            for line in log_out.split("\n"):
                print("    " + line)

        if not ready:
            print(f"[!] {self.f.STOCK2UBI_WAIT} 秒内 {self.f.STOCK2UBI_PORT} 端口未就绪。")
            if "kernel" in log_out.lower() and "5.4.55" in log_out:
                print("[!] 看起来是内核版本检查没过，可加 --stock2ubi-ignore-kernel 重试。")
            print(f"[!] 也可以 telnet 上去手动看日志: tail -n 50 {log}")
            sys.exit(1)

        url = f"http://{self.f.NET.router_ip}:{self.f.STOCK2UBI_PORT}/"
        print(f"\n[✓] an758x-stock2ubi 已在设备后台运行。")
        print(f"    打开 {url} 继续（分区备份由本工具另外完成，不用在网页里点下载）：")
        print(f"    ① 刷写 BL2      —— 上传 preloader.bin（不要用 firstblock.bin）")
        print(f"       ⚠️ firstblock.bin 是整块 boot 区镜像，成功率低、很容易砖")
        print(f"    ② 重建 UBI      —— 首次刷机必须先做，会清空 UBI 内数据")
        print(f"       ⚠️ 重建完 UBI 就是空的：接着必须做完第 ④ 步刷 U-Boot，")
        print(f"          否则第 ⑥ 步启动时 BL2 在 UBI 里找不到 fip 卷，起不来")
        print(f"          （只重建不会弄死机器，补上 U-Boot 就能回来）")
        print(f"    ③ 板级数据      —— 上传 backup_*/{self.f.FACTORY_1M_NAME}（1.0 MiB，非 mtd13）")
        print(f"    ④ 刷写 U-Boot   —— 上传 bl31-u-boot.fip")
        print(f"    ⑤ 刷写系统      —— 上传 QWRT / PONWRT 的 sysupgrade")
        print(f"    ⑥ 启动系统      —— 首次约 1~3 分钟，别断电")
        print(f"       ⚠️ 第 ④ 步没成功就点启动 = 起不来（可接 TTL 用 XMODEM 救）")
        print(f"    重启后访问 http://192.168.0.1/ 继续安装（首次进入恢复页可能要约一分钟）。")
        print(f"    {self.f.UBOOT_LAN_PORT_HINT}")
        print(f"    项目地址: {self.f.STOCK2UBI_PROJECT_URL}")
        print(f"    U-Boot 项目地址: {self.f.STOCK2UBI_UBOOT_URL}")

        if open_browser:
            try:
                import webbrowser
                opened = webbrowser.open(url)
                print(f"[*] 已尝试用默认浏览器打开 {url}（{'成功' if opened else '未成功，请手动打开'}）")
            except Exception as e:  # noqa: BLE001
                print(f"[*] 自动打开浏览器失败（{e}），请手动打开 {url}")


    def _backup_one_stock2ubi(self, i, name, base_url, backup_dir):
        """用一个分区：直接从设备上 stock2ubi 的 HTTP 服务下载 /backup/{i}。

        为什么这条路最省事（烽火实测）：
          - 方向是「主机 → 设备」，属于主机出站连接，不受主机防火墙入站规则
            影响（tftp/curl 那种「设备连主机」会被 firewalld 的 public zone 挡掉，
            实测设备侧报 No route to host / tftp: timeout）；
          - 不需要设备上有 curl/tftp/nc，只要有能跑起来的 an758x-stock2ubi；
          - 实测 3MB 分区 0.4 秒（约 7.5MB/s），比 telnet base64 中转快得多。

        stock2ubi 自己**不做任何校验**（它只把 /dev/mtdN 原样吐出来），所以
        大小校验和 SHA256 都由本函数补上，并最终写进 device.json。
        """
        fname = f"mtd{i}_{name}.bin"
        filepath = os.path.join(backup_dir, fname)
        print(f"  → 备份 mtd{i} ({name}) ...")
        try:
            os.remove(filepath)
        except OSError:
            pass

        url = f"{base_url}/backup/{i}"
        h = hashlib.sha256()
        got = 0
        t0 = time.time()
        try:
            with self.f.urllib_request.urlopen(url, timeout=120) as r, open(filepath, "wb") as f:
                while True:
                    chunk = r.read(256 * 1024)
                    if not chunk:
                        break
                    f.write(chunk)
                    h.update(chunk)
                    got += len(chunk)
        except Exception as e:  # noqa: BLE001
            print(f"[!] 从 {url} 下载 mtd{i} ({name}) 失败：{e}")
            sys.exit(1)

        self.f._check_backup_file(i, name, filepath)
        dt = max(time.time() - t0, 1e-6)
        print(f"    SHA256 {h.hexdigest()}")
        print(f"    耗时 {dt:.1f}s（{got / 1024 / dt:.0f} KB/s）")


    def _stock2ubi_ensure_running(self, tn, local_ip, ignore_kernel=False):
        """确保设备上的 an758x-stock2ubi 正在跑，返回它的 base URL。

        已经有人在跑（3333 端口在监听）就直接复用 —— 可能是用户自己在网页里
        开的，没必要杀掉重开。
        """
        if self.f.is_port_open(self.f.NET.router_ip, self.f.STOCK2UBI_PORT, timeout=2):
            print(f"[*] {self.f.STOCK2UBI_PORT} 端口已在监听，复用设备上已有的 an758x-stock2ubi。")
            return f"http://{self.f.NET.router_ip}:{self.f.STOCK2UBI_PORT}"

        path = self.f.find_stock2ubi()
        if not path:
            print(f"[!] 找不到 {self.f.STOCK2UBI_FILE}，无法用 stock2ubi 方式备份。")
            print("[!] 请把它放到本工具同目录，或用 --stock2ubi-file 指定路径。")
            print(f"[!] 下载地址: {self.f.STOCK2UBI_PROJECT_URL}")
            sys.exit(1)
        self.f.run_stock2ubi(tn, local_ip, path, ignore_kernel=ignore_kernel,
                      open_browser=False)
        return f"http://{self.f.NET.router_ip}:{self.f.STOCK2UBI_PORT}"


    def check_nand_ecc_compat(self, tn, preloader_path=None, block=None, log=print):
        """在设备上查闪存颗粒，并判断将要刷的 preloader 会不会因 ECC 不一致砖机。

        返回 (chip, ok, msg)：
            chip  —— 设备颗粒信息 dict，读不到时为 None
            ok    —— False 表示应该拦下（block=True 时调用方要中止）
            msg   —— 给用户看的中文说明

        为什么要在刷之前查：Winbond W29N02KVSIAF 和 Toshiba TC58NVG1S3HTAI0
        的几何参数完全一样，/proc/mtd 看不出区别；但 uboot-an758x v2026.07-3
        起把前者 soc_ecc_ability 从 8 改成 4，与原厂整片按 8 bit 写入的
        OOB 排布不兼容，刷完 BL2 读不出 fip 卷。详见 nandcheck.py 顶部注释。
        """
        if not self.f.NAND_CHECK_ENABLED:
            return None, True, "已禁用闪存兼容性检查（NAND_CHECK_ENABLED=False）。"

        try:
            import nandcheck
        except Exception as e:  # noqa: BLE001
            # 检查器缺失不该阻断刷机流程（老版本 dist 里可能没有这个文件）
            return None, True, f"无法加载 nandcheck.py（{e}），跳过闪存兼容性检查。"

        chip = nandcheck.detect_nand_chip(
            lambda cmd, t=30: self.f.run_cmd(tn, cmd, timeout=t), log=log)
        if chip is None:
            return None, True, (
                "读不到闪存颗粒信息（dmesg 无探测记录、sysfs 也没有 mtd0），"
                "无法做 ECC 兼容性检查。")

        ok, msg = nandcheck.preloader_safe_for_chip(preloader_path, chip)
        if block is None:
            block = self.f.NAND_CHECK_BLOCK
        if not ok and not block:
            msg += "\n（NAND_CHECK_BLOCK=False，仅警告，继续执行。）"
            ok = True
        return chip, ok, msg

