# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置：把 GUI 打成单个 Windows exe。

用法（在装了 pyinstaller 的 Windows Python 下）：
    pyinstaller --clean --noconfirm build_exe.spec

产物：dist/xe-pon-flash-toolkit.exe（单文件、无控制台窗口）
      用户把 tcboot.bin 放到 exe 同目录即可刷机。

⚠️ 关键点：flash.py 及其机型子类（machine_*.py）是用**普通 import** 加载的，
但 PyInstaller 静态分析 gui.py 时看不到 flash.py 内部的 import（它本身只在
运行时才被 import）。所以 flash.py 里用到的标准库必须在这里手工列进
hiddenimports，否则打包出来的 exe 一跑就报 ModuleNotFoundError
（踩过：http.server，备份用的临时 HTTP 服务器就依赖它）。

这些 .py 同时也是 datas 里的**数据文件**（不是 hiddenimports）：打包成
单文件 exe 后它们被解到 sys._MEIPASS，config.ensure_import_path() 把
「exe 所在目录 + _MEIPASS」插进 sys.path（exe 目录优先），于是
`import flash` 既能找到它们，也允许用户直接替换 exe 同目录那份而不用重打包
（已实测：往 exe 同目录丢一个 VERSION = "HOT-REPLACE-OK" 的 flash.py，
自检日志里读到的就是这个版本号）。
"""
import os
import sys

block_cipher = None

# 版本号从 version.py 读（唯一来源），不要在别处再写一遍。
sys.path.insert(0, SPECPATH)
try:
    from version import VERSION, REPO, version_tuple
except Exception:
    VERSION, REPO = "0.0.0", ""
    def version_tuple():
        return (0, 0, 0)

_VT = version_tuple()

# 生成 Windows 版本资源文件：这样 exe 右键「属性 → 详细信息」里能看到版本号，
# 而不是一片空白。PyInstaller 的 version= 参数只接受文件路径，所以在这里现写。
_VERSION_INFO = f"""VSVersionInfo(
  ffi=FixedFileInfo(
    filevers={_VT + (0,)},
    prodvers={_VT + (0,)},
    mask=0x3f, flags=0x0, OS=0x40004, fileType=0x1, subtype=0x0,
    date=(0, 0)
  ),
  kids=[
    StringFileInfo([
      StringTable('080404B0', [
        StringStruct('CompanyName', 'xe5700'),
        StringStruct('FileDescription', '邪恶的光猫刷机工具箱'),
        StringStruct('FileVersion', '{VERSION}'),
        StringStruct('InternalName', 'xe-pon-flash-toolkit'),
        StringStruct('LegalCopyright', 'AGPL-3.0-only'),
        StringStruct('OriginalFilename', 'xe-pon-flash-toolkit.exe'),
        StringStruct('ProductName', '邪恶的光猫刷机工具箱'),
        StringStruct('ProductVersion', '{VERSION}'),
        StringStruct('Comments', 'https://github.com/{REPO}'),
      ])
    ]),
    VarFileInfo([VarStruct('Translation', [2052, 1200])])
  ]
)
"""
_VERSION_FILE = os.path.join(SPECPATH, "_version_info.txt")
with open(_VERSION_FILE, "w", encoding="utf-8") as _f:
    _f.write(_VERSION_INFO)

# 这些本地 .py 同时进 datas：单文件 exe 下它们被解到 sys._MEIPASS，
# config.ensure_import_path() 把「exe 目录 + _MEIPASS」插进 sys.path（exe 目录
# 在前），`import flash` 就能找到。
#
# 哪些会真的进 PYZ、哪些只以 datas 形式存在，取决于 PyInstaller 静态分析能否
# 顺着 import 链条看到它们 —— 所以名单不必精确：datas 这份一定会解包出来，
# 静态分析漏了也有兜底。运行时的判据只有一条：self_test() 能不能 import 到
# （_check_bundle_guard.py 守着这条）。
#
# ⚠️ 关于「热替换」：只有**没进 PYZ** 的那些，用户替换 exe 同目录同名 .py 才
# 生效（PYZ 里的模块由 PyiFrozenFinder 先命中，文件系统那份会被盖过去）。
# 实测 → 目前 flash.py / machine_*.py / ttl_rescue.py / sg350h_telnet.py /
# nandcheck.py / device.py / fhreport.py 可热替换；models / fhtool /
# serial_shell / fhfactory / fhdecrypt 已在 PYZ 里，替换无效。这是静态分析的
# 副产物，不是需要刻意维持的契约。
datas = [
    ("flash.py", "."),
    ("models.py", "."),
    ("fhtool.py", "."),
    ("serial_shell.py", "."),
    # fhfactory.py 是 flash.py 在烽火备份后动态 import 的（生成 1 MiB factory）。
    ("fhfactory.py", "."),
    # fhdecrypt.py 同理：只有 telnet 密码被拒时才动态 import（解 param.pdt.enc）。
    # 它是「密码找回」兜底通道的核心，漏打就等于这条功能在 exe 里不存在。
    ("fhdecrypt.py", "."),
    # fhreport.py 是「导出诊断包」用的：把设备上密码相关的文件和密文打包成 zip
    # 交给作者分析。同样是按钮回调里动态 import。
    ("fhreport.py", "."),
    # ttl_rescue.py 是 TTL / XMODEM 救砖（第四个标签页）。gui.py 里 `import
    # ttl_rescue`，同样靠 datas 解包到 _MEIPASS 才能被 import 到。
    # 踩过：v2.4.0 的 exe 漏了这一行，用户点救砖报「找不到 ttl_rescue.py」。
    ("ttl_rescue.py", "."),
    # nandcheck.py 是 flash.py 里 `import nandcheck` 判断 preloader 的 ECC 与
    # 设备颗粒是否匹配。漏了它不会崩（flash.py 有 try/except 兜底），但华邦
    # 机型那道闸会**静默失效** —— 这比崩了更糟，所以这里必须带上。
    ("nandcheck.py", "."),
    # device.py 是机型/凭据/端口这些「每台机器不一样的量」的归属地（2026-10 重构：
    # 以前是 flash.py 里一堆模块级 global，GUI 走 run_flow() 时没人灌 → 贝尔机型
    # 拿着空账号去逐个试）。flash.py 和 gui.py 都 import 它。
    ("device.py", "."),
    # sg350h_telnet.py 是星网锐捷 SG350H（界面上第三个 tab）的一键开 Telnet 后端。
    # machine_sg350h 里 `import sg350h_telnet`，靠 datas 解包才能 import 到。
    ("sg350h_telnet.py", "."),
    # machine_*.py 是各机型的刷机动作（贝尔/烽火/星网锐捷/CMDC 各一个类）。
    # flash.py 的 get_machine() 用普通 __import__ 加载。
    # 以后新增机型，这里也要同步加一行，否则运行时报 ModuleNotFoundError。
    ("machine_base.py", "."),
    ("machine_bel.py", "."),
    ("machine_fh.py", "."),
    ("machine_sg350h.py", "."),
    ("machine_hx5.py", "."),
]
# tcboot.bin 是可选的：存在就一起打包，作为「找不到外部文件」时的兜底
if os.path.isfile("tcboot.bin"):
    datas.append(("tcboot.bin", "."))
# an758x-stock2ubi 同理：存在就打进去，用户也可以直接替换 exe 同目录的那份。
# 它是 aarch64 静态 ELF，不是本机可执行文件，只是要原样传到光猫 /tmp 去跑，
# 所以按 datas 处理（普通数据文件），不需要 binaries。
if os.path.isfile("an758x-stock2ubi"):
    datas.append(("an758x-stock2ubi", "."))
# icon.png 是窗口图标（tkinter 用）；exe 文件本身的图标用下面的 icon.ico。
# 两个都带上：ico 管资源管理器/快捷方式/任务栏，png 管运行时的窗口标题栏。
# 注意 ico 也要进 datas —— EXE(icon=...) 只把它写进 exe 的资源段，
# 那是给 Windows 看的，运行时 find_resource("icon.ico") 在解包目录里找不到它。
for _icon in ("icon.png", "icon.ico"):
    if os.path.isfile(_icon):
        datas.append((_icon, "."))

# 星网锐捷 SG350H 刷过渡系统要用的两个文件。存在才打进去（当兜底），
# 用户也可以直接替换 exe 同目录的那份 —— find_sg_file 优先看 exe 目录。
# 为什么进 datas 而不是走 GitHub Release 下载：mtd7.bin 是**归零版**启动槽头，
# 上游没有这个文件（是设备自己备份出来再手工改的），没地方去拉。
# 注意 exe 体积：过渡固件 26 MiB，加上去 exe 会到 40 MiB 左右。
# CI 只校验「不能太小」（<18000000 判失败），没有上限，所以没问题。
#
# CMDC HX5-9saLite 同理：只要过渡固件（它不改 mtd7，所以没有 mtd7 文件），
# 用户从 ZWRT 下载后改名放进来即可。
for _payload in ("sg350h-mtd7.bin", "sg350h过渡固件.itb.bin",
                 "hx5过渡固件.itb.bin"):
    if os.path.isfile(_payload):
        datas.append((_payload, "."))

# 运行时才 import 的第三方库靠这里声明：PyInstaller 顺着 gui.py 静态分析，
# 只能看到 gui.py 自己 import 的东西；flash.py / machine_*.py 是运行时
# （datas 解包后）才 import 的，它们内部的 import 静态分析看不到。
# 这个名单不必精确 —— 多列无害，漏列会在 exe 里报 ModuleNotFoundError
# （self_test() 会把这类问题抓出来，CI 每次打包后都跑）。
FLASH_HIDDEN = [
    "telnetlib3",
    "telnetlib3.telnetlib",
    # 烽火机型的后端：flash.py 里按需 import fhtool，fhtool 再 import
    # fh_tool_cli 的库函数。整条链都是延迟导入，静态分析看不到，必须显式声明，
    # 否则选烽火机型时 exe 会报 ModuleNotFoundError。
    "fhtool",
    "fh_tool_cli",
    "fh_tool_cli.backends",
    "fh_tool_cli.backends.fh_tool",
    "fh_tool_cli.backends.telnet",
    "fh_tool_cli.credentials",
    # fh_tool_cli 的传递依赖：实测 import fh_tool_cli.backends.fh_tool
    # 会连带加载这些（crypto 用 cryptography，RPC 用 requests，日志用 rich）
    "cryptography",
    "cryptography.hazmat.primitives.ciphers",
    "cryptography.hazmat.primitives.ciphers.aead",
    "cryptography.hazmat.primitives.padding",
    "requests",
    "urllib3",
    "certifi",
    "charset_normalizer",
    "idna",
    "chardet",
    "attr",
    "rich",
    "rich.console",
    "http.server",          # 备份用的临时 HTTP 服务器（曾漏掉，exe 报错）
    "http.cookiejar",
    "urllib.request",
    "urllib.parse",
    "urllib.error",
    "posixpath",
    "base64",
    "hashlib",
    "subprocess",
    "threading",
    "socket",
    "json",
    "re",
    "time",
    # TTL 串口：pyserial 是唯一一个「只在用 TTL 时才需要」的第三方依赖，
    # 同样是延迟 import 的，静态分析收不到。
    "serial",
    "serial.tools",
    "serial.tools.list_ports",
    # 延迟 import 的本地模块（flash.py / machine_*.py 里用到；它们自己也是
    # datas 解包出来的，静态分析追不到）
    "models",
    "serial_shell",
    "fhtool",
    # TTL / XMODEM 救砖：gui.py 与 flash.py --mode ttl 里都 import ttl_rescue；
    # nandcheck 是 check_nand_ecc_compat 里 import 的。
    # （两者同时也进了上面的 datas —— exe 里靠那份解包文件被 import 到。）
    "ttl_rescue",
    "nandcheck",
    # 机型/凭据状态（flash.py 与 gui.py 都 import 它）
    "device",
    # 机型子类模块：flash.get_machine() 用普通 __import__ 加载它们。
    # 同样也在上面 datas 里（漏了会 ModuleNotFoundError，self_test 会报）。
    "machine_base",
    "machine_bel",
    "machine_fh",
    "machine_sg350h",
    "machine_hx5",
]

a = Analysis(
    ["gui.py"],
    pathex=[],
    binaries=[],
    datas=datas,
    hiddenimports=FLASH_HIDDEN,
    hookspath=[],
    runtime_hooks=[],
    excludes=[
        # 明显用不到的大件，砍掉能显著减小体积
        "numpy", "pandas", "matplotlib", "PIL", "scipy",
        "PyQt5", "PySide2", "pytest",
    ],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)
pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    [],
    name="xe-pon-flash-toolkit",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,          # GUI 程序，不要黑框
    disable_windowed_traceback=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    # exe 文件自身的图标（资源管理器 / 快捷方式 / 任务栏用这个）
    icon="icon.ico" if os.path.isfile("icon.ico") else None,
    # Windows 版本资源（右键属性→详细信息），由上面的 _VERSION_FILE 生成
    version=_VERSION_FILE,
)
