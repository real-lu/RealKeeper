# RealKeeper 优化记录

> 迭代过程实录：每次优化的问题、方案、验证数据和踩坑。
> 最近的在最上面。

---

## 2026-12-30 · Qdrant / MySQL 历史残留清理

### 变更

1. 清理代码注释中的 ChromaDB 描述，Skill 知识源说明统一为 Qdrant collection。
2. 删除旧的 ChromaDB 评测脚本 `backend/app/tests/eval_rag.py`，保留 `eval_rag_full.py` 作为当前 51 题评测入口。
3. 删除本地旧的 `data/chroma`、`aura.db`、`realkeeper.db` 和测试生成的 `test_realkeeper.db`。
4. `.env.example`、`backend/.env.example`、`README.zh.md` 的默认数据库统一为 MySQL：

   ```text
   mysql+pymysql://realkeeper:realkeeper123@localhost:3306/realkeeper?charset=utf8mb4
   ```

   本地共享服务的 `.env` 仍可按环境覆盖为 13306。
5. 移除示例配置中的 `CHROMA_DIR`，补齐 `QDRANT_URL`。
6. 项目指南和切分文档同步当前 embedding 为 `bge-large-zh-v1.5`，LLM 为 DeepSeek Flash。
7. 预算示例和注释统一为默认 ¥0.50。

### 验证

- 后端测试：123 passed, 4 skipped。
- 主库配置：MySQL via SQLAlchemy + PyMySQL。
- 向量库：Qdrant 固定集合 `realkeeper_knowledge`，1024 维，8 条向量。
- 旧 ChromaDB 代码引用已清理；`docs/OPTIMIZATION_LOG.md` 中的历史记录保留。

---

## 2026-12-29 · Embedding 升级实验：bge-large-zh-v1.5

### 变更

1. 模型缓存从项目内目录切换到全局目录：

   ```text
   CODE_EMBEDDING_CACHE_DIR=/Users/zhuanz/.cache/huggingface/hub
   ```

2. SOP Embedding 从 `BAAI/bge-small-zh-v1.5` 升级为 `BAAI/bge-large-zh-v1.5`。
3. SOP collection 改为固定名 `realkeeper_knowledge`，删除旧的 `v2 / v3 / v4` 集合。
4. Qdrant 向量维度从 512 升级到 1024。
5. Reranker 保持 `BAAI/bge-reranker-base` 不变。

### 部署验证

| 项目 | 结果 |
|---|---|
| 模型缓存大小 | 1.2GB |
| 输出向量维度 | 1024 |
| Qdrant collection | `realkeeper_knowledge` |
| 入库结果 | 8 篇 SOP → 8 chunks |
| collection 状态 | green |
| 后端状态 | `rag_collection=realkeeper_knowledge`，`rag_vector_count=8` |
| API 检索 | 正常返回 `heading_path`、`token_count`、`chunking` |

### 51 题全量评测

| 阶段 | Recall@1 | Recall@3 | MRR | 平均延迟 |
|---|---:|---:|---:|---:|
| small + 仅 RRF | 41% | 80% | 0.585 | 0.280s |
| small + 重排 | 78% | 94% | 0.859 | 0.908s |
| large + 仅 RRF | 53% | 82% | 0.647 | 0.546s |
| large + 重排 | 78% | 94% | 0.859 | 0.964s |

### 结论

`bge-large-zh-v1.5` 的主要收益在仅 RRF 阶段：Recall@1 从 41% 提升到 53%。但进入 CrossEncoder 重排后，最终指标和 small 完全一致，平均延迟略高。

当前可以保留 large 用于更好的无重排兜底检索；如果更看重重排主链路的延迟，也可以回滚 small 的 `v3` collection。

### 回归验证

```text
123 passed, 4 skipped
```

---

## 2026-12-29 · 结构感知递归 token 切分

### 问题

原 RAG 入库按 `chunk_size=900` 字符、`overlap=120` 字符切分。字符数不等于 token 数，中文长文档可能超过 `bge-small-zh-v1.5` 的 512 token 上下文；重排输入里的 `snippet[:512]` 也是字符截断，不能保证 query 和片段总和不超过 CrossEncoder 限制。

### 方案

新增 `backend/app/services/chunking.py`，统一实现「结构感知递归 token 切分」：

1. Markdown 优先整篇保留；超长后按标题路径拆分。
2. 租户 Markdown 走标题结构切分，PDF/DOCX/TXT 走段落递归切分。
3. 代码继续按 AST 类/函数边界切分，超长函数保留文件、类名、函数签名后递归分段。
4. 所有 chunk 用 token 计数控制，embedding chunk 上限 448 token，相邻 chunk 保留 64 token overlap。
5. 重排输入改为 query 最多 96 token、snippet 动态预算，保证 `query + snippet` 不超过 512 token。
6. SOP、租户文档、代码向量集合升级到 v3，避免新旧切分结果混用。
7. 补齐 `tree-sitter` 及 Python/JavaScript/Java 语法包，让代码 AST 分段可真实运行。

