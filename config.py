#!/usr/bin/env python3
"""配置文件读写（INI 格式，仅用 Python 标准库 configparser）。

为什么单独一个模块：GUI 和命令行都从这里取账号密码，避免两处各写一份默认值。
用户可以在 GUI 里改账号密码，改动即时落到 config.ini。
"""
import configparser
import os
import sys

CONFIG_FILE = "config.ini"


def resource_dir():
    """可写的工作目录：exe 所在目录（或源码目录）。

    为什么 config.py 也要有一份：GUI、命令行、打包 exe 三种跑法必须读写
    **同一个** config.ini。程序会在运行时改这个文件（例如把顺延后的 HTTP
    端口写回去），如果有一边用了 CWD 相对路径，就会出现「GUI 里存的端口，
    命令行读不到」这种查不出来的怪事。所以统一走这里，别自己拼路径。
    """
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def config_path():
    """config.ini 的完整路径。"""
    return os.path.join(resource_dir(), CONFIG_FILE)


def ensure_import_path():
    """把「程序目录」放进 sys.path，让本项目的模块能用普通 import 找到。

    为什么需要它 —— 打包成 onefile exe 之后，Python 的 sys.path[0] 指向
    PyInstaller 的引导目录（bootloader 相关），既不是 exe 所在目录，也不是
    datas 解包出来的 sys._MEIPASS。结果就是 `import flash` 直接 ModuleNotFoundError。
    源码运行时 sys.path[0] 是 gui.py 所在目录，本来就能用，但也有例外
    （从别的目录 `python /path/to/gui.py`、被当包导入、某些 IDE/调试器）。
    所以统一在这里插一次，两种跑法都覆盖。

    顺序 —— **工具目录优先**：
      1. resource_dir()：exe 所在目录（frozen）或源码目录（非 frozen）。
      2. sys._MEIPASS：PyInstaller 的解包目录（只在 frozen 时存在）。
    先 1 后 2 是故意的：用户把新版 flash.py 丢在 exe 同目录就能生效，不用重打包。
    这正是以前用 spec_from_file_location 逐文件加载想达到的效果，现在用标准
    import 达到了，还省掉了几十行样板。

    幂等：重复调用不会把同一路径插很多遍（sys.path 里出现大量重复项会拖慢
    每次 import 的查找）。返回插进去的路径列表，方便自检脚本与排障。
    """
    cands = [resource_dir()]
    _meipass = getattr(sys, "_MEIPASS", None)
    if _meipass:
        cands.append(_meipass)
    added = []
    # 倒着插：insert(0, ...) 会让后插的排在前面，而我们要求 cands[0]（工具目录）
    # 最终排在 sys.path 最前。顺序反了的话，用户放在 exe 同目录的 flash.py 会被
    # 打包内置的那份盖掉 —— 恰好把「可直接替换」这个设计弄失效。
    for d in reversed(cands):
        if not d:
            continue
        try:
            d = os.path.abspath(d)
        except Exception:  # noqa: BLE001
            continue
        if d not in sys.path:
            sys.path.insert(0, d)
            added.append(d)
    return added


# 模块一被 import 就生效。放在这里而不是各入口各调一次，是因为调用方可能
# 是 GUI、命令行、自检脚本、别的模块（比如 device.py 里 import models）。
# 只要有人 import 了 config，后续的 import 就都能找到程序目录。
# config.py 本身只依赖 stdlib，不会造成循环 import。
ensure_import_path()

