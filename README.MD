# 邪恶的光猫刷机工具箱

源码、文档、截图和应用都在 [`flash-tools/`](flash-tools/) 目录里 —— 项目说明请看
[flash-tools/README.MD](flash-tools/README.MD)。

- **下载程序**：见 [Releases](https://github.com/xe5700/xg-040g-md-auto-flash-uboot/releases/latest)
  （`xe-pon-flash-toolkit-v*.zip` 解压即用）。
- **下载过渡固件 / mtd7 分区**：见 [`bin-latest` Release](https://github.com/xe5700/xg-040g-md-auto-flash-uboot/releases/tag/bin-latest)。
  这些是体积较大的二进制（上游 ImmortalWrt 编译产物、设备备份改出来的归零版启动槽），
  单独放在 `bin` 分支里维护，仓库主分支不带它们。

> 仓库根目录只保留 `.github/`（GitHub Actions 必须在根）、`.gitignore`（要管住
> 根目录下的备份/临时产物）和这份索引 README，其余全部在 `flash-tools/`。
