# -*- coding: utf-8 -*-
"""烽火（HG5585F）的机型动作。

烽火没有网页 CGI：开 Telnet 走 8080 上免认证的 fh_tool 加密 RPC（密钥由 MAC
派生），备份后还要额外生成 OpenWrt 用的 1 MiB factory 镜像。就这两件事。
"""

import os
import sys
import time
from machine_base import Machine


class FhMachine(Machine):
    """烽火 HG5585F 的机型动作。

    硬规矩（与 machine_sg350h.py 相同，改之前先读一遍）：
      1. 不要 import flash —— gui.py 用 spec_from_file_location 加载 flash，
         模块名不注册进 sys.modules，import flash 会拿到另一份实例，配置全串。
      2. 所有外部名字一律写 self.f.XXX，而且必须调用时取；不要写
         "rc = self.f.run_cmd" 这种局部别名，否则自检脚本的 monkey-patch 打不中。
      3. 兄弟函数也一样走 self.f.，不要写 self.other_method（会绕开门面）。
    """

    KEY = "hg5585f"
    FAMILY = "fh"
    NAME = "烽火 HG5585F"


    def enable_telnet_via_fhtool(self, mac, retry_seconds=None):
        """烽火机型：用 8080 上的 fh_tool 加密 RPC 直接开启 Telnet。

        为什么走这条路：烽火的网页里没有「一键开 telnet」的按钮，但设备在
        8080 上开了一个**无需登录**的 fh_tool RPC，请求体用 MAC 派生的 AES
        加密 —— 知道 MAC 就等于有权限。发一个 TelnetEnable{"telnet":"1"} 即可。

        这条路径不碰网页会话，所以不受「单会话限制」影响，也不需要超级密码。
        """
        if self.f.is_port_open(self.f.NET.router_ip, self.f.NET.telnet_port):
            print(f"[✓] 检测到 Telnet 已开启（{self.f.NET.router_ip}:{self.f.NET.telnet_port}），跳过开启步骤。")
            return
        try:
            import fhtool
        except Exception as e:  # noqa: BLE001
            print(f"[!] 无法加载 fhtool 后端（{e!r}），请手动开启 Telnet。")
            sys.exit(1)
        mac = self.f.ensure_model_mac()
        if not fhtool.normalize_mac(mac):
            print("[!] 烽火机型需要「光猫 MAC」才能开启 Telnet（请在界面填写或配置 [device] mac）。")
            print("    提示：把电脑接在光猫上时，程序会自动从设备读回 MAC，无需手抄。")
            sys.exit(1)

        print(f"[*] 通过 fh_tool RPC 开启 Telnet（MAC {fhtool.normalize_mac(mac)}）...")
        client = fhtool.FhClient(self.f.NET.router_ip, mac, port=self.f.NET.web_port, timeout=8.0)
        try:
            client.telnet_enabled(True)
        except Exception as e:  # noqa: BLE001
            print(f"[!] fh_tool 开启 Telnet 失败：{type(e).__name__}: {e}")
            print("    请确认设备 8080 端口可访问、MAC 填的是光猫背面的那个。")
            sys.exit(1)
        # 等 telnetd 起来
        for _ in range(15):
            if self.f.is_port_open(self.f.NET.router_ip, self.f.NET.telnet_port, timeout=2):
                print(f"[✓] Telnet 已开启（{self.f.NET.router_ip}:{self.f.NET.telnet_port}）")
                return
            time.sleep(1)
        print("[!] fh_tool 返回成功，但 telnet 端口仍未监听。请稍等再试，或重启光猫。")
        sys.exit(1)


    def _find_factory_partition(self, backup_dir):
        """在备份目录里找 factory 分区文件，返回路径或 None。

        不同机型的分区名不一样（烽火叫 factory，某些 AN7581 叫 fhdata 或
        factory_data），所以按「文件名里带 factory」优先，其次按 mtd 号找
        名字含 factory 的分区。
        """
        try:
            names = sorted(os.listdir(backup_dir))
        except OSError:
            return None
        for fn in names:
            if fn.endswith(".bin") and "factory" in fn.lower() and "1m" not in fn.lower():
                return os.path.join(backup_dir, fn)
        return None


    def _maybe_build_factory_1m(self, backup_dir):
        """烽火机型备份后自动生成 OpenWrt 用的 1 MiB factory 镜像。

        生成失败不影响备份本身（备份已经落盘），只打印警告 —— 用户可以
        之后用 fiberhome-factory 图形工具手工生成。
        """
        if self.f.PROFILE.family != "fh":
            return
        src = self.f._find_factory_partition(backup_dir)
        if not src:
            print("[!] 备份里没找到 factory 分区，跳过 1 MiB factory 镜像生成。")
            print("    刷 OpenWrt 前需要手工生成，否则无线和光模块会不工作。")
            return
        out = os.path.join(backup_dir, self.f.FACTORY_1M_NAME)
        if os.path.isfile(out) and os.path.getsize(out) == 0x100000:
            print(f"[✓] {self.f.FACTORY_1M_NAME} 已存在，跳过生成。")
            return
        print(f"[*] 正在从 {os.path.basename(src)} 生成 {self.f.FACTORY_1M_NAME} ...")
        try:
            import fhfactory
            data = open(src, "rb").read()
            files, warning = fhfactory.extract_files(data)
            if warning:
                print(f"[!] {warning}")
            image = fhfactory.build_factory_image(files)
            info = fhfactory.describe(image)
            with open(out, "wb") as f:
                f.write(image)
        except Exception as e:
            print(f"[!] 生成 {self.f.FACTORY_1M_NAME} 失败：{e}")
            print("    不影响备份本身。可以稍后用 fiberhome-factory 图形工具手工生成：")
            print("    https://github.com/22p/fiberhome-factory")
            return
        print(f"[✓] 已生成 {self.f.FACTORY_1M_NAME}（{len(image)} 字节）")
        print(f"    基础 MAC: {info['mac']}")
        print(f"    PON SN  : {info['pon_sn']}")
        print(f"    整机 SN : {info['device_sn']}")
        print(f"    PON 校准: {'有' if info['pon_present'] else '无'}"
              f"    Wi-Fi EEPROM: {'有' if info['wifi_present'] else '无'}")
        if not info["pon_present"] or not info["wifi_present"]:
            print("[!] 注意：缺 PON 校准或 Wi-Fi EEPROM，刷完 OpenWrt 后")
            print("    光模块或无线可能不工作。请确认 factory 分区备份完整。")

    def model_reboot(self):
        """按机型重启光猫（用于清掉 telnet 认证锁定）。

        两条路径：
          - 烽火（PROFILE.telnet_enable == "fhtool"）：走 8080 上的 fh_tool 加密 RPC
            DeviceReboot。**不需要登录、不需要超级密码**，所以即使 telnet 被锁、
            网页会话被占，这条路依然可用 —— 这正是它作为解锁手段的价值。
          - 贝尔：走管理页 POST /system.cgi?reboot（要先登录超级账号）。
        返回是否成功恢复。
        """
        if self.f.PROFILE.telnet_enable == "fhtool":
            mac = (self.f.MAC.value or "").strip()
            try:
                import fhtool
            except Exception as e:  # noqa: BLE001
                print(f"[!] 无法加载 fhtool 后端（{e!r}），改走网页接口重启。")
                return self.f.reboot_router()
            if not fhtool.normalize_mac(mac):
                print("[!] 未填写光猫 MAC，无法用 fh_tool 重启，改走网页接口。")
                return self.f.reboot_router()
            print(f"[*] 通过 fh_tool RPC 重启光猫（MAC {fhtool.normalize_mac(mac)}）...")
            try:
                client = fhtool.FhClient(self.f.NET.router_ip, mac, port=self.f.NET.web_port, timeout=8.0)
                client.reboot()
            except Exception as e:  # noqa: BLE001
                print(f"[!] fh_tool 重启失败：{type(e).__name__}: {e}")
                print("    改走网页接口重启 ...")
                return self.f.reboot_router()
            print("[✓] 设备已接受重启指令")
            return self.f._wait_after_reboot()
        return self.f.reboot_router()


    def ensure_model_mac(self, quiet=False):
        """确保 MAC.value 有值；烽火机型可直接从设备读回，不用用户手抄。

        为什么值得单独做：烽火的 fh_tool 加密密钥 = SHA256(MAC)，
        MAC 抄错一位算出来的密钥就全错，设备只会回一个 403 —— 从错误信息
        完全看不出是「抄错」还是「协议不对」，排查成本极高。
        而设备在 8080 上有个**无需认证**的接口就能把 MAC 读回来：
          GET /cgi-bin/ajax?ajaxmethod=web_get_brmad → {"brmad": "70D51E046CEC"}
        所以能自动读就自动读，读不到再退回用户手填的值。

        返回最终生效的 MAC（可能为空串）。
        """
        if self.f.MAC.value:
            return self.f.MAC.value
        if self.f.PROFILE.telnet_enable != "fhtool":
            return self.f.MAC.value
        try:
            import fhtool
        except Exception:  # noqa: BLE001
            return self.f.MAC.value
        mac = fhtool.probe_mac(self.f.NET.router_ip, port=self.f.NET.web_port, timeout=6.0)
        if mac:
            self.f.MAC.set(mac)
            if not quiet:
                print(f"[*] 已从设备读回 MAC: {mac}（无需手填）")
        return self.f.MAC.value

