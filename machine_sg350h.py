"""星网锐捷 SG350H（移动版）专属的刷机 / 开服务动作。

为什么单独一个文件：SG350H 这台机器和贝尔、烽火**没有一处共用**——网页是
中兴系的 .gch 配置页 + AES 固定密钥，备份走 dd|curl，刷机是 mtd7 启动槽
标记 + mtd3 过渡系统。把它们关在一个类里，改这台机器只需要读这一个文件。

**两条硬规矩**（违反会静默出错）：

1. 不要在这里 `import flash`。子类拿到的 self.f 是 flash.py 里的门面对象
   （_Facade），不是模块本体；自己再 import flash 会拿到另一份实例，配置就串了。
2. 所有对外部名字的访问都写 `self.f.XXX`，而且必须是**调用时**取 —— 因为
   config.py 会在运行中直接给 flash.XXX 赋值，自检脚本也会 monkey-patch
   flash.XXX 来做打桩。写成局部别名（`rc = self.f.run_cmd`）会让打桩失效。
"""

import os
import re
import sys
import time

from machine_base import Machine


class Sg350hMachine(Machine):
    """SG350H 的全部机型动作。self.f 是 flash 模块（门面）。"""

    KEY = "sg350h"
    FAMILY = "sg350h"
    NAME = "星网锐捷 SG350H（移动版）"

    def enable_telnet_via_gch(self, host=None, telnet_pwd=None, web_user=None,
                              web_pass=None, enable_wan=False, dry_run=False):
        """星网锐捷 SG350H：走 .gch 配置页 + AES 加密表单提交开启 Telnet。

        为什么和贝尔分开：贝尔只要 POST 一个 `/system.cgi?telnet+on` 就完事，
        而星网锐捷这套要先登录、再从配置页里抓**第二个** session_token，最后提交
        一整个表单（密码还是 AES 加密 + URL 编码的）。细节和踩过的坑都写在
        sg350h_telnet.py 的文档串里，这里只负责接到统一的日志/退出约定上。

        取不到 sg350h_telnet.py 时直接退出 —— 它是普通 import 加载的，靠
        config.ensure_import_path() 把程序目录（exe 同目录优先）放进 sys.path，
        打包时漏带会报 ModuleNotFoundError。
        """
        if self.f._telnet_probe_open():
            print(f"[✓] 检测到 Telnet 已开启（{self.f.NET.router_ip}:{self.f.NET.telnet_port}），跳过开启步骤。")
            return

        try:
            sg = self.f._load_sg_module()
        except Exception as e:  # noqa: BLE001
            print(f"[!] 无法加载 sg350h_telnet.py（{e!r}），请手动开启 Telnet。")
            sys.exit(1)

        host = host or self.f.NET.router_ip
        pwd = telnet_pwd or self.f.PROFILE.telnet_password or sg.TELNET_PASS_DEFAULT
        user = web_user or self.f.WEB.username
        wpwd = web_pass if web_pass is not None else self.f.WEB.password

        print(f"[*] 通过网页（{user}）开启 Telnet：{host}，账号 {sg.TELNET_USER} ...")
        if dry_run:
            print("[*] 只读模式：只读取当前配置，不提交任何修改。")
        res = sg.run(host=host, telnet_pwd=pwd, web_user=user, web_pass=wpwd,
                     enable_wan=enable_wan, dry_run=dry_run, verbose=False)
        for s in res.get("steps") or []:
            print(f"    {'[✓]' if s['ok'] else '[✗]'} {s['step']} {s['detail']}")
        if not res.get("ok"):
            print(f"[!] 开启 Telnet 失败：{res.get('error') or '未知原因'}")
            print("    提示：先确认已经恢复出厂（reset 按住 30 秒以上），"
                  "电脑地址在 192.168.1.x 网段。")
            sys.exit(1)
        print(f"[✓] Telnet 已开启（{host}:{self.f.NET.telnet_port}，账号 {sg.TELNET_USER} / 密码 {pwd}）")
        print("    注意：设备重启后 telnet 会自动关闭，刷机前要重新跑一次。")
        # 端口状态刚变过，缓存里那个「之前是关闭」已经过时；但也不能马上再探
        # 一次（那会把紧接着的登录连接挤进限流窗口）。直接把时间戳归零即可：
        # 下一次 _telnet_probe_open() 会重新真探，而且不会触发冷却等待。
        self.f._TELNET_PROBE["at"] = 0.0

    def _load_sg_module(self):
        """加载 SG350H 后端模块 sg350h_telnet.py。

        A 方案（2026-11）之后就是普通 import：config 模块体已经把程序目录
        （冻结时是 exe 目录 + sys._MEIPASS，且 exe 目录优先）插进 sys.path，
        所以源码跑、命令行跑、打包成 exe 跑都能找到，用户把新版
        sg350h_telnet.py 丢在 exe 同目录也照样生效。
        以前这里有一整套「roots 挨个找 .py + spec_from_file_location」的样板，
        已删除。
        """
        import sg350h_telnet as mod
        return mod

    def _collect_sg_info(self, tn, info):
        """补齐星网锐捷 SG350H 的设备身份（型号 / SN / 版本 / MAC）。

        为什么单独一个函数：SG350H 既没有 cfgcli（贝尔），也没有 fh_tool（烽火），
        上面 collect_device_info 的两条主路在这里全部失效。实测唯一稳定、且
        **不需要 root** 的来源是网页状态页 —— 那 6 个 td 正好是用户报修时会
        被客服问到的字段，属于设备自报的权威值。

        失败不抛异常：备份本身不依赖这些字段，只是 device.json 里少几行。
        """
        def _put(key, value):
            value = (value or "").strip()
            if value and not info.get(key):
                info[key] = value

        # 1) 网页状态页（首选：设备渲染给用户看的字段）
        try:
            mod = self.f._load_sg_module()
            dev = mod.Device(self.f.NET.router_ip, timeout=15)
            if dev.login(self.f.WEB.username, self.f.WEB.password):
                _, body = dev.request(
                    "getpage.gch?pid=1002&nextpage=status_dev_info_t.gch")
                fields = mod.parse_dev_info(body.decode("utf-8", "replace"))
                # 字段名是中文（页面上就这么写的），映射到清单里的英文键
                mapping = {
                    "设备型号": "ModelName",
                    "设备标识号": "SerialNumber",
                    "硬件版本号": "HardwareVersion",
                    "软件版本号": "SoftwareVersion",
                    "BOOT版本号": "BootVersion",
                    "运营商": "Manufacturer",
                }
                for src, dst in mapping.items():
                    _put(dst, fields.get(src))
                print(f"[*] 已从网页状态页读取设备信息"
                      f"（{fields.get('设备型号', '?')} / "
                      f"SN {fields.get('设备标识号', '未知')}）")
        except Exception as e:  # noqa: BLE001
            print(f"[*] 网页状态页读取设备信息失败（{e}），继续用其它来源。")

        # 2) /tagparam/paramtag 兜底（状态页拿不到时补型号/SN）
        if not info.get("ModelName") or not info.get("SerialNumber"):
            try:
                out = self.f.run_cmd(tn, "strings /tagparam/paramtag 2>/dev/null | head -20",
                              timeout=20)
                vals = [ln.strip() for ln in (out or "").splitlines() if ln.strip()]
                for v in vals:
                    # 型号：形如 SG350H / SG350 / SG351H
                    if re.fullmatch(r"SG\d{3}H?", v):
                        _put("ModelName", v)
                    # 硬件版本：形如 HV1.0.350H
                    elif re.fullmatch(r"HV[\d.]+[A-Za-z]?", v):
                        _put("HardwareVersion", v)
                    # 设备标识号：STAR + 8 位十六进制（与 MAC 后 6 字节对应）
                    elif re.fullmatch(r"STAR[0-9A-F]{8}", v):
                        _put("SerialNumber", v)
            except Exception:
                pass

        # 3) MAC：br0 的地址（与贝尔同一路径，实测可读）
        if not info.get("MacAddress"):
            try:
                out = self.f.run_cmd(tn, "cat /sys/class/net/br0/address", timeout=15)
                for ln in (out or "").splitlines():
                    ln = ln.strip()
                    if re.fullmatch(r"([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}", ln):
                        _put("MacAddress", ln.upper())
                        break
            except Exception:
                pass

        # 4) 内核版本（/proc/version 可读，和贝尔/烽火同一个文件名）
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
                getattr(self.f.PROFILE.model, "name", "") or self.f.PROFILE.model.key)

    def find_sg_file(self, filename):
        """定位 SG350H 刷机文件，返回绝对路径；找不到返回 None。

        查找顺序与 find_stock2ubi 一致（**工具目录优先**，方便用户自行替换）：
        exe 目录 → PyInstaller 解包目录 → 本模块目录 → 当前目录。

        从 config.ini 的 [sg] transition_file / mtd7_file 读进来的值允许是
        文件名，也允许是路径（用户把固件放在别的盘里）：
          · 纯文件名 → 按上面四个目录挨个找；
          · 带目录的路径 → **先按原样** stat（绝对路径直接用；相对路径相对
            当前工作目录），找不到再退化成用 basename 按四个目录找。
        退化这一步是有意的：写错一个目录名不该让「文件明明就在 exe 旁边」
        的场景失败，而多找一次几乎没有成本。
        """
        if not filename:
            return None
        filename = str(filename).strip()
        seps = [os.sep] + ([os.altsep] if os.altsep else [])
        if os.path.isabs(filename) or any(s and s in filename for s in seps):
            if os.path.isfile(filename):
                return os.path.abspath(filename)
            filename = os.path.basename(filename.replace("\\", "/"))
            if not filename:
                return None

        cands = []
        if getattr(sys, "frozen", False):
            cands.append(os.path.dirname(os.path.abspath(sys.executable)))
            if getattr(sys, "_MEIPASS", None):
                cands.append(sys._MEIPASS)
        cands.append(os.path.dirname(os.path.abspath(self.f.__file__)))
        cands.append(os.getcwd())
        for d in cands:
            p = os.path.join(d, filename)
            if os.path.isfile(p):
                return p
        return None

    def _sg_ascii_copy(self, src, ascii_name):
        """把文件复制到临时目录并用纯 ASCII 文件名，返回 (临时目录, 完整路径)。

        为什么不直接在原目录起 HTTP 服务：`sg350h过渡固件.itb.bin` 是中文名，
        设备侧 curl 要拼 URL，中文需要百分号编码，任何一环没编码对就是 404。
        复制一份叫 sg_initramfs.bin 省掉全部编码问题，代价只是多占一份磁盘。
        调用方负责 shutil.rmtree(临时目录)。
        """
        import shutil
        import tempfile
        d = tempfile.mkdtemp(prefix="sgflash_")
        dst = os.path.join(d, ascii_name)
        shutil.copyfile(src, dst)
        return d, dst

    def _sg_download_to_device(self, tn, local_ip, srv_port, url_name, remote_path,
                               expect_size, timeout=300):
        """让设备用 curl 把主机上的文件下到 remote_path，并核对字节数。"""
        print(f"[*] 上传到设备: {remote_path}（{expect_size} 字节）...")
        if not self.f.device_has_curl(tn):
            print("[!] 设备上没有 curl，无法用 HTTP 方式上传。")
            sys.exit(1)
        self.f.drain(tn)   # 先排空，否则残留的 '#' 会让 expect 立刻返回空输出
        tn.write(f"curl -s -o {remote_path} http://{local_ip}:{srv_port}/{url_name}\n".encode())
        if not self.f.wait_for(tn, "#", timeout=timeout):
            print("[!] 下载超时。")
            self.f.firewall_help(srv_port, local_ip, reason="下载刷机文件时设备没连上来。")
            sys.exit(1)
        got = self.f._sg_file_size(tn, remote_path)
        if got != expect_size:
            print(f"[!] 设备上的文件大小不符：收到 {got}，期望 {expect_size}。")
            print("[!] 未向任何分区写入数据，设备状态未改变。")
            sys.exit(1)
        print(f"[✓] 上传完成（{got} 字节）")
        return True

    def _sg_file_size(self, tn, remote_path):
        """返回设备上某文件的字节数；读不到返回 -1。"""
        out = self.f.run_cmd(tn, f"wc -c < {remote_path} 2>/dev/null", timeout=30)
        m = re.search(r"\b(\d{2,})\b", out)
        return int(m.group(1)) if m else -1

    def _sg_read_boot_slot(self, tn):
        """读 mtd7 头部，返回 (槽号, 原始头行, flag_type 文本)。

        槽号来自 BootImageNum：0 = 优先 A 槽 mtd3，1 = 优先 B 槽 mtd6。
        读不到返回 (None, "", "")。

        为什么不用 /proc/csp/versionstates 或 upgradetest：这版原厂固件里前者
        不存在、后者被裁掉了；/tagparam/flag_type 里的 current 是「状态计数」
        而不是槽号，拿它判断会得出错误结论（实测 current=317）。所以只认
        mtd7 头部那一行 ASCII。
        """
        head = ""
        # 优先用 strings（教程的写法）；万一这版 busybox 没编 strings，
        # 退回 tr 把不可打印字符换行，效果一样。
        for cmd in ("strings /dev/mtd7 2>/dev/null | head -3",
                    "dd if=/dev/mtd7 bs=512 count=1 2>/dev/null "
                    "| tr -c '[:print:]' '\\n' | head -3"):
            out = self.f.run_cmd(tn, cmd, timeout=30)
            m = re.search(r"BootImageNum=(0x[0-9a-fA-F]+|\d+)", out)
            if m:
                head = out.strip()
                slot = self.f._sg_parse_slot(m.group(1))
                flag = ""
                fout = self.f.run_cmd(tn, "cat /tagparam/flag_type 2>/dev/null", timeout=20)
                if fout.strip():
                    flag = fout.strip()
                return slot, head, flag
        return None, head, ""

    def _sg_parse_slot(self, raw):
        """把 BootImageNum 的字面量解析成整数，解析不了返回 None。

        不能直接用 int(raw, 0)：设备头部是 `0x00000001`，但某些固件版本会打成
        不带 0x 的 `00000001`，而 Python 3 里 `int("00000001", 0)` 会抛
        ValueError（前导零的十进制被当作非法八进制字面量）。宁可自己剥掉，
        也不要把「读得到但解析炸了」变成一次莫名其妙的失败。
        """
        s = raw.strip()
        if not s:
            return None
        try:
            if s.lower().startswith("0x"):
                return int(s, 16)
            return int(s.lstrip("0") or "0", 10)
        except ValueError:
            return None

    def sg_ensure_boot_slot(self, tn, local_ip):
        """第 4 步：确认启动槽标记；被置成 B 槽时写回归零版 mtd7.bin。

        返回 True 表示「可以往下刷 mtd3」，False 表示应当中止。
        """
        print("\n" + "-" * 56)
        print("[*] 第 4 步：确认启动槽标记（mtd7 头部的 BootImageNum）")
        print("-" * 56)
        slot, head, flag = self.f._sg_read_boot_slot(tn)
        if head:
            print(f"    {head}")
        if flag:
            print(f"    /tagparam/flag_type: {flag}"
                  f"（提醒：这里的 current 是状态计数，不是槽号，只作参考）")

        if slot is None:
            print("[!] 读不出 BootImageNum，为安全起见不继续。")
            print("[!] 请先在设备上手动确认：strings /dev/mtd7 | grep BootImageNum")
            return False

        if slot == 0:
            print("[✓] BootImageNum=0x00000000，没触发过自动切槽，直接往下走。")
            return True

        if slot != 1:
            print(f"[!] BootImageNum=0x{slot:x} 不是预期的 0 或 1，为安全起见不继续。")
            return False

        # === 槽号是 1：必须先重置，否则重启还是进 B 槽原厂系统 ===
        print("[!] BootImageNum=0x00000001：这台设备之前切过槽。")
        print("[!] 不重置的话重启会进 B 槽（mtd6）的原厂系统，进不了过渡系统。")
        print(f"[*] 用本工具自带的归零版 {self.f.SG_MTD7_FILE} 覆盖 mtd7 ...")
        print(f"    （注意：不能用备份里的那份 —— 那份的 BootImageNum 也是 1，"
              f"写回去等于没做）")

        path = self.f.find_sg_file(self.f.SG_MTD7_FILE)
        if not path:
            print(f"[!] 找不到 {self.f.SG_MTD7_FILE}（应与本工具放在同一目录）。")
            return False
        size = os.path.getsize(path)
        if size != self.f.SG_MTD7_SIZE:
            print(f"[!] {self.f.SG_MTD7_FILE} 大小 {size} 不对，应为 {self.f.SG_MTD7_SIZE}。")
            return False
        expected_sha = self.f._sha256sum(path)

        tmpdir, local_copy = self.f._sg_ascii_copy(path, "sg_mtd7.bin")
        try:
            with self.f.start_temp_server(serve_dir=tmpdir, recv_dir=tmpdir,
                                   local_ip=local_ip, allow_ip=self.f.NET.router_ip) as srv:
                print(f"[*] 主机临时 HTTP 服务器: http://{local_ip}:{srv.port}")
                ok, _ = self.f.probe_host_reachable(tn, local_ip, srv.port)
                if not ok:
                    print("[!] 设备连不上这个地址，先不写 mtd7。")
                    self.f.firewall_help(srv.port, local_ip)
                    return False
                self.f._sg_download_to_device(tn, local_ip, srv.port, "sg_mtd7.bin",
                                       self.f.SG_MTD7_REMOTE, size, timeout=180)
        finally:
            import shutil
            shutil.rmtree(tmpdir, ignore_errors=True)

        print("[*] 校验设备上的文件...")
        ret = self.f.run_cmd(tn, f"sha256sum {self.f.SG_MTD7_REMOTE}", timeout=60)
        m = re.search(r"\b([0-9a-f]{64})\b", ret)
        if not m or m.group(1) != expected_sha:
            print(f"[!] 设备上的文件校验失败（{m.group(1) if m else '无输出'}）")
            print("[!] 未擦除、未写入任何分区。")
            return False
        print("[✓] 校验通过")

        print(f"[*] flash_eraseall /dev/mtd{self.f.SG_MTD7_MTD} ...")
        out = self.f.run_cmd(tn, f"flash_eraseall /dev/mtd{self.f.SG_MTD7_MTD}; echo ERASE_RC=$?",
                      timeout=180)
        if "ERASE_RC=0" not in out:
            print(f"[!] 擦除失败：{out.strip()[-200:]}")
            return False
        print("[*] nandwrite 写入 ...")
        out = self.f.run_cmd(tn, f"nandwrite -p /dev/mtd{self.f.SG_MTD7_MTD} {self.f.SG_MTD7_REMOTE}; "
                          f"echo WRITE_RC=$?", timeout=300)
        if "WRITE_RC=0" not in out:
            print(f"[!] 写入失败：{out.strip()[-300:]}")
            return False

        # 回读整片 6 MiB 比对 SHA256：mtd7 只有前 120 字节是数据、其余全 0xFF，
        # 而自带的 mtd7.bin 也是同样布局，所以整片内容应当逐字节一致。
        print("[*] 回读 mtd7 校验（最多轮询 %d 秒）..." % self.f.FLASH_VERIFY_TIMEOUT)
        deadline = time.time() + self.f.FLASH_VERIFY_TIMEOUT
        attempt = 0
        while True:
            attempt += 1
            self.f.run_cmd(tn, "sync", timeout=60)
            out = self.f.run_cmd(tn, f"dd if=/dev/mtd{self.f.SG_MTD7_MTD} bs=4096 "
                              f"count={self.f.SG_MTD7_SIZE // 4096} 2>/dev/null "
                              f"| sha256sum", timeout=180)
            m = re.search(r"\b([0-9a-f]{64})\b", out)
            got = m.group(1) if m else None
            print(f"    第 {attempt} 次回读: {got or '(无输出)'}")
            if got == expected_sha:
                print("[✓] mtd7 校验通过，启动槽标记已重置为 A 槽。")
                break
            if time.time() >= deadline:
                print("[!] mtd7 回读与期望不符，已中止（未动 mtd3）。")
                print("[!] 设备应该仍能正常启动到原厂系统，请把上面的输出反馈给作者。")
                return False
            time.sleep(self.f.FLASH_VERIFY_INTERVAL)

        self.f.run_cmd(tn, f"rm -f {self.f.SG_MTD7_REMOTE}", timeout=30)
        return True

    def sg_flash_transition(self, tn, local_ip):
        """第 5 步：把过渡固件（initramfs）写进 A 槽 mtd3。

        这是**只写一个分区**的操作：mtd3 是 A 槽 kernel0，B 槽 mtd6 的原厂内核
        一个字节都不动。过渡系统跑在内存里，重启就没了，所以即使刷坏也能回原厂。
        """
        print("\n" + "-" * 56)
        print(f"[*] 第 5 步：刷过渡系统到 mtd{self.f.SG_TRANSITION_MTD}（A 槽）")
        print("-" * 56)

        path = self.f.find_sg_file(self.f.SG_TRANSITION_FILE)
        if not path:
            print(f"[!] 找不到过渡固件 {self.f.SG_TRANSITION_FILE}")
            print("[!] 请把它放到本工具同目录（教程里叫 sg350h_initramfs_ok.bin）。")
            return False

        size = os.path.getsize(path)
        # 头 16 字节魔数：99 99 99 99 44 44 44 44 55 55 55 55 aa aa aa aa
        with open(path, "rb") as fp:
            magic = fp.read(16)
        if magic != self.f.SG_TRANSITION_MAGIC:
            print(f"[!] 文件头不是预期的过渡固件魔数（读到 {magic.hex(' ')}），"
                  f"拒绝写入。")
            print("[!] 请确认放的是 sg350h_initramfs_ok.bin 那个文件。")
            return False

        part_size = self.f.MTD_SIZES.get(self.f.SG_TRANSITION_MTD)
        if part_size and size > part_size:
            print(f"[!] 过渡固件 {size} 字节 > mtd{self.f.SG_TRANSITION_MTD} 容量 {part_size}。")
            return False

        print(f"    文件: {os.path.basename(path)}（{size} 字节 / {size / 1048576:.2f} MiB）")
        print(f"    目标: /dev/mtd{self.f.SG_TRANSITION_MTD}（A 槽 kernel0，"
              f"{part_size} 字节）")
        print(f"    B 槽 /dev/mtd{self.f.SG_TRANSITION_MTD + 3}（原厂内核）不会被改动。")

        expected_sha = self.f._sha256sum(path)
        tmpdir, local_copy = self.f._sg_ascii_copy(path, "sg_initramfs.bin")
        try:
            with self.f.start_temp_server(serve_dir=tmpdir, recv_dir=tmpdir,
                                   local_ip=local_ip, allow_ip=self.f.NET.router_ip) as srv:
                print(f"[*] 主机临时 HTTP 服务器: http://{local_ip}:{srv.port}")
                ok, _ = self.f.probe_host_reachable(tn, local_ip, srv.port)
                if not ok:
                    print("[!] 设备连不上这个地址，先不写入。")
                    self.f.firewall_help(srv.port, local_ip)
                    return False
                # /tmp 是 160 MiB 的 tmpfs，26 MiB 放得下；顺手报一下剩余空间
                free = self.f.run_cmd(tn, "df -k /tmp | tail -n 1", timeout=30)
                if free.strip():
                    print(f"    设备 /tmp: {free.strip()}")
                self.f._sg_download_to_device(tn, local_ip, srv.port, "sg_initramfs.bin",
                                       self.f.SG_TRANSITION_REMOTE, size, timeout=600)
        finally:
            import shutil
            shutil.rmtree(tmpdir, ignore_errors=True)

        print("[*] 校验设备上的文件...")
        ret = self.f.run_cmd(tn, f"sha256sum {self.f.SG_TRANSITION_REMOTE}", timeout=180)
        m = re.search(r"\b([0-9a-f]{64})\b", ret)
        if not m or m.group(1) != expected_sha:
            print(f"[!] 设备上的文件校验失败（{m.group(1) if m else '无输出'}）")
            print("[!] 未擦除、未写入任何分区。")
            return False
        print("[✓] 校验通过（传输过程没有损坏）")

        print(f"[*] flash_eraseall /dev/mtd{self.f.SG_TRANSITION_MTD} ...（32 MiB，慢一点）")
        out = self.f.run_cmd(tn, f"flash_eraseall /dev/mtd{self.f.SG_TRANSITION_MTD}; "
                          f"echo ERASE_RC=$?", timeout=300)
        if "ERASE_RC=0" not in out:
            print(f"[!] 擦除失败：{out.strip()[-300:]}")
            print("[!] mtd3 现在可能是空的：接 TTL 或重跑本工具即可，B 槽原厂还在。")
            return False

        print(f"[*] nandwrite -p /dev/mtd{self.f.SG_TRANSITION_MTD} ...（26 MiB，请勿断电）")
        out = self.f.run_cmd(tn, f"nandwrite -p /dev/mtd{self.f.SG_TRANSITION_MTD} "
                          f"{self.f.SG_TRANSITION_REMOTE}; echo WRITE_RC=$?", timeout=900)
        if "WRITE_RC=0" not in out:
            print(f"[!] 写入失败：{out.strip()[-300:]}")
            print("[!] 接 TTL 或用 --mode flash 重跑；B 槽原厂内核仍在。")
            return False
        print("[✓] 写入完成")

        # 回读校验：头 16 字节魔数 + 整段 SHA256（按整 4096 块读，再 head 截断）
        print("[*] 回读 /dev/mtd%d 校验..." % self.f.SG_TRANSITION_MTD)
        blocks = (size + 4095) // 4096
        out = self.f.run_cmd(tn, f"dd if=/dev/mtd{self.f.SG_TRANSITION_MTD} bs=4096 "
                          f"count={blocks} 2>/dev/null | head -c {size} | sha256sum",
                      timeout=600)
        m = re.search(r"\b([0-9a-f]{64})\b", out)
        got = m.group(1) if m else None
        if got != expected_sha:
            print(f"[!] 回读校验失败：{got or '(无输出)'}")
            print(f"[!] 期望: {expected_sha}")
            print("[!] 请重跑本工具；仍然不行就接 TTL 恢复。B 槽原厂内核未被改动。")
            return False
        print("[✓] mtd3 回读校验通过")

        # 教程里的最后一步：hexdump 看一眼开头，确认不是空分区
        out = self.f.run_cmd(tn, f"hexdump -C -n 16 /dev/mtd{self.f.SG_TRANSITION_MTD}", timeout=60)
        for line in out.strip().splitlines():
            if re.search(r"[0-9a-f]{2}\s", line):
                print(f"    {line.strip()}")

        self.f.run_cmd(tn, f"rm -f {self.f.SG_TRANSITION_REMOTE}", timeout=30)
        return True

    def sg_flash_flow(self, tn, local_ip):
        """SG350H 刷机总流程：确认启动槽 → 刷过渡系统。

        只碰 mtd7（必要时）和 mtd3；mtd1（boot/U-Boot）绝不触碰。

        这里比教程多了一道**回滚保险**：教程的顺序是先重置 mtd7 再写 mtd3，
        但那样一来「mtd7 已归零 A 槽、mtd3 却写坏」这个中间状态会让设备下次
        优先从坏掉的 A 槽启动。所以做三件事：
          1. 重置 mtd7 之前，先把原来的整片 mtd7 存到设备 /tmp；
          2. 之后 mtd3 只要没写成功，就把原片 mtd7 写回去（启动槽标记回到
             B 槽），设备立刻恢复成「还能进原厂系统」；
          3. 全部成功后清掉临时文件。
        """
        # ---- 保护：先留一份原厂 mtd7，出问题好回滚 ----
        orig_mtd7 = "/tmp/sg_mtd7_orig.bin"
        orig_sha = None
        slot, _head, _flag = self.f._sg_read_boot_slot(tn)
        if slot == 1:
            print("\n[*] 先把原厂 mtd7 存到设备 /tmp（出问题用它回滚）...")
            self.f.run_cmd(tn, f"rm -f {orig_mtd7}", timeout=30)
            self.f.run_cmd(tn, f"dd if=/dev/mtd{self.f.SG_MTD7_MTD} of={orig_mtd7} "
                        f"bs=4096 count={self.f.SG_MTD7_SIZE // 4096} 2>/dev/null",
                    timeout=180)
            cnt = self.f._sg_file_size(tn, orig_mtd7)
            if cnt != self.f.SG_MTD7_SIZE:
                print(f"[!] 原厂 mtd7 备份失败（{cnt} 字节，应为 {self.f.SG_MTD7_SIZE}），"
                      f"为安全起见不继续。")
                print("[!] 未写入任何分区。")
                return False
            out = self.f.run_cmd(tn, f"sha256sum {orig_mtd7}", timeout=120)
            m = re.search(r"\b([0-9a-f]{64})\b", out)
            orig_sha = m.group(1) if m else None
            print(f"[✓] 已留存原厂 mtd7（{cnt} 字节"
                  f"{'，sha256 ' + orig_sha if orig_sha else ''}）")

        def _rollback_mtd7(why):
            """把原厂 mtd7 写回去，让启动槽标记回到 B 槽。"""
            if not orig_sha:
                print("[!] 没有留存的原厂 mtd7，无法自动回滚启动槽标记。")
                print(f"[!] 手动恢复：接 TTL，或用备份里的 mtd7_others.bin 写回 "
                      f"/dev/mtd{self.f.SG_MTD7_MTD}。")
                return False
            print(f"\n[*] 回滚启动槽标记（原因：{why}）...")
            out = self.f.run_cmd(tn, f"flash_eraseall /dev/mtd{self.f.SG_MTD7_MTD}; "
                              f"echo ERASE_RC=$?", timeout=180)
            if "ERASE_RC=0" not in out:
                print(f"[!] 回滚擦除失败：{out.strip()[-200:]}")
                return False
            out = self.f.run_cmd(tn, f"nandwrite -p /dev/mtd{self.f.SG_MTD7_MTD} {orig_mtd7}; "
                              f"echo WRITE_RC=$?", timeout=300)
            if "WRITE_RC=0" not in out:
                print(f"[!] 回滚写入失败：{out.strip()[-200:]}")
                return False
            self.f.run_cmd(tn, "sync", timeout=60)
            out = self.f.run_cmd(tn, f"dd if=/dev/mtd{self.f.SG_MTD7_MTD} bs=4096 "
                              f"count={self.f.SG_MTD7_SIZE // 4096} 2>/dev/null | sha256sum",
                          timeout=180)
            m = re.search(r"\b([0-9a-f]{64})\b", out)
            if not m or m.group(1) != orig_sha:
                print(f"[!] 回滚后校验不符（{m.group(1) if m else '无输出'}），"
                      f"请接 TTL 处理。")
                return False
            print("[✓] 已回滚：启动槽标记恢复原状，设备应能进原厂系统。")
            return True

        if not self.f.sg_ensure_boot_slot(tn, local_ip):
            print("\n[✗] 启动槽标记没处理好，已中止，未刷写 mtd3。")
            self.f.run_cmd(tn, f"rm -f {orig_mtd7}", timeout=30)
            return False

        if not self.f.sg_flash_transition(tn, local_ip):
            print("\n[✗] 过渡系统刷写未完成。")
            # 关键：mtd7 可能已经被归零成 A 槽，而 A 槽现在没写好 —— 必须回滚，
            # 否则下次启动会优先从这张坏掉的 A 槽进，反而比不刷更糟。
            rolled = _rollback_mtd7("mtd3 没写成功，A 槽不可用")
            self.f.run_cmd(tn, f"rm -f {orig_mtd7}", timeout=30)
            if rolled:
                print("[*] 设备已恢复成原厂启动状态，可以重跑本工具再试一次。")
            return False

        self.f.run_cmd(tn, f"rm -f {orig_mtd7}", timeout=30)

        print("\n" + "=" * 56)
        print("[✓] 过渡系统已写入 A 槽（mtd3）。")
        print("=" * 56)

        # 直接 reboot 即可，不需要真断电。
        # 为什么安全：这台设备是 ZTE 双启动分区（A 槽 mtd3 / B 槽 mtd6），
        # 而且我们从头到尾没动过 U-Boot（mtd1）—— 出厂引导还在原处，
        # 启动槽标记也已经指向 A 槽。reboot 只是复位，不擦任何分区。
        print("\n[*] 重启设备进入过渡系统 ...")
        print("    （双启动分区 + 原装 U-Boot 未动，重启是安全的；不需要拔电）")
        try:
            # sync 之后再 reboot：确保 nandwrite 写下去的内容已经落到闪存
            self.f.run_cmd(tn, "sync", timeout=60)
            tn.write(b"reboot\n")
            time.sleep(1)
        except Exception as e:  # noqa: BLE001
            print(f"[!] 发送 reboot 失败（{e!r}），请手动重启设备。")

        print("\n下一步（本工具不代做）：")
        print("  1. 设备重启后过渡系统跑在内存里，等 1~2 分钟，")
        print("     浏览器打开 http://192.168.1.1/")
        print("  2. 在过渡系统里用 sysupgrade 刷正式固件：")
        print("       ZWRT-Beta-1.4.0-immortalwrt-...-star_sg350h-squashfs-sysupgrade.bin")
        print("     （这个文件刷到的是 B 槽区间，A 槽的过渡系统也会被正式系统取代）")
        print("  3. 过渡系统重启后清空，下次还想进去得重新刷 mtd3。")
        print("")
        print("⚠️ 想回原厂：把启动槽标记再置回 1（或用备份的 mtd6 原厂分区），")
        print("   本工具不代做；mtd1（U-Boot）从头到尾没被写过，别去动它。")
        return True