# 默认值（与 flash.py 配置区保持一致，XG-040G-MD 移动版实测值）
DEFAULTS = {
    "device": {
        # 机型 id（见 models.py）：bel = 贝尔移动版，hg5585f = 烽火电信版，
        # sg350h = 星网锐捷 SG350H 移动智能网关
        "model": "bel",
        "router_ip": "192.168.1.1",
        "auto_enable_telnet": "true",
        "auto_enable_ftp": "true",
        "skip_backup_if_complete": "true",
        # 光猫 MAC（烽火机型靠它推导 telnet / su 密码）
        "mac": "",
    },
    "telnet": {
        # telnet 登录账号（本机型实测为 user，密码在光猫底部铭牌上）
        "username": "user",
        "password": "j3ba73@8",
        # su 提权账号；user_ftp 只在 FTP 服务启用后才存在
        "su_user": "user_ftp",
        # 留空表示与 telnet 密码相同
        "root_password": "",
    },
    "super": {
        # 网页超级管理员（移动版恢复出厂默认）
        "username": "CMCCAdmin",
        "password": "aDm8H%MdA",
    },
    # 烽火 / AN7581 家族（界面上的第二个 tab）。
    # 为什么单独一段而不是复用 [device]/[telnet]/[super]：两个 tab 的账号密码
    # 完全不同（贝尔 CMCCAdmin/user_ftp，烽火 telecomadmin/root），放在同一组
    # 键里就会互相覆盖 —— 在烽火 tab 保存一次，贝尔 tab 的密码就没了。
    # 贝尔那套保持原键名不动，所以老 config.ini 不用迁移。
    "fh": {
        "router_ip": "192.168.1.1",
        # 光猫 MAC：烽火的 su 密码 = Fh@ + MAC 后 6 位，所以必须要
        "mac": "",
        "super_username": "telecomadmin",
        "super_password": "nE7jA%5m",
        # 手动指定的 telnet / su 密码。留空 = 用程序推导的默认值。
        #
        # 什么时候需要填：本工具内置的 AES 密钥只覆盖已知固件版本。如果某台
        # 光猫换了密钥表，本地解密就会失败 —— 但用户可能用别的工具（论坛脚本、
        # 厂商工具、自己逆向）解出了真实密码，那就填在这里，程序会**优先**用它。
        # 这两项永远不会被机型档案覆盖，填了就是最高优先级。
        "telnet_password": "",
        "su_password": "",
    },
    # 星网锐捷 SG350H（第三个标签页）。
    # 和 [fh] 同一个理由：账号体系完全不同（网页 CMCCAdmin、telnet 固定 admin），
    # 塞进 [device]/[telnet]/[super] 会和贝尔 tab 互相覆盖。
    "sg": {
        "router_ip": "192.168.1.1",
        "super_username": "CMCCAdmin",
        "super_password": "aDm8H%MdA",
        # telnet 账号固定 admin（设备端不接受别的账号），这里只让用户改密码
        "telnet_password": "admin!@#123",
        # 是否同时允许从 WAN 侧 telnet。默认否 —— 别在公网上开 23 端口。
        "wan": "false",
        # 刷过渡系统用的两个本地文件。允许用户改名/换路径：
        #   · 过渡固件是上游 ImmortalWrt 编出来的 initramfs（教程里叫
        #     sg350h_initramfs_ok.bin），文件名因人而异；
        #   · mtd7 归零片改叫 sg350h-mtd7.bin，和别的机型的 mtd7 区分开。
        # 只写文件名 = 按「exe 目录 → 解包目录 → 本模块目录 → 当前目录」
        # 的顺序找；写相对路径或绝对路径 = 只按那个路径找（见 find_sg_file）。
        "transition_file": "sg350h过渡固件.itb.bin",
        "mtd7_file": "sg350h-mtd7.bin",
    },
    # CMDC HX5-9saLite（第四个机型标签页）。
    # 和 SG350H 一样是中兴系设备，但固件不通用、账号体系独立，所以单独一段。
    "hx5": {
        "router_ip": "192.168.1.1",
        # 网页超级账号：后门 URL 的 usr/psw 就是它
        "super_username": "CMCCAdmin",
        "super_password": "aDm8H%MdA",
        # 过渡系统固件（ZWRT 的 initramfs.itb，本工具靠它把设备带进内存系统）。
        # 原文件名 immortalwrt-zte-zx279133-cmdc_hx5-9salite-initramfs.itb
        # 太长，让用户复制过来改个短名；只写文件名时按
        # 「exe 目录 → 解包目录 → 本模块目录 → 当前目录」找，
        # 写相对/绝对路径就只按那个路径找（见 find_hx5_file）。
        "transition_file": "hx5过渡固件.itb.bin",
    },
    "serial": {
        # TTL 串口（拆机接线）：走这条路时不需要 Telnet / FTP / 超级密码，
        # 串口本身就是 root shell。端口一律由用户从列表里自己选，不自动探测。
        "enabled": "false",
        "port": "",            # 例如 /dev/ttyUSB0（Linux）或 COM3（Windows）
        "baudrate": "115200",
    },
    # TTL + XMODEM 救砖（第四个标签页）。
    # 为什么单独一段而不是复用 [serial]：这里解决的不是「登进去执行命令」，
    # 而是设备根本起不来、只能守在串口上的场景 —— 刷完 U-Boot 后 Winbond
    # 颗粒的机型 BL2 读不出 fip 卷，会一直循环打印
    #   Press x to load BL31 + U-Boot FIP via XMODEM
    # 这一页就是把 FIP 通过 XMODEM 送进内存，让 U-Boot 先起来去重建 UBI。
    "rescue": {
        # 要送进设备的 FIP（bl31 + u-boot）。留空 = 运行时自动找。
        "fip": "",
        # 等设备打印 "Press x" 的秒数。到点还没等到也照样发 x：设备可能早就
        # 停在提示符上了，只是不再重复打印（BL2 只打一次就等）。
        "wait": "30",
        # 传完后继续监听多少秒，用来判断 U-Boot 是否真的起来了。
        "after": "20",
        # 「只看日志」按钮听多少秒后自动停（GUI 里没法给后台线程发 Ctrl+C）。
        "monitor_seconds": "15",
    },
    "safety": {
        # 刷机开关：默认关闭，必须在 GUI 里显式勾选才能解锁刷机按钮
        "allow_flash": "false",
        # telnet 登录失败后自动重启光猫解除锁定（认证失败有阈值，触发后只能
        # 等或重启；重启 1~3 分钟比干等更可控）
        "auto_reboot_on_login_fail": "true",
        # 整个登录过程最多自动重启几次（防止死循环）
        "auto_reboot_max": "1",
        # 刷写后回读校验：写 mtdblock 后数据要过一会儿才真正进 flash，
        # 所以校验是「轮询等待」而不是读一次。这两个值可按需调大/调小。
        # 实测 512KB 的 U-Boot 几秒到几十秒内生效，120 秒余量充足。
        "flash_verify_timeout": "120",     # 最长轮询秒数
        "flash_verify_interval": "5",      # 每次回读间隔秒数
    },
    # 主机侧的临时服务。这些是「程序在自己机器上开的服务」，不是光猫的设置，
    # 单独一段以免和 [device]（光猫地址）混淆。
    "net": {
        # 临时 HTTP 服务器端口：程序把固件 / stock2ubi 送到光猫、或者接光猫
        # 推回来的分区备份，都靠这个服务器。
        #
        # 这一项会被程序自己改：默认 8080，若被别的软件占用（实测有人的 8080
        # 被中国电信「星辰智能体」常驻），程序会往后顺延到第一个空闲端口
        # （8081、8082…）并把结果写回这里，下次启动直接复用。
        # 所以用户只需要照提示去防火墙放行**一次**，之后一直有效。
        # 手动填一个固定端口也可以，填了就以它为首选。
        "http_port": "8080",
    },
}

