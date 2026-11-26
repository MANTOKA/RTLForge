# 交互式 PowerShell 运行窗口

更新：2026-10-28，0.3.0。首次安装见[快速开始](02-getting-started.md)，
源码仓库不提交exe，执行`tools/build-console.ps1`可在Windows本机构建。
菜单5为通用模块集成，公开示例位于`examples/integration/`。
菜单6为Human v2 / RTLLM 2.1选题批量测试，使用当前LangGraph流程和简洁阶段显示；
选题、综合约束、用量统计及结果文件见[批量测试指南](BATCH_TESTING_ZH.md)。
本版本完成范围及未完成目标见[验收矩阵](STATUS_ZH.md)。

Vivado MCP 综合设置、菜单 4 的已有候选综合，以及综合修复闭环见
[Vivado MCP 接入说明](VIVADO_MCP_ZH.md)。

在项目根目录双击 `RTLForge.exe`。exe 会打开 PowerShell 并调用
`.venv/Scripts/python.exe -m rtlforge.console`，无需输入 demo 命令。
exe、`launch-console.ps1`、项目源码和 `.venv` 必须保留在一起；本机需安装并启动 Docker。
它是本机启动器，不包含 Python、Docker 或 EDA 镜像。

1. 选择“输入需求并运行”，输入 txt 路径，或者输入多行需求后单独输入 `/run`。
2. 输入 TB 文件路径，或留空。提供文件时只使用该 TB，跳过 TB Agent；
   留空时只使用 TB Agent。TB 顶层需符合现有 Icarus 验证接口（通常为 `tb`）。
3. 每次运行前确认配置；输入 E 修改 candidates、max_repairs、memory_mode、env_file、镜像。
   配置保存在 `work/console_settings.json`，不保存密钥正文。明确选择的 env 文件覆盖同名进程变量。
4. 开始后逐阶段显示结果和文件位置；需要澄清时在原窗口回答。
   `/pause` 保留任务暂停状态及证据；菜单 3 可以从已有候选创建续跑分支，
   不等同于恢复到原 LangGraph 节点。

默认候选上限 2、修复上限 3、Memory read_write。模型调用会消耗配置服务的额度。
独立初稿静态失败时可以按候选上限再生成；进入修复链后，修复版编译/lint 失败
优先继续 Debugger。修复无进展时回滚后使用剩余修复预算；修复预算耗尽则以
`BUDGET_EXHAUSTED` 结束，不再生成独立候选。基础设施错误仍单独终止，不计作 RTL 修复失败。
第一次运行前可在设置中指定实际存在的私有 env 文件，例如 `.env.ds`。
2026-10-29工作版本增加[完整env配置](CONFIGURATION_ZH.md)：选中env的非空值优先于窗口保存值，
确认界面展示最终任务/执行器配置及四角色模型参数。角色项留空继承全局，env修改对下一次运行生效。

证据位于 `runs/console/<时间>/<task_id>/`：`input.txt`、`spec_ir.json`、
`task_tree.json`、`context.json`、`events.json`、`model_calls.jsonl`、候选 RTL、
静态检查和仿真证据。TB Agent 路径另有 `generated_tb.sv`；用户 TB 在运行根目录保存快照。
模型调用记录为现有脱敏遥测，不包含完整提示词或思维链。

## 2026-10-30：显示与成本汇总

菜单2新增“任务输出目录”，默认`runs/console`；也可在选中env配置`RTLFORGE_OUTPUT_DIR`。
每次运行继续建立`输出根目录/时间/task_id/`，不会覆盖旧任务。运行前展示实际根目录，开始后展示任务目录。
菜单1/3/5均使用该目录；菜单4使用其下的`synthesis/时间/task_id/`。
续跑/模块选择会查找当前配置目录和原默认console目录；其他历史目录仍可直接输入路径。
env非空值优先；希望通过窗口修改时，将env的OUTPUT_DIR留空。

