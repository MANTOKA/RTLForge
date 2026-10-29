# 05 · Memory与RAG

长期经验默认存于`memory_data/`，每类一个可续写SQLite文件，按条目检索而非读入整库。

| 类型 | 内容及使用 |
|---|---|
| DESIGN_PATTERN | 经功能验证的设计经验，供Generator |
| ERROR_PATTERN | 观测到的错误，供Debugger；不冒充成功修复 |
| REPAIR_STRATEGY | 有证据的修复策略，供Debugger；另存RepairAttempt情景记录 |
| PROJECT | 受控整理的适用规则，供Generator/Debugger |
| HUMAN_INTERVENTION | 人工介入来源与证据，EVIDENCE_ONLY，不在线检索 |

当前使用SQLite FTS5/BM25、类型/角色/模块族/状态过滤、同题隔离和证据门禁。
`off`不读写，`read_only`只检索，`read_write`按验证门禁追加。
任务工作记忆是checkpoint中的当前候选、诊断和调查记录，不等于长期经验库。

确定性离线consolidation已有入口；异步队列、语义聚类和项目PDF文档库未实现。
2026-10-29本地工作版本新增AMD托管文档RAG，经Streamable HTTP MCP检索；
它与本地FTS5经验库分开，不要求下载完整AMD向量库。本地RS记忆和人工来源不随公开仓库发布。
五类存储与检索已实现，不等于五类知识均能自动产生或收益已被实验证明。

Ross Skills和全部领域示例另建固定提交目录索引，Agent按需选取，不读整个仓库。
示例不是成功经验；故意有错的示例标为反例。通过既有验证门禁的候选记忆可附正向参考来源，
验证范围仅是该候选中的应用，不认证整个上游示例。见[Ross配置与证据](ROSS_KNOWLEDGE_ZH.md)。

正式对照需冻结Memory快照、题目顺序和数据可见性，见[评测](06-evaluation.md)。
更多文件迁移和检索说明见[分类Memory](TYPED_MEMORY_ZH.md)。
