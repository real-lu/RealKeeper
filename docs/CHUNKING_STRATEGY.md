# RealKeeper 结构感知递归 token 切分策略

## 目标

当前 RAG 入库使用 `chunk_size=900` 字符、`overlap=120` 字符的固定长度切分。这个策略存在两个问题：

1. 字符数不等于模型 token 数，900 个中文通常接近或超过 900 token，可能超过当前 BGE embedding 模型的 512 token 上下文。
2. 固定字符边界可能把标题、步骤、表格和代码块切断，造成语义不完整。

本次改造的方法是「结构感知递归 token 切分」。它不是三种独立方案的并列，而是三层规则：

```text
结构感知选择切分边界
递归切分处理超长内容
token 上限控制最终长度
overlap 保留跨块上下文
```

其中：

- 结构感知先寻找业务和文档的语义边界，例如标题、段落、列表、表格、函数和类。
- 如果一个结构块仍然超过 token 上限，递归切分会继续按段落、句子、代码块等更细粒度边界拆分。
- token 决定每个 chunk 的最大长度，所有长度判断都用 token，不用字符。
- overlap 保留相邻 chunk 的跨块上下文。

## 核心参数

| 参数 | 值 | 说明 |
| --- | ---: | --- |
| embedding 硬上限 | 448 token | 给标题路径、特殊 token 和分词误差留余量 |
| embedding 目标长度 | 300 到 450 token | 保证语义完整，同时尽量填满上下文 |
| overlap | 40 到 80 token | 防止关键句落在 chunk 边界 |
| reranker query 上限 | 96 token | 保证 query 和候选片段总和不超过 512 |
| reranker snippet 上限 | 384 到 448 token | 根据实际 query token 数动态调整 |

所有长度判断都以 token 为准，不再使用字符数判断是否超过模型上下文。

## 按知识源分层的结构感知递归切分

### 1. 内置 SOP 文档

当前 `docs/knowledge/*.md` 中的 SOP 每篇大约 200 到 280 字符，本身就是完整业务场景，例如雨天外卖、退单率治理、低客流恢复。

策略：

```text
如果整篇 <= 448 token，一篇 SOP 作为一个 chunk。
如果整篇 > 448 token，按二级标题拆分。
如果小节仍超过 448 token，继续按段落和句子递归拆分。
```

每个 chunk 正文前保留标题路径：

```text
雨天外卖运营 SOP > 关键动作
正文内容
```

原因：

1. SOP 是完整业务动作单元，不应过度拆碎。
2. 标题路径能帮助向量召回理解业务场景。
3. 小文档拆碎会丢失动作之间的顺序和因果关系。

### 2. 租户上传文档

租户文档可能是 Markdown、TXT、PDF、DOCX，长度和结构不可控。

策略：

```text
Markdown / TXT：
优先按标题、段落、列表、表格边界切分。

PDF / DOCX：
按段落、编号列表和句子递归切分。

所有结果：
以 448 token 作为硬上限。
相邻 chunk 增加 40 到 80 token overlap。
```

metadata 增加以下字段：

```text
chunking = tenant_recursive_token
heading_path = 文档标题 > 一级标题 > 二级标题
token_count = 当前 chunk token 数
chunk_index = 当前 chunk 序号
```

原因：

1. 租户文档结构不可预测，必须使用递归兜底。
2. 标题路径可以避免正文缺少业务上下文。
3. 多租户场景依赖 metadata 做隔离和过滤。

表格处理规则：

```text
短表格：整表作为一个 chunk。
长表格：按行分组切分，每组重复表头。
编号清单：优先保持完整步骤，不把一个动作切成两块。
```

### 3. 代码 AST 知识库

代码知识库继续按 tree-sitter AST 切分，最小语义单元是类、函数和方法。

策略：

```text
如果 AST chunk <= 448 token，保持完整。
如果 AST chunk > 448 token，按代码块或代码行再切。
每个分段重复文件路径、类名、函数签名和 imports 摘要。
metadata 标记 is_partial=true 或 false。
```

原因：

1. 函数和类是代码的自然语义边界。
2. 文件路径、类名、函数签名是理解代码的关键上下文。
3. 大函数如果只按字符切，会破坏代码语义。

## 统一切分模块设计

新增文件：

```text
backend/app/services/chunking.py
```

