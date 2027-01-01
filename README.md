# BlackCat Audit Assistant

黑猫审单助手是一个本地 Windows 工具：文件粘贴、面单压缩、面单打印、扫码验单。

## 正式版本

- 版本：6.0.0
- [下载 Windows 安装包](https://github.com/Super-hamburger/blackcat-audit-assistant/releases/download/v6.0.0/BlackCatAuditAssistant_Setup_6.0.0.zip)
- 安装包 SHA-256：`2f7f793fbc2565c453fb56f44372f380091839d957228d06331f720f6eda28a5`
- [发布说明](https://github.com/Super-hamburger/blackcat-audit-assistant/releases/tag/v6.0.0)
- [自动更新清单](https://super-hamburger.github.io/blackcat-audit-assistant/update_manifest.json)
- 旧版：[5.0.5](https://github.com/Super-hamburger/blackcat-audit-assistant/releases/tag/v5.0.5)

## 6.0.0 更新

- 【更新前请看】如果 BlackCatAuditAssistant.exe 旁边就有 data 文件夹，请先把 data 复制到别处备份，更新后再放回来；否则旧记录和设置会被清掉。没有 data 文件夹就不用管。
- 全新界面：文件粘贴、面单压缩、面单打印、扫码验单四个功能，支持浅色和深色。
- 文件粘贴：以黑猫宅急便模板为主表，按订单补上货架，其他内容保持原样。
- 面单打印：按客户分组，宅急便和投函可一起或分开打印，严格按货架排序，可调整打印位置。
- 扫码验单：从共创网站读取待发货的单件订单，出库单号和 SKU 都对上才放行，每种结果有不同的颜色和声音；没放行的订单可导出 Excel。
- 面单压缩沿用 5.0.5 的处理方式；输出默认放在桌面当天日期的文件夹，并自动选中文件。

## 分发范围

公开主分支用于下载页和自动更新清单，不包含本机日志、输出、临时安装目录或用户数据。安装包通过 GitHub Release 分发，其他电脑通过更新清单检查新版本。源码在 `release/v6.0.0` 分支。
