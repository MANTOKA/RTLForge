# 静态评审 v2

更新：2026-11-04。本页描述本地工作版本；不回写 v0.3.0 和历史实验结果。

当前准入由接口、编码约束、工具硬错误和未审查的阻塞风险决定。静态分数是参考指标，
不能代替独立 TB、资源或时序验收。本轮实现规则更新，尚未证明成功率或成本收益。

## 相比 v1 的变化

| 项目 | v1 | v2 默认策略 |
|---|---|---|
| 75 分 | 工作流、复用、综合入口硬判断 | 保留参考线，所有入口读取统一准入结果 |
| 警告处理 | 逐条累加扣分 | 按规则、文件、行和消息去重；提示类最多扣 10，语义类最多扣 40 |
| 结构问题 | 多驱动 25、锁存 30，间接依赖总分 | `MULTIDRIVEN`、`LATCH` 单独阻塞，修复或逐条显式审查 |
| 合同信号 | 不区分用途 | 合同中的时钟、复位、握手控制未使用/未驱动，以及输出未驱动，单独阻塞 |
| 其他语义风险 | 只提供扣分 | 位宽、case、复位混用、组合反馈等保留风险证据，进入后续验证 |
| 集成来源 | 全部算到候选分数 | 冻结依赖不扣新顶层分数，依赖风险仍可阻塞全设计 |
| 候选排序 | 分数、编号 | 非提示风险数量、分数、编号；只在已准入候选中排序 |
| 修复进展 | 质量错误时依据分数是否上涨 | 阻塞项减少、静态阶段推进；功能失败看 mismatch；综合看同约束下违规量改善 |

配置唯一默认源为 `rtlforge/static_score_v2.json`，随 Python 包和 Docker 镜像分发。
`config/static_score_v1.json` 保留作历史规则，不再是默认配置。
`RTLFORGE_SCORE_CONFIG` 可显式选择其他配置；无效文件会报系统错误，不静默放宽。
自定义配置若使用 `threshold_mode: required`，数值门槛由评审服务统一执行。

提示类包含 UNUSED、DECLFILENAME、EOFNEWLINE、VARHIDDEN、BLKSEQ；UNUSED 涉及明确合同
控制信号时仍阻塞。未识别规则默认作为语义风险展示。结构类扣分不受提示/语义封顶影响。
这些类别和权重仍属于工程策略，尚未经过收益校准。

## 证据与审查

`static_evaluation.json` 和候选 metadata 的 scorecard 保存：

- `config_version`、`threshold_mode`、`static_quality_score` 和逐条扣分；
- `diagnostics`、`blocking_diagnostics`、`blocking_count`、`risk_count`、`advisory_count`；
- 每条诊断的 `diagnostic_id`、`scope`（top/dependency/unknown）、`blocking` 和 `reviewed`；
- `reviews` 及 `incomplete_checks`。工具原评分保存在 `results.eval_quality.tool_metrics`。

宿主评审服务从原始工具诊断按当前规则重算，不信任旧镜像给出的数字分数。
Docker runner 将输入诊断路径映射回实际宿主文件，避免用同名文件误判来源。
2026-10-31旧镜像的 Verilator 4.038 不支持 `LATCH` 类别；工具包装器先探测该能力，缺少时使用已有
Yosys 的 `proc` 结果识别锁存单元。Yosys 不支持某种语法或超时时，保留
`incomplete_checks: ["latch_structure"]`，不把未完成检查当作已证明无锁存。
诊断类别的工具定义见 [Verilator 官方说明](https://verilator.org/guide/latest/warnings.html#latch)。
2026-11-04已启用Verilator5.054和Yosys0.70+post/Slang，修复BM的检查覆盖缺口；
新旧镜像复查和限制见[工具链升级记录](EDA_TOOLCHAIN_ZH.md)。
接口/编译/工具错误仍为硬门槛；Verilator 明确不支持、而 Icarus 可编译的兼容性例外保留，
但报告会标明检查不完整，独立功能验证仍然必需。

显式审查是受信调用者写入任务 `metadata.static_reviews` 的逐条记录：

```json
{
  "diagnostic_id": "当前评审报告中的完整诊断ID",
  "code_hash": "当前候选的完整SHA256",
  "reviewer": "审查人",
  "reason": "该诊断在此实现中可接受的具体理由与依据"
}
```

只有诊断 ID、候选记录 hash、实际源码 hash 一致，且审查人和理由非空时才适用。
源码变化后重新评审；不能用审查豁免接口或编译错误。本轮未新增控制台交互式审查菜单。
诊断不能完整证明握手使用正确；内部别名、参数裁剪或未报告的问题仍需人工及独立测试确认。

历史任务不自动改分。历史拒绝结果需要重新静态检查；历史已准入且独立验证的模块可读取，
集成时仍对冻结源码及新顶层重新检查。旧 Web/批量的其他控制台功能差异保持原有边界；
其共享评审服务使用本策略，批量新报告记录完整策略配置。

## 修复与验收边界

质量修复以阻塞项减少或门槛阶段推进判断进展，分数变化继续记录但不独立触发回退。
缺少可比较证据时报告未知，不推断“没有进展”。功能修复仍按独立测试反馈的 mismatch 判断。
综合比较要求相同约束且两次综合都完成；资源超限量与负 WNS 都未恶化，至少一项改善，
才标记约束改善。不同约束、缺失指标不作可比较进展结论。

候选仍须重新通过实际功能验证和已启用的综合验收，才能完成任务。
顺序候选、优先修复、预算、TB 可见性和冻结依赖限制保持原有规则。
`summarize_scoring` 对 v2 记录应传入 `static_accepted`，防止把低于参考线误统计成拒绝；
未提供该字段时保留 v1 历史阈值统计方式。

本轮回放、测试及限制见 `work/static_score_v2_20261031/validation.md`。
该记录保留2026-10-31的工具状态；后续升级结果见上述2026-11-04工具链记录。
