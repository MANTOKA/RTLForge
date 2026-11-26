# env配置与四角色模型

更新：2026-10-29；适用本地工作版本，尚未发布为新GitHub版本。
新参数主要适用于 `RTLForge.exe` / `python -m rtlforge.console` 的菜单1/3/4/5。
旧Web/批量入口仍使用原有配置路径，没有同步本次角色/执行器配置。

## 文件和优先级

`.env.example` 是带中文说明的完整模板，不自动加载。窗口菜单2选中的 `env_file`
才是当前配置文件，例如 `.env.ds`。一个运行只读取该选中文件，不把其他模型profile混入。
相对路径在控制台中按项目根目录解析；Windows路径建议用正斜杠，含特殊字符可加引号。
私有env受Git忽略，不要复制密钥到公开示例、聊天或Issue。

运行设置优先级：**选中env非空值 > 进程环境非空值 > 窗口保存值 > 代码默认值**。
角色模型设置在此基础上：**该角色非空覆盖 > 全局模型设置 > Provider默认值**。
角色项留空默认相同；数值0不等于留空。布尔值只接受true/false或1/0。
其他设置的菜单保存值作为后备，需直接编辑env中的对应非空值。
2026-10-30修正单次输出上限的例外：菜单2明确输入数字时，作为所有角色的显式覆盖，
优先于全局及角色env上限；输入`env`取消覆盖并恢复各角色env配置。
覆盖值单独保存为`output_limit_override`，不把确认界面解析出的env值误认为用户覆盖。
确认界面标明来源，实际请求与run_config.json的roles均使用同一解析结果；env文件不改写。
文件修改在下一次确认/运行时重新读取，已开始的任务不会动态更换模型或预算。

窗口每次运行前显示实际执行配置及四个角色的模型/参数；模型密钥不显示。
`run_config.json`保存最终任务参数和`roles`摘要，接口只记录hostname，不保存API_KEY或URL认证/query。
角色模型调用和Ross调查计入原有`model_calls.jsonl`成本；不能只比较最后一次成功调用。

## 四个角色怎么改

默认只填写全局API_KEY、BASE_URL、MODEL和采样参数，四个角色全部继承。
例如只给Generator换模型、提高温度和单次输出上限：

```dotenv
RTLFORGE_GENERATOR_MODEL=your-rtl-model
RTLFORGE_GENERATOR_TEMPERATURE=0.2
RTLFORGE_GENERATOR_MAX_OUTPUT_TOKENS=65536
```

前缀为 `RTLFORGE_PLANNER_`、`RTLFORGE_GENERATOR_`、`RTLFORGE_TESTBENCH_`、`RTLFORGE_DEBUGGER_`。
每个角色均可覆盖MODEL、API_KEY、BASE_URL、API_STYLE、TEMPERATURE、TOP_P、SEED、
MAX_OUTPUT_TOKENS、REQUEST_TIMEOUT_SECONDS、MAX_RETRIES、REASONING_EFFORT、RESPONSES_STREAM。
更换服务端点时同时配置对应密钥。提供独立TB时不会调用TB Agent；配置它不代表一定发生调用。
Planner/Generator/Debugger的Ross调查使用各自模型，不额外隐藏一套检索决策模型。

四个角色分别维护客户端和临时输出预算。截断时提高Generator上限只影响该角色的当前运行，
不会修改其他角色或env文件；证据位于`output_limit/<角色>/attempt_NNN/`。
单次上限仍受服务端支持范围约束，不表示可以无限生成。
temperature/top_p/reasoning等参数能否接受由端点决定；当前reasoning只在Responses路径发送。
seed目前只向已识别的DashScope Qwen Chat请求发送，其他请求仅记录，不能承诺完全可重复。
流式参数从选中env读取，不再只能通过进程环境启用；当前Chat路径没有新增流式支持。

## 运行参数