_SECTION_COMMENTS = {
    "device": "设备与网络",
    "telnet": "telnet 登录与提权账号",
    "super": "网页超级管理员账号（用于自动开启 Telnet / FTP）",
    "fh": "烽火 / AN7581 家族（第二个标签页）",
    "sg": "星网锐捷 SG350H（第三个标签页）",
    "hx5": "CMDC HX5-9saLite（第四个标签页）",
    "serial": "TTL 串口（拆机接线）",
    "rescue": "TTL / XMODEM 救砖（第四个标签页）",
    "safety": "安全开关",
    "net": "主机侧临时服务（端口被占用时程序会自动顺延并改写这里）",
}

def _new_config():
    # interpolation=None 是必须的：超级密码 aDm8H%MdA 里的 %M 会被默认的
    # BasicInterpolation 当成占位符，直接抛
    #   ValueError: invalid interpolation syntax in 'aDm8H%MdA'
    # 我们的值全是字面量，不做任何插值。
    cfg = configparser.ConfigParser(interpolation=None)
    for section, values in DEFAULTS.items():
        cfg[section] = dict(values)
    return cfg


def load(path=CONFIG_FILE):
    """读取配置；文件不存在或缺项时用默认值补齐（不落盘，保存时才写）。"""
    cfg = _new_config()
    if os.path.isfile(path):
        try:
            cfg.read(path, encoding="utf-8")
        except Exception:
            # 文件损坏就退回默认值，不让 GUI 起不来
            cfg = _new_config()
    # 补齐缺失的项（老配置文件里没有新键时）
    for section, values in DEFAULTS.items():
        if not cfg.has_section(section):
            cfg.add_section(section)
        for key, val in values.items():
            if not cfg.has_option(section, key):
                cfg.set(section, key, val)
    return cfg


