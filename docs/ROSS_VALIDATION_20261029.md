# Ross接入验收记录 · 2026-10-29

适用：本地 `feat/ross-knowledge` 工作版本，Python 3.12、MCP SDK 1.30.0。
这不是v0.3.0发布成绩，也不是新一轮BM/基准有效性实验。
时间为Asia/Hong_Kong（UTC+08:00），开发顺序见[演进记录](CHANGE_HISTORY_ZH.md)。

| 检查 | 结果 | 范围 |
|---|---|---|
| 官方目录安装 | PASS | 固定提交dce0fb9；50 Skills、16具体示例+1总目录、1150文本资源 |
| 真实AMD在线检索 | PASS | 官方Streamable HTTP MCP；vivado_doc_search；服务自报0.12.1；返回UG901/UG949来源 |
| Ross单元回归 | 14 PASS | 目录/分页/hash、防越界、角色选择、预算、来源保留、示例分类与Memory门禁 |
| 本地完整回归，含真实Docker与本机MCP协议 | 413 PASS，75.45秒 | 包含本地未公开RS辅助测试；不能直接称为干净公开仓库测试数量 |
| Ruff及diff空白检查 | PASS | 当前Python源码与新增测试 |
| 公开源码副本wheel构建 | PASS | 新knowledge模块、PyYAML/MCP依赖进入包；排除私有RS辅助文件；仅本地构建未发布 |
| 在线参考→Agent输入→公开计数器 | COMPLETED，独立TB PASS | 5次参考调用、7次调查决策；真实AMD服务、官方目录和Docker；模型响应脚本化 |

最终回归报告：`work/ross_verified_20261029_03.xml`。
在线链路：`work/ross_online_acceptance_20261029_02/summary.json`，
任务 `task_7da7be651231`；其中knowledge目录保留每次参考调用及返回快照。
模型与RTL响应脚本化、Memory关闭，付费LLM调用为0；这里只验收连接和权限/数据流。

初次检查遇到沙箱回环网络权限限制，以及Docker引擎关闭；后续启动引擎并在允许本机通信的环境复测。
第一次额外在线计数器功能已通过，但验收断言发现参考裁剪丢失来源字段；修正后重新跑通上述链路，
并增加预算裁剪的来源/hash保留测试。保留早期记录，不把首次运行描述为全部成功。

本机配置已启用Ross与AMD在线检索，下次重新打开exe即可使用。
未新增HLS/嵌入式/硬件调试执行器，未证明RTL成功率/质量或RS性能收益，未同步Web/批量入口。
未发布GitHub新版本；数GB本地AMD知识库未下载。
