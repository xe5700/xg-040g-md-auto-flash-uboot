# -*- coding: utf-8 -*-
"""机型动作的抽象基类。

只放「三个机型真的共用」的东西：等重启、重启分派、MAC 自动读回，以及几个
默认空实现。机型自己的逻辑一律放 machine_<机型>.py —— 不要往这里塞某个机型
的私有逻辑，否则改一个机型又要读一遍公共文件，白拆了。

调用约定（改任何 machine_*.py 前先看这三条）：
  1. **不要 import flash**。gui.py 用 spec_from_file_location 加载 flash.py，
     模块名没有注册进 sys.modules，所以 import flash 会拿到另一份实例，
     配置和打桩全部串掉。
  2. 所有外部名字一律写 self.f.XXX，而且必须**调用时**取。不要写
     "rc = self.f.run_cmd" 这种局部别名：门面每次访问都查 flash 模块的
     globals()，别名会把那一刻的值固化，自检脚本的 monkey-patch 就失效了。
  3. 兄弟函数也走 self.f.，不要写 self.other_method。机型内部的互相调用同样
     要经过门面，否则打桩打不中（这是踩过的坑，别改回去）。

正因如此，config.py 里 flash.AUTO_ENABLE_TELNET = True 这种外部直接赋值，
子类下一次访问 self.f.AUTO_ENABLE_TELNET 就能看到，不需要任何同步机制。
"""

import time


class Machine(object):
    """一个机型的刷机动作集合。子类至少要有 KEY / FAMILY / NAME 三个类属性。"""

    KEY = ""        # models.py 里的档案 key
    FAMILY = ""     # 家族名（bel / fh / sg350h），flash.get_machine() 按它查表
    NAME = ""       # 人看的机型名，打印用

    def __init__(self, flash_mod):
        self.f = flash_mod

    # ------------------------------------------------------------------
    # 重启
    # ------------------------------------------------------------------
    def reboot_router(self, op=None):
        """网页重启。默认实现：没有网页 CGI 的机型只能提示，不要去猜端口。"""
        print("[!] 这个机型没有网页重启接口，请手动重启设备。")
        return False

    def _wait_after_reboot(self):
        """等设备重启完成（先等端口断开，再等它回来）。返回是否成功恢复。

        为什么必须先等断开：有些机型收到重启请求后不会立刻断网（要过几秒才真正
        开始重启），如果直接等「端口可连」就会在设备还没重启时就立刻判定成功，
        后面的操作全部落空。先确认它掉线，才能证明重启真的执行了。
        """
        port = int(self.f.NET.web_port or 80)
        print("[*] 等待光猫重启（通常 1~3 分钟）...")
        time.sleep(5)
        gone = False
        for _ in range(30):
            if not self.f.is_port_open(self.f.NET.router_ip, port, timeout=2):
                gone = True
                break
            time.sleep(2)
        if gone:
            print("[*] 设备已断开，等待重新启动 ...")
        else:
            print("[!] 未观察到端口断开，重启可能未真正执行（请核对 uptime）。")

        for i in range(90):
            time.sleep(5)
            if self.f.is_port_open(self.f.NET.router_ip, port, timeout=2):
                time.sleep(8)  # 让 web 服务彻底就绪
                print(f"[✓] 光猫已恢复响应（约 {(i + 1) * 5 + 13} 秒）")
                return True
        print("[!] 等待超时，请确认光猫已上电联网。")
        return False

    def model_reboot(self):
        """重启设备。默认走网页 CGI，没有就返回 False（调用方会退化成提示）。"""
        return self.reboot_router()

    # ------------------------------------------------------------------
    # MAC
    # ------------------------------------------------------------------
    def ensure_model_mac(self, quiet=False):
        """确保 MAC 有值。默认：用户填了什么就是什么，不去碰设备。

        只有「加密密钥由 MAC 派生」的机型（烽火）才需要覆写这个方法去自动读回。
        """
        return self.f.MAC.value

    # ------------------------------------------------------------------
    # 可选动作的默认空实现（子类按需覆写）
    # ------------------------------------------------------------------
    def _maybe_build_factory_1m(self, backup_dir):
        """备份后生成 1 MiB factory 镜像。只有烽火需要，默认什么也不做。"""
        return None