def save(cfg, path=CONFIG_FILE):
    """写回配置文件，带中文注释（configparser 原生不支持注释，这里手工补）。"""
    lines = []
    for section in cfg.sections():
        comment = _SECTION_COMMENTS.get(section)
        if comment:
            lines.append(f"# {comment}")
        lines.append(f"[{section}]")
        for key, val in cfg.items(section):
            lines.append(f"{key} = {val}")
        lines.append("")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


def get_bool(cfg, section, key, fallback=False):
    try:
        return cfg.getboolean(section, key, fallback=fallback)
    except Exception:
        return fallback


def apply_to_flash(cfg, flash):
    """把 config.ini 里的 [device] / [telnet] / [super] 写进运行时状态。

    2026-10 重构后分两处写：
      - 光猫地址、telnet / 网页凭据 → `device.py` 的对象（`NET`/`TELNET`/`WEB`）；
      - 自动开关、回读校验、串口、自动重启、临时 HTTP 端口等**程序行为参数**
        → 仍然覆盖 flash 模块的常量（命令行以这些常量为准）。

    flash.py 的配置区是模块级常量，GUI 不复制它的逻辑，只覆盖这些变量，
    这样命令行和 GUI 走的是同一份实现。
    """
    import device as device_mod
    # ---- 程序行为参数（仍是 flash 模块常量）----
    flash.AUTO_ENABLE_TELNET = get_bool(cfg, "device", "auto_enable_telnet", True)
    flash.AUTO_ENABLE_FTP = get_bool(cfg, "device", "auto_enable_ftp", True)
    flash.SKIP_BACKUP_IF_COMPLETE = get_bool(
        cfg, "device", "skip_backup_if_complete", True)

    # ---- 机型 / 凭据（device.py）----
    # 只传非空的：configure_device 里空值一律忽略，落到机型档案的默认值。
    root_pwd = cfg.get("telnet", "root_password").strip()
    device_mod.configure_device(None, overrides={
        "router_ip": cfg.get("device", "router_ip", fallback="").strip(),
        "telnet_username": cfg.get("telnet", "username", fallback="").strip(),
        "telnet_password": cfg.get("telnet", "password", fallback="").strip(),
        "su_user": cfg.get("telnet", "su_user", fallback="").strip(),
        # 留空即沿用 telnet 密码（本机型实测 su user_ftp 的密码就是 telnet 密码）
        "su_password": root_pwd,
        "super_username": cfg.get("super", "username", fallback="").strip(),
        "super_password": cfg.get("super", "password", fallback="").strip(),
        "mac": cfg.get("device", "mac", fallback="").strip(),
    })
    # 贝尔 tab 没有「手动指定密码」框，这里清空，避免烽火 tab 填的值串过来
    # （两个 tab 共用同一份 device 状态，切 tab 后 _load_flash 会重新走这里）
    device_mod.TELNET.manual_password = ""
    device_mod.TELNET.manual_su_password = ""

    # 回读校验的轮询参数（写 mtdblock 后数据生效有延迟，见 flash.verify_mtd_hash）
    try:
        flash.FLASH_VERIFY_TIMEOUT = int(cfg.get("safety", "flash_verify_timeout"))
        flash.FLASH_VERIFY_INTERVAL = int(cfg.get("safety", "flash_verify_interval"))
    except Exception:
        pass  # 配置里写了非数字就沿用 flash.py 的默认值

    # TTL 串口：enabled 只影响 GUI 的默认勾选；命令行以 --serial-port 为准
    flash.SERIAL_PORT = cfg.get("serial", "port").strip()
    try:
        flash.SERIAL_BAUD = int(cfg.get("serial", "baudrate") or 115200)
    except Exception:
        pass  # 非数字就沿用 flash.py 的默认值

    # telnet 登录失败后自动重启（认证失败有阈值，触发后只能等或重启）
    flash.AUTO_REBOOT_ON_LOGIN_FAIL = get_bool(
        cfg, "safety", "auto_reboot_on_login_fail", True)
    try:
        flash.AUTO_REBOOT_MAX = max(0, int(cfg.get("safety", "auto_reboot_max")))
    except Exception:
        pass  # 非数字就沿用 flash.py 的默认值

    # 主机临时 HTTP 服务器端口。程序在端口被占用时会顺延并写回 config.ini，
    # 这里照读即可 —— 顺延过的值下次就是首选值。
    try:
        flash.LOCAL_HTTP_PORT = int(cfg.get("net", "http_port"))
    except Exception:
        pass  # 非数字就沿用 flash.py 的默认值


