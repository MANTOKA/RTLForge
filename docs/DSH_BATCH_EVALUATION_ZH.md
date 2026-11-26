# Human v2 和 RTLLM 2.1 的 Agent × 模型对照

第一轮只测功能，关闭 Vivado。四组是 RTLForge × Flash、RTLForge × Pro、
DeepSeek Harness × Flash、DeepSeek Harness × Pro。两套测试集在四组中都跑。
同一模型列固定模型后端、实际模型 ID、推理档和接口协议；模型不同是列间唯一计划变更。
固定题面、题号、输入哈希、预检集合、工具镜像和超时。关闭跨题 Memory、外部查题和人工答复。

## 启动 Harness

Windows PowerShell 下从单题空工作目录运行；`DSH_HOME` 指向独立的实验配置目录。
官方 headless 使用进程环境中的 `DEEPSEEK_API_KEY`，不用桌面登录。保存下面的补丁为
`model.yml`，Flash 组将模型名换成 `deepseek-flash`：

```yaml
- id: llm-pi-ai
  config:
    providers:
      deepseek-responses:
        api: openai-responses
        baseURL: https://api.deepseek.com
        apiKeyEnv: DEEPSEEK_API_KEY
        models:
          - id: deepseek-v4-pro
- id: agent-default-model
  config:
    provider: deepseek-responses
    model: deepseek-v4-pro
```

```powershell
npx.cmd --yes --package=@deepseek-ai/dsh@0.2.2-rc.1 dsh --profile headless --help
npx.cmd --yes --package=@deepseek-ai/dsh@0.2.2-rc.1 dsh --profile headless --patch $modelPatch --dump-config
Get-Content -Raw -Encoding utf8 -LiteralPath spec.txt |
  npx.cmd --yes --package=@deepseek-ai/dsh@0.2.2-rc.1 dsh --profile headless --patch $modelPatch --permission-mode workspace-write --approval-policy never --json - > dsh-events.jsonl
```

`$modelPatch` 是补丁的绝对路径；实际任务要包含输出协议和可用检查工具的说明。
上面只启动一题，并未安装 EDA 适配。进程退出 0 只代表本次 Agent 任务完成；
功能是否通过由外部评分器决定。两题之间不开启会话续跑，同题需要分步反馈时才可复用会话。

此补丁绕开原生 Messages 路由。RTLForge 对照组使用
`OPENAI_BASE_URL=https://api.deepseek.com` 和 `RTLFORGE_API_STYLE=responses`，
并核对各角色没有不同的端点/接口覆盖。两边先验证实际模型和推理档，再跑全量。
参考 [DSH provider 配置](https://github.com/deepseek-ai/deepseek-harness/blob/master/docs/user/guide/providers.md)。

## 批量器与评分器

1. Python 外层批量器复用 RTLForge 的两套加载器和参考预检，冻结评测清单及可评集合。
   每次只把当前题的需求和共同输出规则给 Agent（Human v2 顶层 `TopModule`；
   RTLLM 顶层取题面）。每题每模型、每 Agent 有独立工作目录。
2. 给 DSH 一个窄的 EDA 工具（例如通过 headless MCP 接入 `check_rtl(rtl_text)`）。
   工具只接收候选 RTL，固定当前题和顶层，调用宿主评分器；不能读取题库、接受自定义命令、
   TB、模块名或任意路径。Agent 进程不挂载题库、历史 runs、宿主 EDA 日志及 Docker socket；
   单纯改变工作目录不是隔离。禁用网络查题和额外 MCP 工具，验证题库无法读取后再开始。
3. 共同评分器复用同一 Docker EDA 和 golden 仿真服务，使用相同接口、静态政策和超时。
   Human v2 仿真用提交的 DUT、原 golden TB 和官方 RefModule；RTLLM 仿真只用
   提交的 DUT 和原 golden TB，verified RTL 的顶层适配仅用于预检。
   内部静态评分依赖各组自己的 Planner 合同，不能直接比较；共同评分要基于题面冻结
   接口，使用同样的 lint/compile 规则，质量分与功能通过分列。若先不做题面接口清单，
   使用共同的 lint/compile/golden 仿真评分，保留内部静态门槛为各系统自身机制。
4. 两组都可拿到同等级脱敏诊断并修复。真正计数的是不同的 RTL 提交和检查次数，不是
   DSH 进程启动次数。冻结最终文件和哈希后独立复测，不将最终评分反馈给 Agent。
5. 保存首候选和最终结果、EDA 调用及修复数、用量日志、分阶段耗时及失败类别。
   区分运行错误、预算到限、无交付和功能不通过。缓存 token 口径统一，缺测标为未知。

建议先用两套数据各 2–3 道，四组均跑。验证至少一个错误候选能收到诊断并再次提交，
以及同份 RTL 在两组的共同评分完全一致。然后再放大到每组 206 道题单；已知参考预检
跳过的题留在清单中单独报告。设定双方能实际执行的逐题时间、验证次数和模型调用/token
预算并记录触顶；单次回复 token 上限不是逐题预算。
逐题配对比较同一模型下的两个 Agent、同一 Agent 下的两个模型，并分数据集报告。

## 现有 DSH 批量基线

从 RTLForge 根目录运行：

```powershell
.\.venv\Scripts\python.exe -m rtlforge.benchmarks.dsh_rtllm --dsh 'D:/DeepSeekHarness/resources/runtime/cli/bin/dsh.cmd' --cases all
.\.venv\Scripts\python.exe -m rtlforge.benchmarks.dsh_rtllm --dsh 'D:/DeepSeekHarness/resources/runtime/cli/bin/dsh.cmd' --dataset human-v2 --cases all
```

可以先用 `--cases 1 --attempts 1` 验证接线。脚本默认用 `deepseek-flash`，
优先读进程的 `DEEPSEEK_API_KEY`，也可从指向 DeepSeek 官方地址的 `.env.ds` 读取凭证；
不写入凭证或改动桌面设置。默认运行 RTLLM 2.1，报告置于 `runs/rtllm-2.1/ds/batch/`；
Human v2 报告置于 `runs/human-v2/ds/batch/`，以 `TopModule` 为候选顶层，并在独立仿真中加载官方 `RefModule`。
每题先跑参考预检；通过才调用 DSH。失败的候选由外层脚本返回脱敏诊断并续接同题会话，
默认最多四轮交付。批量通过独立 headless 配置直连 DeepSeek 官方 Responses，桌面模型选择
不会影响批量配置。默认不设置外层 DSH 进程的单轮超时，可按需传 `--timeout 秒数`；
Docker EDA 与仿真仍保留各自超时。Docker 对候选运行 lint、compile 和原 golden TB 的仿真。

这是一条可运行的 DSH 系统基线。RTLForge menu 6 仍运行自己的 Agent；
此脚本还没有提供两组共同的最终评分入口或跨系统硬预算。对照时注明静态门槛和预算差异。
