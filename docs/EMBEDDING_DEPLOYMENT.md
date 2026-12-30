# Embedding 模型部署操作手册

目标模型：

```text
BAAI/bge-large-zh-v1.5
```

向量维度：

```text
1024
```

当前固定集合名是：

```text
realkeeper_knowledge
```

换 embedding 模型后，必须删除整个旧集合再重新入库。不能只删除 points，因为 collection 创建时已经固定向量维度。

---

# 方式 A：Sentence Transformers 部署

这是当前项目已经在用的方式。模型加载在 FastAPI 后端进程里。

## 1. 安装依赖

```bash
cd AuraSaaS/backend
.venv/bin/python -m pip install -r requirements.txt
```

确认关键包已安装：

```bash
.venv/bin/python -c "import sentence_transformers; print(sentence_transformers.__version__)"
```

## 2. 预下载模型

```bash
.venv/bin/python - <<'PY'
from app.core.config import get_settings
from sentence_transformers import SentenceTransformer

model = SentenceTransformer(
    "BAAI/bge-large-zh-v1.5",
    cache_folder=get_settings().code_embedding_cache_dir,
)

vector = model.encode("雨天外卖运营")
print(vector.shape)
PY
```

预期输出：

```text
(1024,)
```

模型会下载到：

```text
backend/data/huggingface
```

## 3. 修改项目配置

打开：

```text
backend/app/services/rag_service.py
```

把：

```python
_COLLECTION_NAME = "realkeeper_knowledge"
EMBEDDING_MODEL = "BAAI/bge-small-zh-v1.5"
```

改成：

```python
_COLLECTION_NAME = "realkeeper_knowledge"
EMBEDDING_MODEL = "BAAI/bge-large-zh-v1.5"
```

## 4. 清理旧 collection

换模型时不要只删除 points，必须删除整个旧 collection。当前项目使用固定集合名：

```text
realkeeper_knowledge
```

如果它已存在，先删除，避免里面混入旧维度向量：

```bash
curl -X DELETE http://127.0.0.1:6333/collections/realkeeper_knowledge
```

## 5. 重新入库

```bash
RAG_VECTOR_ENABLED=true \
RAG_RERANK_ENABLED=false \
.venv/bin/python - <<'PY'
from app.services.rag_service import ingest_documents

print(ingest_documents())
PY
```

预期输出：

```text
{'success': True, 'documents': 8, 'chunks': 8, 'backend': 'qdrant'}
```

## 6. 检查向量库

```bash
curl http://127.0.0.1:6333/collections/realkeeper_knowledge
```

必须确认：

```text
points_count = 8
vector size = 1024
status = green
```

## 7. 启动后端

```bash
.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8002
```

检查系统状态：

```bash
curl http://127.0.0.1:8002/api/system/status
```

必须确认：

```text
rag_collection = realkeeper_knowledge
rag_vector_count = 8
```

## 8. 检索验证

用新查询绕开缓存：

```bash
curl -X POST http://127.0.0.1:8002/api/rag/search \
  -H 'Content-Type: application/x-www-form-urlencoded' \
  --data 'query=暴雨天外卖运营怎么处理&top_k=3'
```

返回结果的 metadata 里应能看到：

```text
chunking
heading_path
token_count
```

## 9. 跑评测

```bash
RAG_VECTOR_ENABLED=true \
RAG_RERANK_ENABLED=true \
.venv/bin/python -m app.tests.eval_rag_full
```

当前 small 基线：

| 指标 | 当前值 |
| --- | ---: |
| Recall@1 | 78% |
| Recall@3 | 94% |
| MRR | 0.859 |
| 平均延迟 | 0.908s |

如果 large 没有超过这个结果，回滚配置：

```python
_COLLECTION_NAME = "realkeeper_knowledge"
EMBEDDING_MODEL = "BAAI/bge-small-zh-v1.5"
```

重启后端即可。

## 10. 离线部署

有网机器下载完模型后打包：

```bash
cd backend
tar -czvf bge-large-cache.tar.gz data/huggingface
```

复制到目标机器并解压到：

```text
backend/data/huggingface
```

启动前设置：

```bash
export HF_HUB_OFFLINE=1
export TRANSFORMERS_OFFLINE=1
```

验证本地模型可加载：

```bash
.venv/bin/python - <<'PY'
from sentence_transformers import SentenceTransformer

model = SentenceTransformer(
    "BAAI/bge-large-zh-v1.5",
    cache_folder="./data/huggingface",
)

print(model.encode("测试").shape)
PY
```

输出 `(1024,)` 说明离线部署可用。

---

# 方式 B：TEI 独立服务部署

TEI 是独立模型服务。FastAPI 不直接加载模型，而是通过 HTTP 调用它。

当前项目还没有接入 TEI，所以这种方式分两步：先部署 TEI 服务，再改后端调用代码。

## 1. 启动 TEI 服务