def sg_defaults(model=None):
    """星网锐捷 SG350H tab 的默认值（新建配置或点「恢复默认」时用）。"""
    import models as models_mod
    m = model or models_mod.get("sg350h")
    # 两个刷机文件名以 flash.py 里的常量为准（那边是实际使用的地方），
    # 这里只是把默认值抄进新建的 config.ini，用户可直接改成自己的文件名/路径。
    try:
        import flash as _flash
        trans = _flash.SG_TRANSITION_FILE
        mtd7 = _flash.SG_MTD7_FILE
    except Exception:  # noqa: BLE001  flash 还没导入时退回字面默认值
        trans, mtd7 = "sg350h过渡固件.itb.bin", "sg350h-mtd7.bin"
    return {
        "router_ip": m.router_ip,
        "super_username": m.super_user,
        "super_password": m.super_password,
        "telnet_password": m.telnet_password,
        "wan": "false",
        "transition_file": trans,
        "mtd7_file": mtd7,
    }


def apply_sg_to_flash(cfg, flash):
    """把星网锐捷 SG350H tab 的配置写进运行时状态（与贝尔/烽火两套完全独立）。

    telnet 账号是设备端固定的 `admin`，界面上不提供修改 —— 填别的也登不上，
    与其让人填错，不如不显示这一栏。
    """
    import device as device_mod
    import models as models_mod
    m = models_mod.get("sg350h")
    # telnet_username 同上：SG350H 的账号固定是 admin，别让 [telnet] 里的
    # 贝尔账号（user / useradmin）排到前面去白试一次。
    prof = device_mod.configure_device("sg350h", overrides={
        "telnet_username": m.telnet_user,
        "router_ip": cfg.get("sg", "router_ip", fallback="").strip(),
        "super_username": cfg.get("sg", "super_username", fallback="").strip(),
        "super_password": cfg.get("sg", "super_password", fallback="").strip(),
        "telnet_password": cfg.get("sg", "telnet_password", fallback="").strip(),
    })
    # 同理：fixed_creds 机型的密码优先取机型档案里的这两项。
    try:
        prof.telnet_password = (cfg.get("sg", "telnet_password", fallback="").strip()
                                or m.telnet_password)
        prof.su_password = (cfg.get("sg", "super_password", fallback="").strip()
                            or m.su_password)
    except Exception:
        pass
    # 这个机型没有 FTP（也用不着：su root 只要密码），刷机也还没做；
    # 把两个自动开关摆正，免得 run_flow 读到上一个 tab 留下的值去做多余的事。
    flash.AUTO_ENABLE_TELNET = True
    flash.AUTO_ENABLE_FTP = False
    # 刷机文件名/路径：留空就沿用 flash.py 的默认值，绝不写成空串
    # （空串会让 find_sg_file 去 stat 一个目录，报出莫名其妙的错误）。
    for key, attr in (("transition_file", "SG_TRANSITION_FILE"),
                      ("mtd7_file", "SG_MTD7_FILE")):
        val = cfg.get("sg", key, fallback="").strip()
        if val:
            setattr(flash, attr, val)
    return m


