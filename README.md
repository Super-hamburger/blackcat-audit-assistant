# BlackCat Audit Assistant

黑猫审单助手是一个本地 Windows 工具，用于文件粘贴生成上传表、面单压缩、处理记录、数据统计和版本更新记录维护。

## 正式版本

- 版本：5.0.5
- [下载 Windows 安装包](https://github.com/Super-hamburger/blackcat-audit-assistant/releases/download/v5.0.5/BlackCatAuditAssistant_Setup_5.0.5.zip)
- 安装包 SHA-256：`a50a5eca37cdd0377b84ecc7997c87c131d193a8cf77e713005e5ed9809bf98a`
- [发布说明](https://github.com/Super-hamburger/blackcat-audit-assistant/releases/tag/v5.0.5)
- [自动更新清单](https://super-hamburger.github.io/blackcat-audit-assistant/update_manifest.json)

## 5.0.5 更新

- 文件粘贴按订单从黑猫辅助表补全客服号码，保留主表收件号码、货位与 LP 标记。
- 电话输出为最多 15 位半角数字，邮编输出为 7 位半角数字，保留全部数字及前导零。
- 区分字段缺失、非文本、格式错误与两表不一致，提供原始行号和字段位置。
- 隔离各行标记颜色，显示运输方式待确认数量；打开输出文件夹失败时保留成品。
- 兼容辅助表姓名按 CP932 的 32 字节上限精确截短，成品保留主表完整姓名。

## 分发范围

公开主分支用于下载页和自动更新清单，不包含本机日志、输出、临时安装目录或用户数据。安装包通过 GitHub Release 分发，其他电脑通过更新清单检查新版本。