| 分组 | 可配置内容 | 现有边界 |
|---|---|---|
| 任务 | CANDIDATES、MAX_REPAIRS | 候选1..3、修复0..3；续跑固定一个种子，可追加修复预算 |
| 输出 | OUTPUT_DIR | 默认runs/console；窗口展示并可修改；env非空优先，每次建立独立时间/task目录 |
| Memory | MEMORY_MODE、MEMORY_PATH | off/read_only/read_write；目录使用五类库，.sqlite路径兼容旧单库 |
| EDA | DOCKER_IMAGE、DOCKER_BIN、EDA_TIMEOUT_SECONDS | 宿主超时不改变TB周期约束；Docker权限和资源隔离保留 |
| Vivado | SYNTHESIS_ENABLED、VIVADO_MCP_SERVER、VIVADO_PATH、VIVADO_TIMEOUT_SECONDS | 官方MCP、本机许可证、OOC，不包含布局布线 |
| 综合约束 | SYNTHESIS_PART/CLOCK_PORT/CLOCK_PERIOD_NS/XDC_PATH/REQUIRE_TIMING/MAX_LUT/MAX_FF/MAX_BRAM/MAX_DSP | top取确认合同；未知需求语义仍需澄清；空白保留后备值 |
| Ross | ROSS_ENABLED/CATALOG/CALLS_PER_ROLE/CALLS_PER_TASK | 读取固定参考目录，不授予Skill声明的额外执行权限 |
| AMD检索 | AMD_DOC_SEARCH_ENABLED/URL/TOKEN/TIMEOUT_SECONDS/TOP_K/ALPHA | 官方或允许的本机端点；短文档查询；top_k/alpha仅在服务schema支持时发送 |

变量均带`RTLFORGE_`前缀，模型连接的全局密钥和端点保留`OPENAI_API_KEY`、`OPENAI_BASE_URL`。
完整允许值、默认值及示例在[模板](../.env.example)。无效类型或超范围值会在任务调用前拒绝。
综合资源的0表示必须不用该资源，空白不会清除窗口已经保存的限制；需要取消时先在窗口把资源JSON改为{}。
`SYNTHESIS_ENABLED=false`优先于窗口启用状态，包括菜单4；执行已有候选综合前请把该项设为true。

AMD诊断命令也读取同一套URL、超时和检索参数：

```powershell
.\.venv\Scripts\python.exe -m rtlforge.knowledge doctor --env-file .env.ds
```

`install`的数据库输出仍由命令行`--database`指定；自定义ROSS_CATALOG时要使其与安装输出一致。
本项目没有Redis/Qdrant/本地embedding等现成实现，不照抄其他项目的变量；任意新增名称不会自动产生功能。
这次没有改变合同/独立TB隔离、静态75分门禁或功能验证规则。

## 本轮验证与本机文件

2026-10-29：定向58项检查通过后，本地完整回归 **431通过，104.71秒**，包括真实Docker EDA与本机MCP协议；
Ruff及diff空白检查通过。测试验证了env优先级、四角色实际请求参数、截断隔离、执行器传参及密钥脱敏。
模型调用使用测试替身，没有消耗真实LLM额度，没有产生新的RiBM实现或综合结果。
报告在本机 `work/env_full_20261029_01.xml`，该数量包含本机未公开RS辅助测试，不是新的公开CI成绩。

本机当前选中的`.env.ds`已追加85个缺少的配置项，四角色覆盖项留空继承；新增运行项填入原生效值。
原有密钥、端点、模型及全部已有变量未改，实际模型/运行参数保持一致；备份在忽略提交的`work/env_backups/`。
核对摘要在`work/env_profile_enrichment_20261029.json`，不含密钥。
可直接编辑`.env.ds`，下次确认时生效；其他profile需要自行参照模板补充。
源码保存在本地工作分支，尚未发布新的GitHub版本。

2026-10-30新增OUTPUT_DIR及控制台成本/事件显示策略，详见[控制台显示说明](CONSOLE_ZH.md#2026-10-30显示与成本汇总)。
内部Vivado路径与AMD检索URL仍是有效配置，只隐藏屏幕显示。

仿真进程墙钟预算新增`RTLFORGE_SIMULATION_TIMEOUT_SECONDS=60`；
它不同于外层Docker请求的`RTLFORGE_EDA_TIMEOUT_SECONDS`（默认120秒）。
外层需大于内层，并留编译/启动/采样收尾余量；例如显式复验慢速批量TB时可配置180/240秒。
增加墙钟预算不会修改TB周期界限，续跑仍需单独确认本轮修复预算。
有关只读进度证据和检索过程显示见[控制台说明](CONSOLE_ZH.md#2026-10-30检索调查与闭环观察)。