def hx5_defaults(model=None):
    """CMDC HX5-9saLite tab 的默认值（新建配置或点「恢复默认」时用）。"""
    import models as models_mod
    m = model or models_mod.get("hx5")
    return {
        "router_ip": m.router_ip,
        "super_username": m.super_user,
        "super_password": m.super_password,
        "transition_file": "hx5过渡固件.itb.bin",
    }


def apply_hx5_to_flash(cfg, flash):
    """把 CMDC HX5-9saLite tab 的配置写进运行时状态。

    和 [sg] 一样是独立一套：不碰贝尔/烽火的 [device]/[telnet]/[super]，
    否则在一个 tab 保存就会把另一个 tab 的账号冲掉。
    """
    import device as device_mod
    import models as models_mod
    m = models_mod.get("hx5")
    # 这台机器只有一套凭据：**网页超级账号 / 密码**。
    #   · telnet 登录账号 = 网页超级账号，密码相同；
    #   · 登录后是受限用户（uid=108），`su root` 的密码还是它。
    # 所以一律从 super_* 派生，不读独立的 telnet_password —— 之前那行是照抄
    # 贝尔/烽火的「另一套 telnet 凭据」，真机上会让人以为还要再填一次。
    super_user = (cfg.get("hx5", "super_username", fallback="").strip()
                  or m.super_user)
    super_pass = (cfg.get("hx5", "super_password", fallback="").strip()
                  or m.super_password)
    # telnet 账号必须显式给：config.ini 的 [telnet] username 是贝尔留下的
    # （user / useradmin），不覆盖会被当成「用户明确指定」排到候选第一位，
    # 真机实测白烧一次认证机会（HX5 连错三次锁一段时间）。
    prof = device_mod.configure_device("hx5", overrides={
        "telnet_username": super_user,
        "telnet_password": super_pass,
        "su_user": "root",
        "su_password": super_pass,
        "router_ip": cfg.get("hx5", "router_ip", fallback="").strip(),
        "super_username": super_user,
        "super_password": super_pass,
    })
    # 上个机型（贝尔）在运行期找回的明文密码不能带过来 —— configure_device
    # 只覆盖非空值，清不掉。留着它，真机上密码一旦不匹配就多烧一次认证。
    try:
        device_mod.TELNET.manual_password = ""
        device_mod.TELNET.manual_su_password = ""
    except Exception:
        pass
    # 把「这台机器唯一的凭据」写进机型档案：device.TelnetAuth 对
    # fixed_creds 机型优先读 profile.telnet_password / profile.su_password，
    # 这样即使 config.ini 的 [telnet] 段被别的机型写脏了也不会用错密码。
    try:
        prof.telnet_password = super_pass
        prof.su_password = super_pass
    except Exception:
        pass
    # 这台机器既没有 FTP 也不需要（su root 只要密码）。
    flash.AUTO_ENABLE_TELNET = True
    flash.AUTO_ENABLE_FTP = False
    # 过渡固件文件名/路径：留空就沿用 flash.py 的默认值，绝不写成空串
    # （空串会让 find_hx5_file 去 stat 一个目录，报出莫名其妙的错误）。
    val = cfg.get("hx5", "transition_file", fallback="").strip()
    if val:
        flash.HX5_TRANSITION_FILE = val
    return m