Vivado MCP Server/Vivado可执行路径继续由env配置，不再在设置流程逐次询问；
确认界面隐藏这两个路径与AMD Doc Search URL。完整运行设置保存在run_config.json。
Ross目录详情另存运行根目录的knowledge_config.json，不在屏幕打印整张目录/hash。

屏幕上的TASK_CREATED只显示原始TXT路径；直接粘贴文本时显示该任务input.txt快照路径。
完整需求仍保留在input.txt/context/events/SQLite中。澄清答复只显示已记录提示，不重复输出问题与回答。
SpecIR、TaskTree、约束和其他证据按实际内容变化显示，忽略仅修改时间或JSON排版的变化。
不重复打印空阶段的输出文件列表；实际阶段转换、候选生成、失败与路由仍可见。

每个候选显示静态验收分数、门槛、扣分和未通过原因。
工具执行PASS不等于通过静态准入。当前 v2 按阻塞风险判定，75分为参考线；
低分本身不触发重新生成，多驱动等阻塞风险即使分数达到75也需修复或审查。
详见[静态评审 v2](STATIC_QUALITY_V2_ZH.md)。
该显示调整不改变路由、修复预算、门禁或验证结果。

原有model_calls.jsonl已记录各次角色/模型、输入/输出/缓存token、latency_ms、失败和用量缺失状态；
新增调用记录也包含stage。现在屏幕显示本段模型调用耗时/token及结束时累计、各角色汇总。
任务目录新增cost_summary.json：总经过时间、程序执行时间、用户输入等待时间、graph_steps及model_usage。
程序执行时间累计run_task/resume等调用，graph_steps记录入口/出口阶段，不冒充单节点独占时长；
总经过时间还包含等待、报告写入等开销。续跑只统计当前会话，历史追加预算成本应另行合并。
未上报token标为未知或部分报告，不按0计算；没有模型调用时为0。
缓存输入是输入token子集，不额外加到输入总量。包括失败/截断重试的已报告用量，不估算未配置的货币费用。
菜单4也输出执行耗时及0次模型调用。完整原始事件/诊断保持可查，屏幕过滤不删除证据。

本轮验收：本地439项回归通过，包含真实Docker及本机MCP协议；另用公开计数器在自定义目录完成独立TB验收。
测试模型响应脚本化，未调用付费LLM、未重跑RiBM。示例窗口日志在本机
`work/console_display_smoke_20261030/console.log`；源码修改后需重新打开旧exe窗口加载本轮代码，无需重打包启动器。

2026-10-29本地工作版本新增可选Ross知识能力：先运行
`python -m rtlforge.knowledge install`，再在菜单2启用Ross和AMD在线文档检索。
Planner/Generator/Debugger可按需查询文档、加载Skills及示例；任务目录新增knowledge调用证据。
首次安装、全部领域目录与执行限制见[Ross指南](ROSS_KNOWLEDGE_ZH.md)。

Planner 合同允许已声明握手的 request、acknowledge 和 data_signals 使用握手时序参考，
例如 start/done 不必伪装成数据信号。无关联的信号仍不能使用该参考。
若返回的结构化合同校验失败，程序保存拒绝原因和原始结构化 Plan，并允许 Planner
依据原需求自动纠正一次；不自动补造未知时序，也不消耗 RTL 修复预算。
控制台证据目录中的 `planner_validation_failures.json` 记录这些拒绝输出。
第二次仍不合法时，以 `PLANNER_OUTPUT_ERROR` 终止，不进入 TB/RTL 生成。

只通过生成 TB 时显示“生成测试通过，未经独立验证”，保留底层人工复核状态，
不会自动作出人工确认。用户 TB 通过只表示通过该测试，不代表测试覆盖全部行为。

重新构建启动器：在 PowerShell 执行 `./tools/build-console.ps1`。
构建使用 Windows 自带 .NET Framework C# 编译器，不需要安装打包工具。

## 从已有失败候选续跑

