# bin 分支 —— 过渡固件与 mtd7 分区

这个分支**只放体积大的二进制**，不放源码。源码在 `master` 分支的 `flash-tools/` 里。

每次往本分支 push，GitHub Actions（`.github/workflows/bin-release.yml`）会自动重建
**[`bin-latest` Release](https://github.com/xe5700/xg-040g-md-auto-flash-uboot/releases/tag/bin-latest)**，
把下面这些文件作为附件发布（附件名用 ASCII，GitHub 会删掉中文名，所以要改名）。

| 分支里的文件 | Release 附件名 | 用途 | 下载后请重命名为 |
|---|---|---|---|
| `bin/sg350h-mtd7.bin` | `sg350h-mtd7.bin` | 星网锐捷 SG350H 的**归零版**启动槽头（`BootImageNum=0`），刷过渡系统时一并写 mtd7 用 | 保持原名 |
| `bin/sg350h过渡固件.itb.bin` | `sg350h-transition-initramfs.itb.bin` | SG350H 的 ImmortalWrt 过渡系统（initramfs，约 26 MiB） | `sg350h过渡固件.itb.bin` |
| `bin/hx5过渡固件.itb.bin` | `hx5-transition-initramfs.itb.bin` | CMDC HX5-9saLite 的 ImmortalWrt 过渡系统（initramfs，约 14.3 MiB，已带 480 字节中兴头） | `hx5过渡固件.itb.bin` |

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