def apply_model(cfg, flash, model=None):
    """按机型把默认值填进 device 的机型档案（再用 config.ini 里的用户值覆盖）。

    为什么需要这一步：`config.ini` 里存的账号密码是**上次选中的机型**的。
    切换机型时如果直接沿用，就会拿贝尔的 `user`/`j3ba73@8` 去登烽火，
    白耗认证机会甚至触发锁定。所以切换机型时应该先用机型默认值打底。

    2026-10 重构：机型档案的归属地是 `device.py`（`configure_device()`），
    这里**不再往 flash 模块挂属性** —— 那些 `flash.MODEL_*` 赋值重构后是死代码
    （写上去也没人读，只会让人以为它还在生效）。`flash` 参数保留是为了不改调用方。
    model 为 None 时读 cfg 里的 [device] model。
    """
    import device as device_mod
    import models as models_mod
    m = model or models_mod.get(cfg.get("device", "model", fallback=""))
    # 只传非空的：configure_device 里空值一律忽略，所以 [device] 留空时
    # 会自然落到机型档案的默认值（地址/端口/账号）。
    device_mod.configure_device(m.key, overrides={
        "router_ip": cfg.get("device", "router_ip", fallback="").strip(),
        "mac": cfg.get("device", "mac", fallback="").strip(),
    })
    return m


def apply_fh_to_flash(cfg, flash):
    """把烽火 tab 的配置写进运行时状态（与贝尔那套完全独立）。

    与 apply_model/apply_to_flash 的区别：那两套按「机型档案」推默认值，
    适合贝尔那种「一个机型一套固定账号」；烽火这边用户可能同时装了多个
    AN7581 机型（HG5585F、HG5382A……），账号密码是用户填的，所以直接
    以 config.ini 的 [fh] 段为准，只在留空时才用机型档案兜底。

    2026-10 重构：机型/凭据都进 `device.py`，这里不再往 flash 模块挂属性。
    """
    import device as device_mod
    import models as models_mod
    m = models_mod.get("hg5585f")
    # 只传非空的：configure_device 里空值一律忽略，于是「选填」留空时
    # 仍然落到机型档案的推导值（FH-nE7jA%5m / Fh@+MAC 后 6 位）。
    device_mod.configure_device("hg5585f", overrides={
        "router_ip": cfg.get("fh", "router_ip", fallback="").strip(),
        "mac": cfg.get("fh", "mac", fallback="").strip(),
        # 用户手填的密码：优先级高于机型档案推导值（见 flash._password_candidates）。
        # 留空就是空串，不参与候选，所以不影响默认行为。
        "manual_password": cfg.get("fh", "telnet_password", fallback="").strip(),
        "manual_su_password": cfg.get("fh", "su_password", fallback="").strip(),
        "super_username": cfg.get("fh", "super_username", fallback="").strip(),
        "super_password": cfg.get("fh", "super_password", fallback="").strip(),
    })
    # telnet 密码是固定值 FH-nE7jA%5m（固件里解出来的），[fh] 里刻意**没有**
    # 「telnet 密码」这个键 —— 避免用户填错反而登录不上；要手填就走「选填」那条。
    # 烽火不刷 tcboot，备份/刷写合并成 stock2ubi 一步，这两个开关无所谓，
    # 但保持与贝尔一致，避免 run_flow 里读到旧值。
    flash.AUTO_ENABLE_TELNET = True
    flash.AUTO_ENABLE_FTP = False
    return m


def fh_defaults(model=None):
    """烽火 tab 的默认值（新建配置或点「恢复默认」时用）。"""
    import models as models_mod
    m = model or models_mod.get("hg5585f")
    return {
        "router_ip": m.router_ip,
        "mac": "",
        "super_username": m.super_user,
        "super_password": m.super_password,
        "telnet_password": "",
        "su_password": "",
    }


def model_defaults(model):
    """某机型的默认账号密码，供 GUI「切换机型」时填充表单。"""
    return {
        "device": {"router_ip": model.router_ip},
        "telnet": {
            "username": model.telnet_user,
            "password": model.telnet_password,
            "su_user": model.su_user,
            "root_password": model.su_password,
        },
        "super": {
            "username": model.super_user,
            "password": model.super_password,
        },
    }
