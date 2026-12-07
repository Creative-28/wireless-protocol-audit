# 无线网络协议实现审计与闭环修复

输入自己的 Python 或 C/C++ 源码、RFC 纯文本文件、协议名称和要核查的章节。索引 Agent 筛选相关源码片段，检测 Agent 给出条款与行号证据，修复 Agent 生成候选补丁，经验库管理模块在回归验证通过后配对归档。

## 1. 检查输入

需要 Python 3.10 或更新版本。在项目目录执行。下面以工作区中的 lwIP DHCPv4 客户端源码为输入。也可以把源码路径换成自己的文件或需要检查的子目录：

```powershell
python -m protocol_audit index --source '.\inputs\lwip\dhcp.c' --rfc '.\inputs\rfc\rfc2131.txt' --section 4.4.5 --protocol DHCPv4
```

`index` 在本地生成 `source_index.json` 和 `submission.json`，并打印输出目录和读取的源码数量。源码和 RFC 文件使用 UTF-8。C/C++ 通过文件与行号分段，Python 同时索引可解析的函数。一次提交应聚焦一个协议实现子目录与一个 RFC 小节。

## 2. 模型审计和候选修复

模型服务需支持 [Chat Completions 的函数工具调用](https://developers.openai.com/api/docs/guides/function-calling)。通过环境变量配置服务及凭证：

```powershell
$env:OPENAI_BASE_URL = 'https://api.openai.com/v1'
$env:OPENAI_MODEL = '填写服务商提供的模型ID'
$env:OPENAI_API_KEY = [System.Net.NetworkCredential]::new('', (Read-Host 'API Key' -AsSecureString)).Password
```

运行审计。程序会将指定的 RFC 小节和选中的源码片段发送给配置的模型服务：

```powershell
python -m protocol_audit review --source '.\inputs\lwip\dhcp.c' --rfc '.\inputs\rfc\rfc2131.txt' --section 4.4.5 --protocol DHCPv4
```

每次运行写入 `results/project/reviews/` 下的独立目录。默认审阅 3 个相关源码片段，可用 `--windows` 调整。审计报告记录已审阅和索引的片段数量，结论对应审阅到的范围。

- `audit_report.json` 记录引用的 RFC 语句、文件、行号和模型判断。无法对齐原文或源码位置的发现标成证据不足。
- `repair_report.json` 记录候选方案和采用的经验。有可局部修改的发现时，输出 `candidate.patch` 和 `candidate/` 下的候选文件，状态为 `pending_verification`。可以在源码副本里审阅这个补丁。
- `agent_trace.json` 记录本次模型调用及结构化结果。

检索默认最多取 3 条经验。先按协议、章节、缺陷类型和 RFC 节正文指纹筛选，再结合历史回归反馈排序。只取摘要用于本次修复。可用 `--top-k` 调整数量。

## 3. 回归验证与入库

在原版本和应用候选补丁的源码副本上运行同一套现有项目测试，分别导出 JUnit XML。给出真正参与测试的候选源文件和要验证的测试 ID（JUnit 中的 `classname::name`）：

```powershell
python -m protocol_audit verify --run '<review打印的输出目录>' --tested-file '<测试时实际使用的候选源文件>' --baseline-junit '.\baseline.xml' --candidate-junit '.\candidate.xml' --target-test 'LeaseTests::timers_are_ordered'
```

程序核对候选文件指纹、目标用例从失败变为通过，以及原本通过的用例仍通过。结果写入 `verification_report.json`。通过后，审计报告、修复报告与验收证据配对归档到 SQLite。该入口验证提交的测试证据，项目自己的测试环境负责执行测试。

验证失败时，可把失败报告交回修复 Agent。新候选会写入独立目录，继续按同一组测试验证。

```powershell
python -m protocol_audit revise --run '<验证失败的审计输出目录>'
```

```powershell
python -m protocol_audit library --count
python -m protocol_audit library
```

可用 `--output <工作区>` 在子命令前指定报告和经验库位置。每次审计单独保存报告，同一工作区的审计和验证共用经验库。

开发回归测试：

```powershell
python -m unittest discover -s tests -v
```

## 输入材料来源

- `inputs/lwip/dhcp.c` 来自工作区收集的 lwIP 源码包，保留原文件头部的版权和使用条款。
- `inputs/rfc/rfc2131.txt` 为 RFC 2131 原文，供本地读取指定条款。[RFC 2131](https://www.rfc-editor.org/rfc/rfc2131)