选择菜单 **3**，选择最近的任务编号，也可输入任务目录、`context.json` 或候选 RTL 路径。
选择 `cand_repair_01` 等完整候选，Enter 复用原任务提供的 TB；没有独立 TB 时复用历史 Agent TB。
确认本轮新增修复预算（0–3，通常选 3）及模型配置后开始。可以在预算耗尽后再次续跑。

续跑从候选重新静态检查/仿真开始，不重新调用 Planner、Generator 或 TB Agent。
每轮是一个新的任务与检查点分支，导入候选名为 `cand_seed_01`，避免覆盖本轮
`cand_repair_01`。`context.json` 的 `metadata.continuation` 保存原任务、原候选、
源文件 hash、旧预算及本轮预算；原文件不修改。后续比较必须计入各轮累计成本，
不能把人工追加预算后的成功当成原预算内成功。

## 复用已有模块生成顶层（通用集成）

菜单 **5** 接收新顶层需求、独立 TB 路径，以及已有模块清单 JSON；清单留空时逐个选择
最近任务编号或任务目录/context.json/候选 RTL 路径，再选择候选 ID。
此入口不限译码器；任意任务都可组合不同模块。每个候选需合同完整、通过静态准入、
对应的独立TB通过。程序展示每个模块的 SpecIR、TaskTree、来源和 SHA256 后再确认运行。

清单格式如下，source_context 相对清单所在目录解析，也可使用绝对路径：

```json
{"modules": [{"source_context": "../console/<run>/<task>/context.json",
              "candidate_id": "cand_01"}]}
```

Planner/Generator/Debugger 接收冻结模块的合同与任务树，不能读取独立 TB/oracle。
Planner 只规划新顶层，Generator 只生成顶层文件；已有模块在新任务的 dependencies/ 下保存
快照与 hash。静态检查拒绝遗漏实例或重定义子模块；仿真和 MCP 综合读入所有源码。
Debugger 只修复顶层。菜单3续跑和菜单4重新综合均继承冻结依赖，历史源码不修改。
若选中的候选本身已集成子模块，也会复制其完整冻结依赖；只要求新顶层直接实例化
本次选择的模块。共享同名同 hash 依赖合并，不同实现的同名依赖拒绝合并。
若必须修复子模块，应单独修复验证后，再选新的模块候选发起集成。