### 验证

| 验证项 | 结果 |
|---|---|
| SOP 入库 | 8 篇 SOP → 8 个完整 chunk，全部在 448 token 内 |
| 租户长文本 | 7 chunks，最大 440 token，租户过滤和 Qdrant 检索通过 |
| 大函数 AST | 51 个分段，最大 430 token，Qdrant 检索命中通过 |
| 全量 RAG 评测 | 51 题：仅 RRF Recall@1 41%、Recall@3 80%、MRR 0.585；RRF+重排 Recall@1 78%、Recall@3 94%、MRR 0.859 |
| 重排延迟 | 平均 0.908s |
| 后端测试 | 123 passed, 4 skipped |

### 修复的隐藏 Bug

1. `_add_chunks()` 原来引用未定义的 `tenant_id`，租户知识上传会在写向量前失败；改为从 `doc.tenant_id` 生成字符串。
2. 代码 AST 依赖在 `requirements.txt` 缺失，上传代码文件实际无法解析；补齐后端到端验证通过。

---

## 2026-12-28 · 默认模型切换到 DeepSeek Flash

### 背景

原默认模型映射到 V4 Pro。日常经营诊断的数据总结、策略生成、审批提案和文案生成不需要 V4 Pro 的最强推理能力，成本明显偏高。

### 方案

- 后端默认模型改为官方 `deepseek-flash`（DeepSeek-V4.1-Flash-1214），旧 `deepseek-v4-flash` 名称自动归一到新模型
- `deepseek-chat` 别名也从 V4 Pro 改为 Flash，保证未显式传模型的历史调用走低成本路径
- Flash 按官方闲时价记账：输入 ¥1/百万 tokens，输出 ¥4/百万 tokens
- 前端默认选项改为 Flash，V4 Pro 保留给复杂分析；修复请求级模型上下文未参与解析的问题

### 验证

- 后端：118 passed, 4 skipped
- Flash 实测：38 输入 + 27 输出 tokens，按 Flash 价记账 ¥0.000146，返回正常
- 前端：lint 3 tests 通过，生产构建通过；设置页默认选中 DeepSeek Flash，样式正常
- Agent 端到端：问题 → 数据诊断 → RAG → 风险评估 → 人工审批 → 批准 → 五渠道文案 → Markdown 报告，全流程完成

---

## 2026-12-25 · 检索层升级：RRF 融合 + CrossEncoder 重排（bdf5b76）

### 背景

原检索是「串行主备」：ChromaDB 向量检索成功就用结果，失败才降级到关键词检索。关键词通道形同虚设，向量不准时没有补救手段，20 题评测集 Recall@1 只有 50%。

### 方案

```
并行双通道召回（向量 top8 + 关键词 top8）
  → RRF 融合：score(doc) = Σ 1/(60 + rank)
  → CrossEncoder 重排（BAAI/bge-reranker-base，278M，Apache 2.0）
  → 取 top4
```

| 设计点 | 做法 |
|---|---|
| 并行召回 | `ThreadPoolExecutor(max_workers=2)`，单通道失败静默返回空列表 |
| RRF 融合 | 按 `source\|title` 合并文档（向量通道 chunk 级、关键词文档级），分数累加 `1/(k+rank)` |
| CrossEncoder 重排 | `sentence_transformers.CrossEncoder`，query-snippet 对打分后重排 |
| 全链路降级 | 向量挂→纯关键词；重排器挂→纯 RRF 排序；预测异常→保留 RRF 顺序 |
| torch 隔离 | 重排器懒加载 + `RAG_RERANK_ENABLED` 开关，测试进程不进 torch |

新配置项（`backend/app/core/config.py`）：`rag_rerank_enabled` / `rag_rerank_model`（换 `BAAI/bge-reranker-v2-m3` 只改这一行）/ `rag_recall_per_channel`。

### 验证数据（20 题 SOP 评测集）

| 指标 | 仅 RRF | RRF+重排 | 提升 |
|---|---|---|---|
| Recall@1 | 50% | **90%** | +40pp |
| Recall@3 | 85% | **100%** | +15pp |
| MRR | 0.667 | **0.942** | +41% |
| 平均延迟（CPU） | 0.23s | 1.03s | +0.8s |

### 同批修复的 4 个 bug