提供以下能力：

```python
count_tokens(text: str) -> int
recursive_token_split(text: str, max_tokens: int = 448, overlap_tokens: int = 64) -> list[str]
chunk_markdown(text: str, max_tokens: int = 448) -> list[dict]
chunk_plain_text(text: str, max_tokens: int = 448) -> list[dict]
split_oversized_ast_chunk(chunk: dict, max_tokens: int = 448) -> list[dict]
```

统一返回结构：

```python
{
    "content": "标题路径\n\n正文内容",
    "heading_path": ["文档标题", "小节标题"],
    "token_count": 380,
    "chunk_index": 0,
}
```

## 重排阶段配合改造

当前实现：

```python
pairs = [[query, d.get("snippet", "")[:512]] for d in docs]
```

问题：`[:512]` 是字符截断，不是 token 截断。

改造方案：

```text
1. 使用 reranker tokenizer 计算 token。
2. query 最多保留 96 token。
3. snippet 根据剩余空间动态截断。
4. 保证 query + snippet 总长度不超过 512 token。
```

伪代码：

```python
query_tokens = min(count_tokens(query), 96)
snippet_limit = 512 - query_tokens
snippet = truncate_by_tokens(candidate, snippet_limit)
```

## 向量库更新方案

由于切分策略变化，需要删除旧集合并重建。当前项目使用固定集合名：

```text
realkeeper_knowledge
```

租户文档和代码 AST collection 也应清空后重建。

原因：

1. 旧 chunk 和新 chunk 混在一起会导致检索结果不一致。
2. 相同 source + title 的去重逻辑可能命中旧 chunk。
3. 只有重建后评测结果才能反映新切分策略的真实效果。

## 实施步骤

1. 新增 `backend/app/services/chunking.py`，实现 token 计数、递归切分、Markdown 结构切分和代码超长 chunk 二次切分。
2. 改造 `rag_service.py`，内置 SOP 使用结构感知切分，保留整篇优先逻辑。
3. 改造 `tenant_knowledge_service.py`，租户文档切换到递归 token 切分。
4. 改造 `code_rag_service.py`，对超过 token 上限的 AST chunk 做二次切分。
5. 改造 `rag_service.py` 的 `_rerank`，使用 token 截断替换字符截断。
6. 更新 collection 版本，清空并重建向量库。
7. 运行分层测试和全量 RAG 评测。
8. 从前端用户视角验证 SOP 问答、租户文档问答和代码问答。

## 验证标准

### 1. token 上限验证

遍历所有新 chunk，使用对应模型 tokenizer 计算 token 数。

```text
所有 embedding chunk <= 448 token
所有 reranker 输入 pair <= 512 token
```

### 2. 内容完整性验证

对每个原始文档拼接所有 chunk 的去重内容，和原文对比覆盖率。

```text
内容覆盖率 >= 99%
overlap 导致的重复不算内容丢失
```

### 3. RAG 评测验证

使用 `backend/app/tests/eval_questions.json` 中的 51 题执行全量评测。

对比切分前后：

```text
Recall@1
Recall@3
MRR
平均延迟
```

预期内置 SOP 评测指标不下降。如果指标下降，优先检查标题路径是否破坏了原始文本表示，而不是直接回退到字符切分。

### 4. 工程测试验证

运行后端全部 pytest。

```text
已有测试全部通过
新增 token 切分测试全部通过
```

新增测试至少覆盖：

```text
短 SOP 不拆分
长 Markdown 按标题拆分
超长段落递归拆分
所有 chunk token 数不超过上限
长表格保留表头
大函数 AST chunk 分段后保留签名
reranker 输入不超过 512 token
```

### 5. 用户视角验证

启动前后端后检查：

```text
雨天外卖配送咨询
退单率异常诊断
上传长 PDF 后提问
上传代码文件后提问
多租户文档隔离是否正常
```

## 后续可扩展项

这些不属于本次必做范围：

1. 相邻 chunk 拼接后再交给长上下文 reranker，例如 `bge-reranker-v2-m3`。
2. 引入 parent-child 检索，子 chunk 负责召回，父文档负责生成。
3. PDF 版面解析升级，识别真实标题、表格和双栏布局。
4. 基于 embedding 相似度的语义切分。
5. 为不同知识源配置独立的目标长度和 overlap。
