# Ross 文档检索、Skills 与 Design Examples

更新：2026-10-29（Asia/Hong_Kong）。适用：本地 `feat/ross-knowledge` 工作版本；
不属于已发布的 v0.3.0。此前版本只接入 Vivado 综合 MCP；本次增加以下参考能力。

## 本轮完成口径与主要作用

2026-10-29，本轮约定的在线RAG、全部领域Skills/示例目录、Agent按需读取、来源记录及验证已完成，
本机已启用。这里的“完成”不包含Ross所有技能的原生执行器或有效性消融。
直接工具执行主要体现在Vivado综合、约束和报告反馈；Planner/Generator也可以在综合前读取专家参考，
但还没有实验表明这些参考提高了RS/RiBM算法生成成功率。
AMD文档是器件与工具资料来源，不能替代RiBM数学定义、独立oracle或算法资料。

## 下载页与 GitHub 的区别

| 来源 | 内容 | 当前是否需要 |
|---|---|---|
| AMD 下载页的 Vivado MCP Server | 调用本机 Vivado 的程序 | 已有，继续复用 |
| AMD 下载页的 VSIX | 面向 VS Code 的扩展，打包客户端配置、技能等 | RTLForge 不依赖该扩展 |
| AMD 下载页数 GB 的本地 KB 包 | AMD 文档快照及 embedding 模型，用于自行部署检索服务 | 当前选择在线 KB，不下载 |
| Xilinx/ross-ai-assistant GitHub | 文档、Skills、设计示例、部署说明 | 按固定提交下载并建立本地目录索引 |
| AMD Doc Search 在线 MCP | AMD 托管的文档检索 | 当前使用；检索问题会发送给 AMD |

