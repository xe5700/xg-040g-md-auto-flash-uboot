# bin 分支 —— 过渡固件与 mtd7 分区

这个分支**只放体积大的二进制**，不放源码。源码在 `master` 分支的 `flash-tools/` 里。

每次往本分支 push，GitHub Actions（`.github/workflows/bin-release.yml`）会自动重建
**[`bin-latest` Release](https://github.com/xe5700/xg-040g-md-auto-flash-uboot/releases/tag/bin-latest)**，
把下面这些文件作为附件发布（附件名用 ASCII，GitHub 会删掉中文名，所以要改名）。

| 分支里的文件 | Release 附件名 | 用途 | 下载后请重命名为 |
|---|---|---|---|
| `bin/sg350h-mtd7.bin` | `sg350h-mtd7.bin` | 星网锐捷 SG350H 的**归零版**启动槽头（`BootImageNum=0`），刷过渡系统时一并写 mtd7 用 | 保持原名 |
| `bin/sg350h过渡固件.itb.bin` | `sg350h-transition-initramfs.itb.bin` | SG350H 的 ImmortalWrt 过渡系统（initramfs，约 19.7 MiB，已带 480 字节中兴头） | `sg350h过渡固件.itb.bin` |
| `bin/hx5过渡固件.itb.bin` | `hx5-transition-initramfs.itb.bin` | CMDC HX5-9saLite 的 ImmortalWrt 过渡系统（initramfs，约 14.3 MiB，已带 480 字节中兴头） | `hx5过渡固件.itb.bin` |

> **SG350H 过渡固件是怎么来的**：上游 ZWRT 给的是**裸 FIT**
> （`immortalwrt-zte-zx279133-star_sg350h-initramfs.itb`，20,663,976 字节，开头就是
> `d0 0d fe ed`）。SG350H 的 A 槽 mtd3 和 HX5 一样，需要「480 字节中兴头 + FIT」，
> 裸 FIT 直接写进去不会启动。这里这份是用 **SG350H 原厂备份的 mtd3 头**当模板、
> 由 `hx5_pack_initramfs.py` 重新算长度/CRC 打出来的（20,664,456 字节）。
> 打包后 7 项结构校验（魔数 / 头长 / 总长 / 载荷长 / 载荷 CRC / 头 CRC / FIT 位置）全过，
> 但**还没在真机上验证启动**；写的是 A 槽，起不来会自动回退 B 槽原厂系统，风险可控。
> 注意 SG350H 原厂头里 `0x54` 那个字段是 `55,191,088`（原厂整包长度，和 `0x68` 不一致），
> 我们按 HX5 已验证的规矩写成 `480 + 载荷长`；HX5 真机实验证明 bootloader 不校验这个字段。

## 怎么用

1. 从 `bin-latest` Release 下载 zip/exe 和上面对应的二进制；
2. 把二进制**重命名**成上表最后一列的名字，放到 `xe-pon-flash-toolkit.exe` 同目录；
3. 打开程序，选对应机型的「刷过渡系统」按钮即可（程序会先做 CRC / 结构校验，
   再传上设备）。

> HX5 只有过渡固件，没有 mtd7 文件 —— 它不需要改启动槽。
> 过渡固件刷完进入内存系统后，正式固件的 `sysupgrade` 由你自己做，工具不代做。

## 校验

Release 里附 `SHA256SUMS.txt`。下载后：

```bash
sha256sum -c SHA256SUMS.txt
```

## 维护（更新二进制）

在本分支的检出目录里跑 `./publish.sh`：

```bash
./publish.sh --from ~/Downloads     # 从指定目录拷入三份文件（有哪份拷哪份）
./publish.sh                        # 不给 --from 就用当前目录
```

脚本会把文件拷进 `bin/`、提交、推送；推送后 Actions 自动重建 `bin-latest`。