本机完整BM案例输入在忽略发布的 `runs/rs-decoder/`；
公开可操作示例见[通用集成指南](02-getting-started.md#通用模块集成示例)。

## 单次输出截断

默认 32768 token。菜单2输入数字后明确覆盖所有角色的输出上限，保存后下次启动仍有效；
输入`env`取消覆盖，恢复配置文件的全局及角色独立上限，Enter保留当前选择。
确认界面显示上限来源与各角色生效值。此规则于2026-10-30修正，此前菜单数字会被env覆盖。
设置修改仅影响后续新运行，不热更新已经启动的模型客户端。
Responses（含流式）明确返回 `max_output_tokens` 或 Chat Completions 返回 `length` 时，
窗口保存 `output_limit/attempt_NNN/partial_response.txt` 和决策记录，并询问是否提高上限。
Enter 将当前上限翻倍，也可输入更大的正整数；N 停止。重试会重新生成当前步骤的
完整 JSON，不拼接不完整 RTL，不重新执行已经完成的 Agent 阶段，不额外扣修复次数。
每次请求分别记录模型调用及 token 遥测；上限提高只对当前运行生效。
服务端可能拒绝超过模型/中转硬上限的请求；省略上限不代表无限生成。

## 2026-10-30：检索调查与闭环观察

在Planner、Generator及Debugger实际执行Ross调查时，窗口实时显示角色、参考动作开始/结束、
受控查询摘要、命中条数、前几个条目ID或来源链接及耗时；正文保留在knowledge/call_NNN.json。
没有选择工具时明确显示未调用；返回0条、服务不可用、请求被拒绝分别显示，不冒充检索成功。
Ross关闭时显示关闭提示。检索仍由Agent按需选择，并不强制每次请求全部来源。
Generator生成前另显示DESIGN_PATTERN Memory检索的启用状态、命中数量/ID及耗时；
Debugger相关经验检索也留下同类事件。未显示完整记忆内容，不输出隐藏TB、向量或模型思维链。

窗口还显示候选来源、独立候选/修复使用量，以及Docker EDA和Vivado MCP综合的开始/结束及耗时。
静态门槛、扣分、候选切换原因、澄清等待、实际模型成本和最终证据目录继续保留。
exe调用本地Python源码，关闭旧窗口后重新打开即可使用新显示，无需更换启动器。

Debugger选择动作时，JSON Schema的enum与当前allowed_actions一致。
无效动作先拒绝执行、记录EVENT_DEBUG_ACTION_REJECTED，并把原因反馈给模型；
单次决策最多初选加2次重选。连续无效且仍允许repair时回退到受权限校验的repair；
否则按策略失败。无效选择不扣RTL修复次数，模型调用成本照常记录；总调查与修复预算仍有效。

新EDA镜像通过只读VPI探针记录仿真时间、限定名称的控制信号与可识别TB计数器，
约每5秒采样并在结束/超时时记录。结果在simulate.json的metrics.simulation_progress中，
屏幕显示摘要，Debugger收到控制进度摘要；不修改RTL或TB，也不读取消息/期望值数组。
RS BM/RiBM的既有TB可标识已完成帧数；其他TB没有匹配计数器时显示未知，不能猜测帧数。
未知层级或被优化掉的信号也只能显示未知。

- SIMULATION_TIME_ADVANCING：超时前仿真时间仍推进；还需查看帧和状态，不能直接算成功。
- NO_SIMULATION_TIME_ADVANCE：两次有效采样时间未推进，可能为零时间事件循环或阻塞计算，不能仅凭此定论。
- TESTBENCH_CYCLE_LIMIT_REACHED：失败诊断报告的周期数触及TB可识别的字面周期界限。
- PROBE_UNRESPONSIVE/INSUFFICIENT_EVIDENCE/PROBE_UNAVAILABLE：观测不足，不能当成RTL根因。

默认vvp墙钟预算仍60秒；RTLFORGE_SIMULATION_TIMEOUT_SECONDS可显式调整。
外层RTLFORGE_EDA_TIMEOUT_SECONDS必须更大，并留出编译、容器启动及采样收尾时间。
探针暂停会增加少量墙钟开销，记录probe_overhead_ms，不推进仿真时间。
旧镜像需重建才具有探针；仅更新exe或源码不会更新镜像内工具。

本次只读重放历史cand_02，60秒完成80帧、仿真时间8216026ns，当前帧6097周期、
TB界限32768；采样开销114ms，源码/TB哈希未变。证据更支持整批执行慢，
尚未证明160帧全部通过。可先显式使用vvp 180秒/外层240秒复验，需记录预算变化，不能记为原60秒通过。
本机证据：work/simulation_progress_replay_20261030_02/summary.json。

## 2026-10-30：综合结果逐行展示

窗口的综合事件与最终汇总共用一份逐行文本：综合验收、候选、顶层、器件、时钟、OOC模式、
XDC及约束覆盖、LUT/FF/BRAM/DSP、资源上限/验收、时序验收、WNS、综合工具耗时及主要报告路径。
使用固定标签的一项一行布局，不使用按窗口宽度排版的表格；长文件路径可自然折行。
相同结果只展示一次，覆盖普通生成、续跑与菜单4综合已有候选。
未报告的资源/时间显示未报告或未记录，不补0；失败保留类别与最多三条简短诊断。

本轮只整理综合相关的exe屏幕输出，其他阶段不扩展修改。
完整关键路径、原始JSON、SHA256及MCP细节继续保存在runs的任务目录内，格式与内容不因显示调整而改写。
屏幕不再展开EVENT_SYNTHESIS_CHECKED的整段JSON，也不逐项列出综合目录里的内部中间JSON。
综合耗时取本次工具结束通知；历史结果没有该通知时显示未记录，不用整个任务时间代替。
