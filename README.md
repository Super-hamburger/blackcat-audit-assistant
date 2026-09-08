# BlackCat Audit Assistant 开发仓库

- 本机 canonical：`D:\AI_Workspace\project-blackcat-audit-assistant\blackcat-audit-assistant-development`
- 开发分支：`codex/development-v5.0.4`
- 正式基线：`v5.0.4` / `748afb96d78e2074b918ba8ff4d5b5a8cfde96ad`
- 生产状态：仍是迁移候选；L3 和路径切换完成前，旧桌面目录继续作为正式/回退源。

本仓库由正式基线通过独立本地 clone 建立，拥有自己的 `.git`、objects 和 config，不使用 alternates，也不继承旧 linked-worktree 元数据。初始 `origin` 指向本机旧候选源码，仅用于本地来源保留；fetch、push、远程地址变更或发布必须另获授权。

## 治理检查

从外层项目运行：

~~~powershell
Set-Location D:\AI_Workspace\project-blackcat-audit-assistant
& .\tools\Test-BlackCatGovernance.ps1 -Enforce
~~~

只有输出 `ReadyForDevelopment=True` 才能开始修改。检查器验证正式基线、独立 Git 管理目录、旧 worktree 交接证据、两层规则及两个暂存区的禁止项；它不会自动清理或修改文件。

## 运行

2026-09-08 本机文件粘贴修复位于 `codex/file-paste-recipient-truncation-20260908` 分支。辅助表姓名在长度上限截短且其他身份字段一致时，成品保留主表完整姓名。该源码修复尚未替换正式 v5.0.4 EXE，也未发布远程更新。研究和验证记录位于外层 `docs/research/2026-09-08-file-paste-recipient-truncation.md` 与 `docs/validation/2026-09-08-file-paste-recipient-truncation.md`。

~~~powershell
Set-Location D:\AI_Workspace\project-blackcat-audit-assistant\blackcat-audit-assistant-development
python -B app.py
~~~

首次安装依赖可使用 `install_dependencies.bat`，但安装属于环境写入，执行前应单独确认当前 Python 环境和依赖来源。

## 测试

完整 Python L1 从外层项目运行，以便把可写目录隔离到系统临时目录并阻断远程更新：

~~~powershell
Set-Location D:\AI_Workspace\project-blackcat-audit-assistant
& .\tools\Invoke-BlackCatPythonL1.ps1
~~~

源码自检必须写入外层 `docs/validation` 的新报告文件，不得覆盖既有报告。浏览器、真实站点、打印、扫码、订单、上传和计划任务不属于 L1。

## 代码边界

- `app.py`：桌面入口和界面装配。
- `modules/`：业务功能，新增行为优先放在这里。
- `core/`：路径、更新、插件、国际化等基础能力。
- `tests/`：自动化回归。
- `data/changelog.json` 与 `docs/CHANGELOG_FULL.md`：业务功能变更必须同步维护。

## 构建

历史入口包括 `installer/build_portable.bat` 和 `installer/build_onefile.bat`。旧 `tools/build_release.py`、`tools/clean.py` 暂停使用；任何构建必须先有 L2 计划和包内容检查，不能把历史输出、日志、用户数据或本机配置打入安装包。

## 发布

只有用户明确要求发布时，才更新 `version.json`、`APP_VERSION`、远程更新示例和发布包名称。发布前必须完成 L1、L2、L3；涉及真实数据或批量操作时还需 L4。外层 `_releases` 规则和 SHA-256、验证、回滚文件缺一不可。

## 回退与旧功能恢复

停止使用本开发目录即可回退；不得删除旧桌面源、旧 canonical、外部 worktree 或 `.handoff`。旧分叉和 `a4b2`/`223c` 中的未提交功能只能单独研究、先补失败测试，再选择性移植；禁止整树复制或自动 merge。
