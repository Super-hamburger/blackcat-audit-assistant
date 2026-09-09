# 本机 B2 格式修复，未发布

用户要求文件粘贴按订单补入黑猫宅急便表的客服号码，并修正格式错误。上传表 I 收件电话仍取一件代发主表，T 客服号码取对应订单的黑猫表“ご依頼主電話番号”；货位、LP 标记及完整收件名保留。

模板样式按单元格独立复制，异常行的颜色不会扩散至正常行，首行的业务标记也不会被当作后续行的模板。

[黑猫官方 B2 数据交换规范](https://bmypage.kuronekoyamato.co.jp/bmypage/pdf/new_exchange1.pdf) 第 1 页的电话字段允许半角数字与连字符，含连字符最多 15 字符；邮编允许 7 位半角数字。程序规范化电话的全半角和分隔符，输出全部原有数字，最多 15 位；有效邮编输出 7 位半角数字。不补零、删数字或猜号码。旧的 0 开头和 10/11 位限制不适合作为导入字段规则，上一阶段仅凭 12 位认定错误的说明已纠正。

空值、非文本电话、非法内容、超长和真正不一致仍按原表行号/字段提示并整批停止。未知运输方式保留空白标红，同时在成功提示单独计数；地址超长和数量异常继续标记。字段格式符合不代表号码实际可达，生成完成不代表已经由 B2 接收。

## 本地验证与构建

从外层项目执行官方检查，报告使用新文件名：

```powershell
pwsh -NoProfile -File .\tools\Test-BlackCatGovernance.ps1 -Enforce
pwsh -NoProfile -File .\tools\Invoke-BlackCatPythonL1.ps1
& "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe" -I -B .\.codex-temp\build-b2-phone-format-20260909.py --source-commit <完整已验证提交>
```

构建仅从精确干净提交导出白名单，固定依赖和资产哈希，拒绝已有输出根。本地候选在 `D:\AI_Workspace\_local_tests\blackcat-b2-phone-format-20260909`；不制作发布 ZIP，不更新远程清单。交付前要求源码 AST/JSON 校验及源码/EXE `--self-test --self-test-output <新报告路径>`。自测包含两种不同角色的 12 位电话成功及 16 位电话准确阻断。

完整回归、原始两表只读重放与输出核验记录见外层 `docs/validation/2026-09-09-file-paste-b2-phone-format.md`。

## 桌面与回退

候选 EXE 不直接双击，避免共享正式数据路径和单实例名称。可见桌面测试由来源任务协调，按已有授权使用官方 `Invoke-BlackCatDesktopL3.ps1 -GuiAuthorized`，运行期间保持源码与 Git 冻结。未完成正常退出的旧 L3 不记为通过；本地自测也不代表 B2 真实上传验收。

保留旧正式安装、旧测试包、原始两表、受保护业务数据及全部旧验证。代码回退点为 `41fd47a652b7d7343068136ab2ad159d1bf70561`，无需移动或删除正式软件；此次候选版本仍继承未发布的 5.0.5 元数据。
