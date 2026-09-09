# BlackCat Audit Assistant 开发仓库

- 本机 canonical：`D:\AI_Workspace\project-blackcat-audit-assistant\blackcat-audit-assistant-development`
- 当前发布分支：`codex/release-b2-format-v5.0.5`；远端源码分支 `release/v5.0.5`。
- 正式基线：`v5.0.4` / `748afb96d78e2074b918ba8ff4d5b5a8cfde96ad`
- 生产状态：仍是迁移候选；L3 和路径切换完成前，旧桌面目录继续作为正式/回退源。

本仓库由正式基线通过独立本地 clone 建立，拥有自己的 `.git`、objects 和 config，不使用 alternates，也不继承旧 linked-worktree 元数据。初始 `origin` 指向本机旧候选源码，仅用于本地来源保留；fetch、push、远程地址变更或发布必须另获授权。

## 治理检查

从外层项目运行：

~~~powershell
Set-Location D:\AI_Workspace\project-blackcat-audit-assistant
pwsh -NoProfile -File .\tools\Test-BlackCatGovernance.ps1 -Enforce
~~~

只有输出 `ReadyForDevelopment=True` 才能开始修改。检查器验证正式基线、独立 Git 管理目录、旧 worktree 交接证据、两层规则及两个暂存区的禁止项；它不会自动清理或修改文件。

## 运行

V5.0.5 按 B2 字段规范输出最多 15 位半角数字电话，移除旧的 0 开头、10/11 位限制；仅按长度不能把 12 位号码判定为错误。客服号码按订单从黑猫表补入，收件电话仍取主表；有效邮编统一输出 7 位半角数字。异常行标色保持独立，并显示运输方式待确认数量。原始表及本机正式安装保留。发布说明见 [V5.0.5](docs/RELEASE_5.0.5.md)，前期独立验证过程保留在 [本机修复记录](docs/LOCAL_B2_PHONE_FORMAT_20260909.md)。

V5.0.5 修复辅助表收件名达到长度上限后的精确截短兼容；生成文件保留主表完整姓名。订单、电话、邮编、客服号码校验继续生效。发布记录见 `docs/RELEASE_5.0.5.md`；本地正式安装与旧桌面回退源继续保留。

~~~powershell
Set-Location D:\AI_Workspace\project-blackcat-audit-assistant\blackcat-audit-assistant-development
python -B app.py
~~~

首次安装依赖可使用 `install_dependencies.bat`，但安装属于环境写入，执行前应单独确认当前 Python 环境和依赖来源。

## 测试

完整 Python L1 从外层项目运行，以便把可写目录隔离到系统临时目录并阻断远程更新：

~~~powershell
Set-Location D:\AI_Workspace\project-blackcat-audit-assistant
pwsh -NoProfile -File .\tools\Invoke-BlackCatPythonL1.ps1
~~~

源码自检必须写入外层 `docs/validation` 的新报告文件，不得覆盖既有报告。浏览器、真实站点、打印、扫码、订单、上传和计划任务不属于 L1。

## 代码边界

- `app.py`：桌面入口和界面装配。
- `modules/`：业务功能，新增行为优先放在这里。
- `core/`：路径、更新、插件、国际化等基础能力。
- `tests/`：自动化回归。
- `data/changelog.json` 与 `docs/CHANGELOG_FULL.md`：业务功能变更必须同步维护。

## 构建

本轮使用外层已审查的白名单脚本，从精确提交导出全新构建输入，依赖版本与资源哈希写入 BUILD_INPUTS.json：

~~~powershell
Set-Location D:\AI_Workspace\project-blackcat-audit-assistant
& "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe" -I -B .\.codex-temp\build-release-b2-format-20260909.py --source-commit <已通过治理的完整构建提交>
& "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe" -I -B .\.codex-temp\package-release-b2-format-20260909.py --source-commit <同一构建提交>
~~~

正式 EXE 使用 `--self-test --self-test-output <全新报告路径>`；ZIP 仅包含 `BlackCatAuditAssistant/`。新包使用全新发布目录并保留旧候选；内嵌清单 SHA 留空避免自引用，生成 ZIP 后只补源码清单和发布说明的真实 SHA，严格核验构建与发布提交的差异。

历史入口包括 `installer/build_portable.bat` 和 `installer/build_onefile.bat`。旧 `tools/build_release.py`、`tools/clean.py` 暂停使用；任何构建必须先有 L2 计划和包内容检查，不能把历史输出、日志、用户数据或本机配置打入安装包。

## 发布

只有用户明确要求发布时，才更新 `version.json`、`APP_VERSION`、远程更新示例和发布包名称。发布前必须完成 L1、L2、L3；涉及真实数据或批量操作时还需 L4。外层 `_releases` 规则和 SHA-256、验证、回滚文件缺一不可。

发布命令（仅在验证通过且已获发布授权后）：

~~~powershell
git push https://github.com/Super-hamburger/blackcat-audit-assistant.git HEAD:refs/heads/release/v5.0.5 refs/tags/v5.0.5
gh release create v5.0.5 <正式ZIP路径> --repo Super-hamburger/blackcat-audit-assistant --verify-tag --title "黑猫审单助手 V5.0.5" --notes-file docs/RELEASE_5.0.5.md
~~~

发布后在独立 Pages main 历史更新清单和下载页，先校验远端原 HEAD 并采用非强制快进；禁止把源码分支推到 main。复核公开清单与下载 SHA，以及旧版更新检查可发现 5.0.5。

## 回退与旧功能恢复

停止使用本开发目录即可回退；不得删除旧桌面源、旧 canonical、外部 worktree 或 `.handoff`。旧分叉和 `a4b2`/`223c` 中的未提交功能只能单独研究、先补失败测试，再选择性移植；禁止整树复制或自动 merge。