1. **报告渲染原始 JSON**：DeepSeek `deepseek-chat` 已切换为 reasoning 模型（返回 `model: deepseek-v4-pro`），reasoning token 先消耗 max_tokens 配额，配额不足时 `content` 为空、`finish_reason=length`，代码里 `content or fallback` 静默降级到 JSON 文案。修复：`deepseek_client.py` 检测到截断自动按 2x 扩大 max_tokens 重试（上限 4000）；风险审批/营销文案/异常数据段改为 Markdown 格式化渲染（emoji 风险等级、分渠道文案列表）。
2. **文案节点冗余双次 LLM 调用**：`generate_campaign_copy()` 内部已产出 LLM 文案（`generation_mode: llm`），copywriter 节点又调一次 LLM 润色同一个 JSON，超时时把降级提示拼进 JSON 尾部。修复：内层已是 LLM 文案时跳过外层调用。
3. **策略建议英文 prompt 过度推理**：英文 system prompt 让 reasoning 模型思考链暴涨，反复超时降级。修复：改中文 prompt + 明确输出约束（3-5 条要点、200 字内、不输出思考过程），tokens 与延迟大幅下降。
4. **trace 时间格式不统一**：列表接口部分时间带毫秒部分不带。修复：统一 `YYYY-MM-DD HH:MM:SS`。

### 踩坑记录

- **hf-mirror 不稳定**：强制 `HF_ENDPOINT=https://hf-mirror.com` 下载模型遇 502，HuggingFace 官方直连反而成功。代码不写死镜像，尊重用户环境变量。
- **torch + chromadb 同进程**：担心 macOS ARM 上 Xbyak abort（torch 与 onnxruntime 同进程崩溃），实测 chromadb 0.5.5 + torch 组合正常跑通；测试进程仍保留隔离开关作为防御。
- **评测必须绕缓存**：`query_knowledge` 有 5 分钟 Redis/内存缓存，A/B 对比必须直调内部管线函数（`_parallel_recall` → `_rrf_fuse` → `_rerank`）或清缓存，否则第二组数据全命中缓存得到 0.00s 假数据。
- **timeout 与扩容倍数联动**：扩容到 3600 tokens 时 60s 超时不够，反复降级。最终组合：timeout 90s + 2x 扩容，一次到位。
- **API 计费但拿不到结果**：reasoning token 按输出计费，`max_tokens` 不足时费用照扣、内容为空。`content or fallback` 式静默降级会掩盖这类问题，排查时直接打印 `finish_reason` + `usage.completion_tokens_details.reasoning_tokens`。

### 全量验证

- 单元测试：116 passed, 4 skipped（主环境）
- API 端到端：SSE 完整管线（意图→数据→外部环境→RAG→风险→审批→批准→文案→报告），最终报告无任何原始 JSON、无降级提示，SOP 引用正确命中《退单率治理 SOP》
- 浏览器真实交互：提问 → 实时节点进度 → 审批卡片（批准/驳回）→ 批准 → 最终报告 Markdown 渲染全部正常

---

## 2026-12-25 · Skill 路由误伤修复（db61ecf）

### 问题

`SkillRegistry.match_intent` 快车道会拦截含触发词的任何查询。问「深圳南山店为什么退单率高」这种需要完整数据分析管线的指标归因问题，被「退单」触发词劫持进差评回复 Skill，只回模板文案，不走 LangGraph 数据诊断。

### 方案

`SkillRegistry` 增加分析意图正则 `_ANALYSIS_INTENT_RE`（为什么/趋势/对比/排名/率/原因/建议等），命中分析意图的查询跳过 Skill 快车道，直接进完整 LangGraph 管线。新增 2 条回归用例。

### 验证

- 「深圳南山店为什么退单率高？给出整改建议」→ 走完整管线（RAG 引用 SOP → 风险控制 → HITL 审批 → 诊断报告）
- 「帮我回复退单差评」→ 仍走 Skill 快车道
- 全量测试 116 passed / 4 skipped

---

## 2026-12-25 · 依赖兼容性修复（3111162）

### 问题

1. chromadb 0.6+ 拉进新版 onnxruntime，与 torch 同进程加载冲突（macOS ARM Xbyak abort）
2. numpy 2.x 与 chromadb 0.5.5 不兼容
3. tree-sitter 四件套在 ARM64 无 wheel，安装失败
4. `ensure_demo_schema()` 建表语句缺列，全新环境启动报错

### 方案

- chromadb 锁定 0.5.5（懒加载 onnxruntime，实测无害）+ numpy 锁定 1.26.4
- 移除 tree-sitter 依赖，代码 RAG 降级为可用关键词检索
- 修复 `ensure_demo_schema()` 建表语句
- 新增 `RAG_VECTOR_ENABLED` 开关（默认开，tests/conftest 关闭），测试进程不加载 torch

### 验证

主环境 + 全新 venv 双环境各跑 114 passed / 4 skipped。