```bash
docker run -d \
  --name realkeeper-tei \
  -p 8080:80 \
  -v /data/tei:/data \
  ghcr.io/huggingface/text-embeddings-inference:cpu-latest \
  --modelId BAAI/bge-large-zh-v1.5
```

查看日志：

```bash
docker logs -f realkeeper-tei
```

检查健康状态：

```bash
curl http://127.0.0.1:8080/health
```

## 2. 验证模型服务

```bash
curl http://127.0.0.1:8080/embed \
  -H 'Content-Type: application/json' \
  -d '{"inputs":["雨天外卖运营"]}'
```

确认向量维度：

```bash
curl -s http://127.0.0.1:8080/embed \
  -H 'Content-Type: application/json' \
  -d '{"inputs":["雨天外卖运营"]}' \
  | python3 -c 'import json,sys; print(len(json.load(sys.stdin)[0]))'
```

必须输出：

```text
1024
```

## 3. Docker Compose 写法

```yaml
services:
  embedding:
    image: ghcr.io/huggingface/text-embeddings-inference:cpu-latest
    container_name: realkeeper-tei
    ports:
      - "8080:80"
    volumes:
      - ./backend/data/tei:/data
    command:
      - "--modelId=BAAI/bge-large-zh-v1.5"
    healthcheck:
      test: ["CMD-SHELL", "curl -fs http://localhost/health || exit 1"]
      interval: 10s
      timeout: 5s
      retries: 12
```

启动：

```bash
docker compose up -d embedding
```

## 4. 后端环境变量

在 `.env` 中新增：

```text
EMBEDDING_PROVIDER=tei
EMBEDDING_TEI_URL=http://127.0.0.1:8080
EMBEDDING_MODEL=BAAI/bge-large-zh-v1.5
```

同时修改 `rag_service.py`：

```python
_COLLECTION_NAME = "realkeeper_knowledge"
EMBEDDING_MODEL = "BAAI/bge-large-zh-v1.5"
```

## 5. 后端新增 TEI client

当前 `vector_store.py` 直接调用 Sentence Transformers。接入 TEI 需要统一成一个 embedding 入口：

```python
def embed_texts(texts: list[str]) -> list[list[float]]:
    if settings.embedding_provider == "tei":
        return embed_with_tei(texts)
    return embed_with_sentence_transformers(texts)
```

TEI client：

```python
import httpx

def embed_with_tei(texts: list[str]) -> list[list[float]]:
    response = httpx.post(
        f"{settings.embedding_tei_url}/embed",
        json={"inputs": texts, "truncate": True},
        timeout=30,
    )
    response.raise_for_status()
    vectors = response.json()

    if len(vectors) != len(texts):
        raise ValueError("TEI returned mismatched embedding count")

    if any(len(vector) != 1024 for vector in vectors):
        raise ValueError("TEI returned unexpected embedding dimension")

    return vectors
```

然后把：

```python
vectors = model.encode(documents).tolist()
vector = model.encode(query).tolist()
```

改为：

```python
vectors = embed_texts(documents)
vector = embed_texts([query])[0]
```

对应位置：

```text
backend/app/services/vector_store.py
  - upsert_chunks()
  - query_by_text()
```

## 6. 重新入库

```bash
RAG_VECTOR_ENABLED=true \
RAG_RERANK_ENABLED=false \
.venv/bin/python - <<'PY'
from app.services.rag_service import ingest_documents

print(ingest_documents())
PY
```

## 7. 验证 TEI 链路

启动后端：

```bash
.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8002
```

检查状态：

```bash
curl http://127.0.0.1:8002/api/system/status
```

检查检索：

```bash
curl -X POST http://127.0.0.1:8002/api/rag/search \
  -H 'Content-Type: application/x-www-form-urlencoded' \
  --data 'query=暴雨天外卖运营怎么处理&top_k=3'
```

同时观察 TEI 日志：

```bash
docker logs -f realkeeper-tei
```

如果检索请求进来时 TEI 日志有新增请求，说明后端确实在调用独立模型服务。

## 8. TEI 不可用时的规则

不要静默切换到另一个维度不同的本地模型。

正确处理：

```text
1. 返回错误
2. 系统状态暴露 TEI 不可用
3. RAG 退回关键词链路
```

不要用 `bge-small` 的 512 维向量查询 `bge-large` 的 1024 维 collection。

---

# 怎么选

| 场景 | 选择 |
| --- | --- |
| 本地验证 large 是否更好 | Sentence Transformers |
| 当前项目最小改动升级 | Sentence Transformers |
| Linux 服务器部署 | TEI |
| 多个后端共享模型 | TEI |
| 想体现模型服务独立部署 | TEI |
| macOS 本地演示 | Sentence Transformers |

当前建议：

```text
先用 Sentence Transformers 升级到 large，
重跑 51 题评测，
确认效果提升后再考虑 TEI。
```
