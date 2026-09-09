# 本机电话诊断修复，未发布

本页为前一阶段历史记录。下述 0 开头及 10/11 位限制已被官方 B2 数据交换规范纠正，不能仅凭 12 位认定源数据错误；当前规则见 [本机 B2 格式修复](LOCAL_B2_PHONE_FORMAT_20260909.md)。旧验证只证明旧限制当时生效，不证明限制正确。

追加同类审查同时修复：无效/空邮编及空姓名的“不一致”误报，提供统一字段定位；生成完成后自动打开目录的普通 OSError 不再删除成品，改为手动查看提示。保存失败、取消和安全门禁异常仍停止并清理。订单集合/重复键、既有合法格式归一及姓名精确截短规则继续保持。

两张表中的相同无效电话原来统一报为“收件电话不一致”。现在区分为空、非文本、格式错误与有效号码不一致，并显示原始 Excel 行号/字段。现有 0 开头、10 或 11 位及文本规则不变，原始号码不被修改；失败整批停止且不写成功处理记录。

源码分支为 `codex/file-paste-phone-diagnostics-20260909`，基于已有 5.0.5 候选源码；不是新的正式版本。原正式 5.0.4 安装、原始工作簿和旧候选包保留。没有远程发布、上传或业务窗口操作。

## 验证与构建

从外层项目执行：

```powershell
pwsh -NoProfile -File .\tools\Test-BlackCatGovernance.ps1 -Enforce
pwsh -NoProfile -File .\tools\Invoke-BlackCatPythonL1.ps1
& "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe" -I -B .\.codex-temp\build-phone-diagnostics-20260909.py <通过验证的完整源码提交>
```

构建拒绝已有输出目录，只从精确干净提交的白名单导出输入；独立输出为 `D:\AI_Workspace\_local_tests\blackcat-phone-diagnostics-20260909`。源码 AST/JSON 和源码/EXE `--self-test --self-test-output <新报告文件>` 均须通过。自测含真实合成工作簿的正向生成及同号无效的准确拦截。外层 `docs/validation/2026-09-09-file-paste-phone-diagnostics.md` 汇总本次结果及提交/哈希。

## 桌面复试入口

来源任务先协调独占使用时间，确认 canonical 保持此次修复提交，再从外层项目执行：

```powershell
pwsh -NoProfile -File .\tools\Invoke-BlackCatDesktopL3.ps1 -GuiAuthorized -MaxRuntimeMinutes 30
```

不指定其他 worktree；入口隔离运行目录、单实例名称和网络。运行期间冻结 canonical 源码与全部 Git 操作直到 runner 正常退出。实际 GUI 复试由来源任务负责，本次自动测试不代表可见窗口验收。普通 L3 禁止自动打开目录，因此正向生成的 GUI 验收有该已知限制。

候选 EXE 只先用于冻结自测，不直接双击：单独的程序文件夹不会隔离正式数据路径或单实例名称。官方 L3 不接受任意 EXE 或源码快照，不能用自定义启动绕过入口。

未知邮编前缀/额外横线、姓名更多等价形式和新版表缺单号业务行与页脚的判定边界保留待确认，不猜测或静默变更业务规则。共享文件探测重名和异常清理残留提示另行记录于外层研究卡，不声明整条产品链路不存在其他缺陷。

## 数据与回退

原表仍含不合规则的 12 位收件号码时，应显示格式错误并停止，请业务核对原号码。程序不能推断应删除哪一位。停用此次本机修复即可退回原软件；基线 `0076ed9964ede2fa53168ef062b44b1809b12dd6`、原安装和原表保留，不覆盖或清理。