来源：[官方下载安装页](https://www.amd.com/en/support/downloads/ross-agentic-ai.html)、
[Ross 仓库](https://github.com/Xilinx/ross-ai-assistant)、
[本地 KB 部署说明](https://github.com/Xilinx/ross-ai-assistant/blob/main/docs/local-kb/README.md)。
GitHub 中的参考目录不等于完整 AMD 文档向量库；本地目录索引也不替代在线 RAG。
本次无需在官方设置页选择 Claude/Codex 等客户端，RTLForge 自己作为 MCP 客户端连接。

## 安装与启用

在项目根目录运行（需要 Git、Python 环境及网络）：

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[graph,llm,mcp]"
.\.venv\Scripts\python.exe -m rtlforge.knowledge install
.\.venv\Scripts\python.exe -m rtlforge.knowledge doctor --env-file .env
```

`install` 下载官方仓库的 `skills/`、`examples/`、`docs/`，固定提交
`dce0fb90611b144dd529490359b51cea5d0d5596`。本次目录包含 **50 个 Skills、17 个示例入口**，
17 个入口包含示例总目录页，具体案例为 16 个；索引 1,150 个文本资源，
包含 Vivado、HLS、Vitis 嵌入式、Vitis AI、硬件调试目录。
数量只对应这个提交，不能当作未来上游版本数量。程序不执行上游安装脚本。

源码默认在 `work/ross-ai-assistant/`，元数据/FTS5 索引在 `work/ross_catalog.sqlite`，
二者需同时保留。该 SQLite 是参考目录，不是五类长期 Memory，也不是本地 AMD 向量库。
安装器核对官方来源、提交及未修改状态；读取资源时再次核对 SHA256。

在线端点为 `https://ross.amd.com/mcp/doc-search`，使用 Streamable HTTP，
实际发现并调用 `vivado_doc_search`。2026-10-29 本机检查匿名访问成功，服务自报版本 0.12.1；
这不保证未来端点或认证政策不变。`doctor` 不调用付费模型，完整结果写到
`work/ross_doc_search_check.json`。需要认证时仅在本机 env 填 `RTLFORGE_AMD_DOC_TOKEN`，不要提交密钥。

关闭并重新打开 `RTLForge.exe`，菜单 **2 修改设置**：

1. Ross Skills/示例/文档检索选 `Y`。
2. 索引保留 `work/ross_catalog.sqlite`。
3. AMD 在线文档检索选 `Y`。

配置写入 `work/console_settings.json`，每次运行前继续显示并确认。
菜单 1、3、5 的真实 Agent 会使用新能力；菜单 4 不调用模型，不会自动进行文档调查。
启动器读取本机源码，不需仅因本次 Python 修改重新打包 exe。
新安装默认关闭，需主动启用；本机本轮验收后已启用。普通任务仍按原流程提供需求及可选独立 TB。

## Agent 如何使用

Planner 在形成合同时、Generator 在生成候选前、Debugger 在产生修复前，
依据当前需求、合同和裁剪后的诊断选择调查动作，信息充分时可直接选择 `none`。

| 动作 | 行为 |
|---|---|
| search_docs | 通过官方远程 MCP 查询一般 AMD 文档问题 |
| search_skills / load_skill | 先搜索名称/描述，再加载相关 SKILL.md |
| search_examples / read_example | 查找并阅读示例说明，保留分类和来源 |
| read_resource | 分页读取已选 Skill/示例目录内、已索引且 hash 一致的文本 |
| none | 结束调查，继续原规划/生成/修复 |

每次角色调查最多 6 次决策、返回上下文最多约 24K 字符，单资源最多约 16K 字符；
整个任务共用 18 次决策预算（包括 `none`，追加修复也共享）。不会无限翻阅参考或扩大修复预算。
这些决策调用使用当前配置的模型，会增加 token 和耗时；正式对照要把它们计入成本。
在线问题限 512 字符，拦截多行代码、常见私有路径与密钥格式；仍应避免把敏感信息写入查询问题。
MCP 查询发送查询参数，不上传任务目录或 RTL 文件。

Skill 是外部工程方法，加载它不会授予其 `allowed-tools` 中列出的 Bash/Write 等能力。
Agent 只能结合现有 Docker EDA、受控 Vivado 综合/报告接口采用其中方法；
本次没有新增原生 HLS、Vitis 嵌入式、板级调试执行器，也没有完整执行全部官方 Skill 流程。
例如加载 `vivado-simulate-rtl` 不会把现有 Icarus 验证器自动切换为 XSim。
版本不适用、需要额外工具或未知工程语义时，不能靠参考内容覆盖用户合同。

## 示例与 Memory 的关系

示例先作为外部未验证参考，不批量写入 `DESIGN_PATTERN.sqlite`。
`rtl-lint` 和 `timing-methodology-checks` 的 multi-violation 示例故意含错，标为诊断反例。
其余示例的“未验证”也不表示可直接复制：仍需检查依赖、许可证、版本与适用条件。

只有本项目候选满足既有设计记忆验证门禁且 Memory 可写时，才给该候选的设计经验附上
已读取的正向参考来源、提交和 hash；验证范围仅为“该候选中的应用”。
不把整个上游示例升级为已验证设计，不自动生成修复成功经验或项目规则。

## 证据与故障

任务目录中新增 `knowledge/decisions.json` 和 `knowledge/call_NNN.json`，保存角色、候选、
动作、请求、返回内容、来源版本/hash、UTC 时间和分页位置。任务 context 同时保留索引快照与调查记录。
原有 `model_calls.jsonl` 记录这些模型请求的成本遥测，独立 TB 仍不提供给这些 Agent。

目录不存在时先执行 `install`；资源被修改时拒绝读取，需明确重新安装/建立索引。
文档检索失败返回不可用状态，Agent 可结束调查；不能用“文档暂不可用”替代 RTL 验证结果。
在线文档可能同时返回 2023.1、2025.1 和 current 链接，采用前要核对实际工具版本。
在线服务内容不受本地 Git 提交固定，复现实验必须保留返回快照和 hash。

当前只实现 AMD 托管文档 RAG；任意项目 PDF 导入、自己的向量库、波形摘要、
以及 Ross 接入是否提高 RTL 成功率的受控消融尚未完成。Web/批量入口未在本次同步。
逐步开发与验证范围见[演进记录](CHANGE_HISTORY_ZH.md)。
