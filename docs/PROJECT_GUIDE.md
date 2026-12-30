# RealKeeper 项目详解

> 面向连锁餐饮门店的开源 AI BI Agent 平台。
> 本文档详细介绍每个功能是什么、为什么这样设计、以及每一步是如何实现的。
> 代码级细节点到为止，聚焦实现思路与流程；具体改动史见 [OPTIMIZATION_LOG.md](OPTIMIZATION_LOG.md)。

---

## 1. 项目解决什么问题

连锁门店经营者每天面对的问题不是「没有数据」，而是「有数据但不知道该怎么办」：

- 营收跌了，是天气原因、菜品问题还是外卖平台抽佣变化？
- 退单率升了，该先查包装还是先查配送？
- 想做个营销活动，文案谁写、预算谁批、效果谁盯？

传统 BI 看板只解决「看到数据」，RealKeeper 解决「数据 → 决策 → 执行」的最后一公里：
用自然语言提问，AI 自动完成取数、诊断、查经营知识库、评估风险、人工审批、生成营销文案的完整闭环，全程可观测、可审批、可回放。

---

## 2. 整体架构

```
┌──────────────┐      HTTP/SSE       ┌─────────────────────────────┐
│  Vue3 前端    │ ──────────────────► │  FastAPI 后端                │
│  Vite+Tailwind│ ◄────────────────── │  ├─ 业务 API（76 个路由）     │
│  ECharts 图表 │      JSON 流        │  ├─ Agent 引擎（LangGraph）   │
└──────────────┘                     │  ├─ Skill 插件                │
                                     │  ├─ MCP 客户端                │
                                     │  └─ LLM 客户端（DeepSeek）    │
                                     └──────┬──────┬──────┬────────┘
                                            │      │      │
                                     ┌──────▼┐ ┌───▼───┐ ┌▼─────────┐
                                     │MySQL  │ │Qdrant  │ │Redis(可选)│
                                     │业务数据│ │向量库  │ │结果缓存   │
                                     └───────┘ └────────┘ └──────────┘
```

设计原则：

- **无外部依赖可跑通**：没有 Redis 就用内存缓存，没有 Qdrant 就用关键词检索，没有 API key 就用规则引擎兜底输出。docker compose up -d 后 `uvicorn` 一启动就是完整演示。
- **前后端彻底分离**：前端只认 `/api` 路由和 SSE 事件流，后端可以独立部署。
- **LLM 可插拔**：所有 LLM 调用集中在 `deepseek_client.py`，换模型只改一个文件。

---

## 3. 业务功能模块

### 3.1 工作台 Dashboard

**功能**：登录后第一屏，一屏看清经营全貌。

- 四个 KPI 卡片：营收 / 订单 / 客单价 / 净利润，各带环比涨跌
- 营收趋势折线图，7 天 / 30 天 / 90 天窗口切换
- 智能体状态卡：SSE 流式输出、RAG 知识库、审批工作流、Trace 回放四项健康自检
- 最近 AI 决策：最近保存的智能体运行记录，可点进回放
- 优先任务：异常检测自动生成的待办（如「[中] 北京国贸店: 外卖占比下降」）
- 热销 SKU TOP5、营销活动摘要

**实现步骤**：

1. 前端加载时并行请求 `/api/dashboard/overview`、`/api/agent/traces?limit=3`、`/api/tasks`、`/api/sku/list`、`/api/marketing/campaigns`
2. 后端从 `business_metrics_daily` 表按门店/时间窗聚合计算 KPI 与环比
3. 趋势图数据来自 `/api/dashboard/trends`，前端 ECharts 渲染，时间窗切换时重拉
4. 优先任务来自异常检测自动创建的 Task 表记录，按严重度排序；也可通过 `/api/tasks/generate` 手动触发规则引擎（营收环比下滑 / 退单飙升 / 毛利下滑三条规则）按当前数据生成告警

### 3.2 AI 分析（核心交互入口）

**功能**：对话式提问。输入「深圳南山店最近为什么退单率高？给出整改建议」，前端实时展示每个智能体节点的执行进度，高风险动作弹出审批卡片，批准后自动续跑，最终输出结构化 Markdown 诊断报告，可复制/下载。

**实现步骤**：

1. 用户点击发送，前端 POST `/api/agent/stream`，后端返回 SSE 事件流
2. 前端按事件类型渲染：`node_start` 点亮管线节点、`tool_result` 展示工具输出、`thinking` 展示 LLM 思考摘要、`approval_required` 弹审批卡、`final_answer` 渲染报告
3. 报告区用 Markdown 渲染器把报告文本转为富文本，附「复制报告」「下载 Markdown」按钮
4. 左侧历史记录存 localStorage，点击可重放历史 trace

### 3.3 数据报表

**功能**：三个分析视图（营收分析/商品分析/渠道分析）、品类营收占比环形图、星期×时段的营收热力图、导出 Excel。

**实现步骤**：

1. 后端 `/api/reports/*` 从 `business_metrics_daily` 与 `sku_performance` 聚合
2. 品类占比按 `category` 字段分组求和营收；时段热力图按日期的星期与小时交叉聚合
3. 导出走 `/api/dashboard/export?format=csv`，前端生成文件下载
4. 门店/时间筛选器变化时重拉对应接口

### 3.4 商品管理

**功能**：SKU 卡片墙（7 日销量/单价/毛利率/退款率/缺货次数），分类筛选 chips，搜索，新增/编辑/删除/批量删除，图片上传。

**实现步骤**：

1. 数据来源是 `sku_performance` 表（每门店每天每 SKU 一行销量快照）
2. `/api/sku/list` 支持门店/分类/搜索词三个过滤维度，分类计数独立聚合用于渲染 chips
3. 新增走 `/api/sku/add`（表单含图片上传，存本地 `uploads/` 目录）
4. 删除是软逻辑：删除对应 sku_performance 行

### 3.5 人员 / 门店管理

**功能**：员工档案表（姓名/门店/角色/手机/状态/薪资/入职日期）、门店卡片（今日营收/订单/评分/员工数/席位/商圈/目标达成进度条），均支持筛选、新增、编辑、批量删除。

**实现步骤**：

1. `staff` 和 `stores` 两张表，CRUD 走对应 REST 路由
2. 门店卡片的今日营收/订单从当日 `business_metrics_daily` 实时聚合
3. 目标达成进度 = 当日营收 / 门店日目标

### 3.6 营销中心

**功能**：活动列表（触达人数/点击/转化率/ROI/进度条/状态标签）、文案模板、渠道配置，AI 生成文案自动落地为草稿活动。

**实现步骤**：

1. `marketing_campaigns` + `campaign_results` 两张表
2. Agent 审批通过后自动创建 `draft` 状态活动草稿（见 4.3 节 HITL）
3. 「数据概览」按钮弹出该活动关联的经营数据上下文

### 3.7 财务中心

**功能**：P&L 三卡（总营收/总支出/净利润，三者严格满足 营收−支出=净利润）、成本结构五项分析（食材/人工/房租/平台抽佣/其他）、月度利润趋势柱状图、交易流水（收入/支出）、导出财报；月份选择器动态联动。

**实现步骤**：

1. `/api/finance/overview` 从 `business_metrics_daily` 按日期区间聚合营收与净利润
2. 成本结构从净利润反推拆分（食材=营收×(1−毛利率)、固定成本=营收×42% 再按人工/房租/杂项比例拆分、抽佣取实际值），保证与净利润口径数学自洽——这是修过的一个重要 bug：早期版本两套独立公式导致「营收−支出 ≠ 净利润」差了 120 万
3. 月份选择器前端动态生成最近 6 个月，切换时带 `start_date/end_date` 重拉
4. 交易流水由每日指标派生（每店每天生成「日营收」收入与「平台抽佣」支出两条记录）

### 3.8 智能数据导入（AI 语义映射）

**功能**：在 Settings 页上传 CSV / Excel，系统自动识别文件对应哪张业务表、把中文表头映射到标准字段、清洗校验、去重，最后流式返回导入报告。支持门店 / 商品 / 营销活动 / 员工四类数据。

**实现步骤**（`agent_import.py`）：

1. 上传后按文件后缀解析（CSV / Excel），抽取表头与样本行
2. **AI 语义映射**：把表头 + 样本行交给 LLM，让它判断该文件属于哪张目标表、每个表头对应目标表的哪个字段（如「营业额」「营收」「收入」都映射到 revenue）——用户不需要按模板整理表格
3. LLM 不可用时退化为**别名规则匹配**（`data_cleaning_rules` 内置常见表头别名）
4. `clean_rows` 逐行清洗：类型转换（字符串→数字/日期）、必填校验、越界值修正，每行标记「可导入 / 已修正 / 跳过」
5. 按业务键查重（已存在的记录跳过，不重复写入）
6. 全程通过 SSE 流式返回进度与逐行结果，前端实时显示导入报告

另有基础版 `import_data.py`（规则映射，无 AI），作为对照实现。

### 3.9 认证、安全与工程基建

**认证**：JWT 体系（注册 / 登录 / 登出 / 刷新四个端点），密码 bcrypt 哈希存储；全站 **42 处路由挂 `get_current_user` 保护**——所有写操作与删除操作必须登录；token 过期返回明确的「Session expired」提示，前端 401 自动跳登录页。

**启动自检**：非 local 环境若 JWT_SECRET 仍是默认值，启动直接抛错拒绝运行——防止带着弱密钥上生产。

**限流**：滑动窗口限流中间件（默认 60 次 / 60 秒），配置 Redis 后计数跨进程共享（多进程部署安全），无 Redis 时线程安全内存计数兜底。

**统一响应**：全站 API 走 `api_response` 信封（code/message/data/trace_id），JSON 响应显式声明 UTF-8 编码，避免中文乱码与代理层问题。

**请求可观测性**：`RequestContextMiddleware` 为每个请求注入 request-id，滚动窗口收集延迟与错误指标（最近 80 条 + 汇总），供 `/api/system/metrics` 查询。

**性能追踪**：`@track_performance` 装饰器支持同步 / 异步 / 异步生成器函数，Agent 每次运行的耗时、RAG 命中率、工具调用数自动追加写入 `logs/agent_performance.log`（JSON 行格式，便于事后分析）。

---

## 4. Agent 详解（核心）

Agent 引擎是这个项目的心脏。下面按「从用户提问到最终报告」的顺序，把每一步如何实现讲清楚。

### 4.1 双引擎 + 自动路由

**为什么需要两个引擎**：单一引擎无法同时满足「简单问题秒回」和「复杂问题深度分析」。差评回复不需要跑 8 个节点，营收归因诊断不能只靠单轮 ReAct。

**两个引擎**：

| 引擎 | 适用场景 | 特点 |
|---|---|---|
| **LangGraph 工作流** | 复杂归因诊断、营销策略 | 11 节点固定流水线，每步职责明确，可暂停审批 |
| **ReAct Agent** | 开放式数据问答 | LLM 自主决定调用哪个工具，思考→行动→观察循环，最多多轮 |

**自动路由的实现步骤**（`POST /api/agent/stream` 入口）：

1. 请求进来先过 **Skill 快车道**：`SkillRegistry.match_intent(query)` 用触发词匹配垂直插件（差评回复、健康度诊断）。命中 → 直接进 Skill 执行，秒级返回
2. 快车道有一个**分析意图保护正则**：查询里含「为什么/趋势/对比/排名/率/原因/建议」等词时跳过 Skill 快车道，强制走完整工作流。这是修过的真实 bug——「深圳南山店为什么退单率高」曾被「退单」触发词劫持进差评插件，只回了模板文案
3. 未命中 Skill → LLM 意图分类（见 4.2 节节点 0），按意图决定：`general_chat` 走直答节点；`data_management` 走数据编辑节点；其余走完整诊断流水线
4. 前端也可以显式指定引擎（`/stream-diagnose` 强制工作流、`/stream-react` 强制 ReAct），Settings 页可自定义 API key/模型

### 4.2 Agent 完整执行流程（七条路由）

请求进入 `POST /api/agent/stream` 后的路由决策树（与 `build_graph()` 的条件边一一对应）：

```mermaid
graph TD
    A[用户输入] --> R{入口分发}
    R -->|触发词命中 Skill| S[skill_executor 执行插件]
    R -->|进入 LangGraph| B[intent_router 意图分类]
    B -->|skill:*| S
    B -->|general_chat| G[general_chat 直答]
    B -->|data_management| D[data_editor 写操作·权限门控]
    B -->|knowledge_query| F[rag_strategist 检索问答]
    B -->|其余业务意图| I[data_analyst 取数诊断]
    S --> E[END 输出结果]
    G --> E
    D --> E
    I -->|dashboard_query| M[report_generator 直接出报告]
    I --> J[fetch_context 外部环境]
    J --> F
    F -->|knowledge_query| M
    F --> K[risk_controller 风险评估]
    K --> H[human_approval 审批门 Phase 1 到此暂停]
    H -->|批准| C[copywriter 文案 Phase 2 恢复]
    C --> M
    H -->|驳回| X[流程终止]
    M --> E
```

#### 路由 1：Skill 快车道（最快，1 步出结果）

```
用户输入 → SkillRegistry.match_intent（触发词匹配，先过分析意图保护正则）
→ 命中 → intent=skill:xxx → skill_executor 调用插件的工具与专属知识库 → END
```

- 前端看到：thinking 事件（Skill 命中信息）→ final_answer
- 适用：「帮我回复这条差评」「国贸店经营健康度怎么样」这类垂直问题
- 未命中 Skill 且带分析意图词 → 强制进路由 6，防止复杂归因被模板答案劫持

#### 路由 2：general_chat 闲聊直答（1 步）

```
LLM 意图分类为 general_chat（问候/闲聊/无业务数据需求）
→ general_chat 节点 LLM 直接回答 → END
```

- 前端看到：单个 final_answer 事件
- 不取数、不检索、不审批

#### 路由 3：data_management 数据编辑（2 步，带权限门控）

```
意图分类为 data_management
→ data_editor：LLM 从自然语言提取结构化 JSON（action + 参数）
→ 校验 action ∈ {add_product, add_staff, add_store_metric}
→ 调用 Write 层工具执行（受五级权限门控，越权抛 PrivilegeEscalationError）
→ END
```

- 前端看到：tool_result 事件（操作结果），支持表单二次确认（AgentFormCard）
- 例子：「帮我加一个卖 30 块的提拉米苏」→ add_product{name: 提拉米苏, price: 30}

#### 路由 4：knowledge_query 知识问答（3 步，无审批）

```
意图分类为 knowledge_query
→ rag_strategist：检索知识库 + LLM 基于上下文作答 → report_generator → END
```

- 跳过数据分析师与审批门——问知识不需要取数，也不产生需要审批的策略
- 前端看到：rag_reference 事件（引用卡片）→ final_answer

#### 路由 5：dashboard_query 纯数据报告（3 步，无审批）

```
意图分类为 dashboard_query
→ data_analyst 取数诊断 → 直接 report_generator → END
```

- 跳过外部环境、RAG 与审批——「给我一份经营数据概况」只需要数据汇总

#### 路由 6：完整诊断流水线（主力路由，8-10 步 + HITL）

适用：anomaly_diagnosis（为什么退单率高）、data_query、marketing_plan、financial_analysis、customer_insight、competitor_analysis、store_operation。

```
Phase 1（主图）：
  data_analyst   取 6 类 BI 信号 + 异常建任务 + LLM 总结诊断
  → fetch_context 外部环境（天气/节假日/活动）注入上下文
  → rag_strategist 检索 SOP（RRF+重排）→ 生成策略 → 风险初评 + 引用落袋
  → risk_controller 风险归一化（等级/是否审批/理由/评估方式）
  → human_approval 创建审批单 → Phase 1 到此暂停
    （SSE 推 approval_required 事件，graph_state 全量序列化落库，
     trace 状态 = awaiting_approval，前端弹审批卡片）

Phase 2（批准后，stream-resume 触发）：
  反序列化恢复状态 → 编译 Phase 2 子图
  → copywriter 生成五渠道营销文案 → 落地为活动草稿
  → report_generator 汇总全流程产物 → 输出最终报告 → END
```

- 前端完整体验：提问 → 管线图逐节点点亮（意图/数据/环境/RAG/风险）→ 弹审批卡片 → 点批准 → 文案与报告节点继续点亮 → 最终报告渲染
- 驳回：approval 状态置 rejected，流程终止，trace 状态 failed
- 注意：走完整诊断流的查询**结构性必经审批门**——审批不是按风险分数可选的，而是流水线的强制停点；风险等级与理由作为审批卡片的决策依据展示

#### 路由 7：ReAct 引擎（独立通道）

```
POST /api/agent/stream-react
→ LLM 拿到 21 个工具清单，自主决策：
   思考（我要查什么）→ 行动（调工具）→ 观察（工具结果）→ 循环
→ 多轮后给出最终回答
```

- 支持 history 多轮对话传入；适合「昨天营收多少」这类一两轮工具调用就能答完的开放问题
- 与工作流共享工具池、权限门控、SSE 流式与 trace 持久化

#### 失败与降级路径（贯穿所有路由）

```
任一节点抛异常 → SSE 队列收到 __error__ → 前端收 error 事件 → trace 状态 failed
LLM 超时/失败 → 节点内部规则引擎兜底输出（管线不断、报告不空）
向量库不可用 → 关键词检索接管
重排器不可用 → 纯 RRF 排序
Redis 不可用 → 内存缓存
```

---

### 4.3 LangGraph 工作流：节点逐个拆解

工作流用 LangGraph `StateGraph` 编排，所有节点共享一个 `AgentState`（TypedDict），每个节点读状态、做事、写回增量结果。

主图注册 10 个节点（意图路由/Skill 执行/数据分析/外部环境/RAG 策略/风险控制/审批门/数据编辑/直答/报告生成），另有 2 个节点（文案生成/报告生成）组成审批后的 Phase 2 子图——文案阶段只在人工批准后运行。下面按执行顺序逐个拆解。

#### 节点 0：intent_router（意图路由）

**做什么**：
1. 先查 Skill 注册表（关键词匹配），命中则设置 `active_skill` 并带出该 Skill 的知识源与工具清单，后续节点按 Skill 路径执行
2. 未命中则调 LLM 做意图分类。System prompt 要求**只返回 JSON**：意图枚举（11 种：general_chat / data_query / anomaly_diagnosis / knowledge_query / marketing_plan / data_management / report_generation / store_operation / financial_analysis / customer_insight / competitor_analysis）+ 需要的工具名 + 简短理由
3. LLM 失败或返回非法 JSON 时，退化为关键词规则分类（「为什么/下降」→ anomaly_diagnosis 等）

**输出**：`intent`、`tools_needed` 写入状态，条件边据此决定走哪条支线。

#### 节点 1：data_analyst（数据分析师）

**做什么**（实现位于 `nodes/data_analysis.py`）：
1. 一次性采集六类 BI 信号：近 7 天业务异常检测、SKU 趋势报告、成本异常、营收预测、周期对比（本周 vs 上周）、门店排名
2. 每类信号由对应工具函数查 `business_metrics_daily` / `sku_performance` 计算，不经过 LLM——**数据计算全部确定性代码，只有总结才用 LLM**，避免模型算错数
3. 异常项自动创建 Task 待办（标题中文化：`[中] 门店名: 外卖占比下降`）
4. 把结构化信号喂给 LLM，要求 50 字以内总结关键发现；LLM 挂掉则用预格式化的异常清单兜底

**输出**：`data_analysis`（自然语言诊断）、`anomalies`（结构化异常列表）、`metrics`（预测/对比/排名原始数据，供报告使用）。

#### 节点 2：fetch_context（外部环境）

**做什么**：查 `external_factors` 表拿当日门店的外部信号——天气、节假日、周边活动、客流等级、影响程度。比如「雨天 + 配送延迟」会作为诊断依据注入后续策略。每条外部因素由 seed 按门店商圈特征生成（科技园店有发布会人流、景区店有节假日客流暴涨）。

#### 节点 3：rag_strategist（RAG 策略顾问）

**做什么**：
1. 判断查询类型决定检索源：代码类问题（含「代码/函数/报错」等关键词或文件后缀）走代码库 RAG；业务问题走 SOP/租户知识库
2. 构造检索 query（用户原问 + 诊断摘要拼接）
3. 执行检索管线（见 4.6 节），拿到 top 命中文档
4. 拼装 `SOP_CONTEXT` / `CODE_CONTEXT` 上下文块，调 LLM 生成策略建议——prompt 用中文、明确要求「3-5 条要点、200 字内、不输出思考过程」（英文长 prompt 会让 reasoning 模型过度思考导致超时，这是踩过的坑）
5. 顺手做风险评估的输入准备，保存引用文档列表（带重排元数据，前端渲染证据徽章）

**输出**：`strategy`（策略建议）、`rag_references`（引用列表）、`risk_assessment`（风险初评）。

#### 节点 4：risk_controller（风险控制）

**做什么**：读取风险评估结果，归一化为 `{risk_level, requires_approval, reasons, generation_mode}` 结构写入状态。评估方式两种：
- LLM 评估：把策略与预算给 LLM 判风险等级并给理由
- 规则引擎兜底：按预算阈值 + 方案具体性判断，LLM 挂掉时自动切换

注意：`requires_approval` 字段主要用于审批卡片展示；是否走审批门由意图路由决定（轻意图绕过，完整诊断流必经）。

#### 审批门节点：human_approval（HITL 核心，Phase 1 终点）

**做什么**：
1. 用 LLM 生成审批提案（策略摘要 + 预估成本 + 预期收益，100 字内，LLM 挂掉用固定模板兜底）
2. 创建 AgentApproval 审批单（status=pending，关联 trace_id）
3. 返回提案内容——工作流在此 END，主图到审批门为止

**路由上的关键事实**：走完整诊断流的查询必然停在审批门——这是结构性设计（Phase 1 图里 human_approval 后面没有边），审批不是「高风险才触发」的可选项。risk_controller 产出的风险等级与理由展示在审批卡片上作为决策依据。只有 knowledge_query / dashboard_query 这类轻意图在条件边上绕过审批门。

**暂停-恢复的完整实现分六步**（这是项目最核心的生产级设计）：

```
第 1 步 触发暂停
  hitl 节点生成提案，创建 AgentApproval 记录（status=awaiting）

第 2 步 状态序列化
  _save_graph_state() 遍历 AgentState 每个键值：
  JSON 可序列化的原样存；不可序列化的转字符串。
  整包存进 AgentTrace.graph_state 字段，trace 状态改为 awaiting_approval

第 3 步 前端呈现
  SSE 推 approval_required 事件，前端弹出审批卡片
  （策略摘要 + 批准/驳回按钮），流程在此停止

第 4 步 人工决策
  运营点击批准 → POST /api/agent/approve
  后端更新 approval 状态为 approved，同时创建营销活动草稿

第 5 步 恢复执行
  GET /api/agent/stream-resume?trace_id=xxx
  _load_graph_state() 反序列化恢复 AgentState
  编译一个只含「copywriter → report_generator」的 Phase 2 子图
  （因为前半段已经执行完，从断点继续即可）

第 6 步 续播
  Phase 2 子图放入独立线程执行，事件继续走 SSE 队列推给前端
  前端无缝续播剩余节点，最终收到 final_answer
```

**设计要点**：
- 恢复不重放已执行节点——断点续跑，省 token 也省时间
- 状态序列化对不可序列化值做字符串化兜底，保证任何节点组合都能暂停
- 审批记录独立成表（AgentApproval），与 trace 分离，方便审计「谁在什么时候批了什么」

#### Phase 2 节点：copywriter（文案生成，批准后执行）

**做什么**：
1. 调 `generate_campaign_copy` 工具生成五渠道文案：短信、小程序 Push、公众号推文、外卖平台标题、员工话术
2. 内层已经产出 LLM 级文案时（带 `generation_mode: llm` 标记）直接采用，**跳过外层二次润色调用**——早期版本内外两层各调一次 LLM，外层超时降级时会把降级提示拼进 JSON，产生脏数据
3. 输出统一为 JSON 结构，报告渲染时转成 Markdown 分渠道列表

#### 报告节点：report_generator（两个阶段共用）

**做什么**：把全流程产物拼装成结构化 Markdown 报告，固定章节：用户问题 → 数据诊断 → 外部因素 → SOP 引用 → 营收预测 → 周期对比 → 门店排名 → 自动告警 → 策略建议 → 风险与审批 → 可执行下一步 → 营销文案。所有 JSON 型数据（风险结构、文案结构、异常列表）先经过格式化函数转成人类可读的 Markdown 列表，绝不把原始 JSON 直接塞进报告。

#### 旁路节点

- **general_chat**：闲聊/无业务数据需求的问题直接 LLM 回答，不跑数据管线
- **data_editor**：自然语言改数。LLM 从「帮我加一个卖 30 块的提拉米苏」提取结构化 JSON（action: add_product + 参数），调 Write 层工具执行——写操作受权限门控（见 4.4）
- **skill_executor**：Skill 命中时的执行载体，调 Skill 的工具集与知识源完成垂直任务

#### 状态与消息流

每个节点执行完都会 `_append_message` 把摘要追加到 `messages` 列表——这是全程留痕的基础，报告生成与 trace 回放都依赖它。

### 4.4 SSE 实时流：前后端如何通信

Agent 执行是同步阻塞的（LangGraph 逐节点跑），但前端需要实时看到进度。实现用了「后台线程 + 异步队列」模型：

1. `run_agent_stream()` 创建一个线程安全队列 `queue.Queue()`，把 LangGraph 图放进 daemon 线程执行
2. 图的每个节点通过回调把事件（node_start / tool_result / thinking / approval_required...）推进队列
3. FastAPI 的异步生成器侧用 `asyncio.to_thread(queue.get)` 逐条取事件，yield 成 SSE `data:` 帧行
4. 图执行完推一个哨兵值结束流；异常走 `__error__` 特殊元组，前端收到 error 事件
5. HITL 暂停时流正常结束（前端弹审批卡），批准后另开 `/stream-resume` 续播

**为什么这么做**：LangGraph 节点是同步函数，直接在 async 上下文里跑会阻塞事件循环；队列模型把「同步执行」和「异步推送」解耦，任何节点耗时都不会卡住其他请求。

### 4.5 工具体系与五级权限门控

**工具清单**（21 个，OpenAI Function Calling 格式注册）：

```
Read 层     get_daily_summary / get_store_detail / list_all_stores / search_products
Analyze 层  detect_anomalies / analyze_sku_trends / forecast_metric / compare_periods
            / rank_stores / calculate_roi / check_external_factors
Retrieve 层 search_knowledge_base / search_agent_memory
Generate 层 generate_marketing_strategy / generate_campaign_copy / evaluate_strategy_risk
Write 层 ⚠️ create_anomaly_tasks / save_agent_memory / add_product / add_staff / add_store_metric
```

**权限门控的实现步骤**：

1. 每个工具声明所需权限等级（`PrivilegeLevel` 枚举，READ=1 → WRITE=5）
2. 全局上下文变量 `_privilege_ctx` 记录当前会话权限天花板（默认 RETRIEVE 层，即只读+检索）
3. 所有工具调用统一走 `execute_tool(name, args)`：先查工具所需等级与当前等级，**所需 > 当前直接抛 `PrivilegeEscalationError`**，调用方捕获后路由到 HITL 审批流程——而不是静默失败
4. 审批通过后 `set_privilege_level(WRITE)` 提权，Phase 2 子图里的写操作才被放行
5. ReAct Agent 与工作流共用同一套工具池和门控，行为一致

**设计意图**：让「Agent 想动数据」这个动作结构性绕不过人——即使 LLM 幻觉要删库，权限门控也会拦住并转人工。

#### Agent 表单系统（写操作的人机确认界面）

权限门控解决「能不能做」，表单系统解决「做得对不对」。自然语言写操作（新增/修改/删除商品、员工、门店指标、批量操作）在真正执行前会生成一张**结构化表单预览**：

1. **字段 Schema 驱动**：每类实体预定义字段清单（商品：门店/名称/品类/售价/成本/初始销量，含必填与最小值约束；员工与指标各有自己的 schema）——LLM 只负责把自然语言映射到字段，格式与校验由 schema 决定
2. **三类操作**：create / update / delete，关键词路由（「添加/新增」→ create，「修改/调整」→ update，「删除/下架/离职」→ delete）；删除类操作强制走二次确认
3. **预览-确认-提交三段式**：`/forms/preview` 生成表单（表单内容缓存 30 分钟，带 form_id）→ 前端 AgentFormCard 渲染可编辑表格 + 风险标签 → 用户核对后 `/forms/submit` 提交（带 confirm 标志），服务端按 form_id 取回缓存内容校验执行
4. **批量语义**：「把所有商品下架」会解析为对全量商品的目标标记（`__ALL_PRODUCTS__`），提交前表格里逐行可见，避免误伤
5. 提交带 user_id 审计——谁在什么时候通过表单改了什么有迹可循

### 4.6 Skill 插件系统

**定位**：把垂直场景做成即插即用的「小 Agent」，命中触发词后绕过通用管线快速出结果。

**Skill Schema 契约**（`skills/schema.py`，dataclass 定义）：

| 字段 | 说明 |
|---|---|
| `intent_triggers` | 中文触发词列表，命中即路由进该 Skill |
| `required_tools` | 声明需要的工具（用于权限预检） |
| `knowledge_sources` | 专属 Qdrant collection 名（知识隔离） |
| `workflow_config` | LangGraph 子图结构（nodes/edges/entry） |
| `output_format` | 输出结构描述，前端据此适配渲染 |
| `build_subgraph` | 可选工厂函数，注册时编译子图 |

**注册与执行步骤**：
1. Skill 模块被 import 时构造 `SkillSchema` 并调 `SkillRegistry.register()` 自动注册（import 即注册，无需配置文件）
2. 用户提问 → `match_intent()` 关键词匹配（分析意图保护正则先过滤，防止复杂问题被劫持）
3. 命中 → intent_router 设置 `active_skill`，skill_executor 节点按 Skill 声明调它的工具与专属知识库
4. 输出按 `output_format` 结构返回

**内置两个 Skill**：
- **review_reply 差评回复**：触发词「差评/投诉/难吃/态度差…」；流程 = 检索差评响应 SOP（专属 collection）→ LLM 生成专业回复 + 内部处理建议
- **store_health 健康度诊断**：触发词「营收下降/生意不好/健康度…」；流程 = 采集多维 BI 数据 → LLM 归因分析 → 输出改善建议

**扩展一个新 Skill 的步骤**：新建模块 → 定义 SkillSchema（触发词/工具/知识源）→ 实现执行函数 → import 注册。不需要动路由和前端代码。

### 4.7 RAG 检索管线

**三级知识源**：

| 层 | 内容 | 存储 |
|---|---|---|
| 公共 SOP | 8 份内置经营手册（退单治理/雨天外卖/高毛利策略/差评响应/新店开业/节假日营销/低客流恢复/本地活动营销） | `realkeeper_knowledge` collection |
| 租户文档 | 用户上传的 PDF/DOCX/TXT/MD | `tenant_knowledge_documents` 表 + 独立 collection |
| 代码库 | tree-sitter AST 解析的函数/类（支持 Python/JS/Java，可选依赖缺失时自动降级关键词） | 独立 collection |

每个 Skill 还有自己的专属 collection——**知识按租户和场景隔离，互不污染**。

**检索管线五步**（升级后的完整版）：

```
第 1 步 并行双通道召回
  向量通道：Qdrant 语义检索（bge-large-zh-v1.5 嵌入），取 top8
  关键词通道：分词后全文匹配打分排序，取 top8
  两通道用线程池同时跑，任一通道失败静默返回空列表

第 2 步 RRF 融合
  每个文档得分 = Σ 各通道 1/(60 + rank)
  向量通道是 chunk 级、关键词是文档级，按 source+title 合并去重，
  命中通道记入 channels 字段（前端徽章展示用）

第 3 步 CrossEncoder 重排
  bge-reranker-base 对 (query, snippet) 逐对打分
  按分数重排，取 top_k 返回
  重排器加载失败或预测异常 → 保留 RRF 顺序（静默降级）

第 4 步 结果标注
  每条结果带 reranked / rerank_score / channels 元数据
  前端引用卡片渲染「RRF+Rerank 0.99」徽章，悬停展示完整链路

第 5 步 缓存
  结果整体缓存 5 分钟（Redis，无 Redis 时内存），减少重复检索
```

**效果数据**（20 题 SOP 评测集，`python -m app.tests.eval_rag_ab` 可复现）：

| 指标 | 仅 RRF 融合 | RRF + 重排 |
|---|---|---|
| Recall@1 | 50% | **90%** |
| Recall@3 | 85% | **100%** |
| MRR | 0.667 | **0.942** |
| 平均延迟（CPU） | 0.23s | 1.03s |

换更强模型（如 `bge-reranker-v2-m3`）只需改一行配置。

**检索调试与知识上传 API**：

- `POST /api/rag/search`：直接测检索管线（不入缓存），返回每条命中的通道与分数——调检索质量不用跑完整 Agent
- `POST /api/rag/code-search`：代码索引检索测试
- `POST /api/rag/upload`：上传文档/代码文件（PDF/DOCX/TXT/MD/代码后缀白名单），自动提取文本、判断类型（代码走 AST 索引，文档走重嵌入），入库 Qdrant 对应 collection
- `GET /api/rag/documents` / `DELETE /api/rag/documents/{id}`：知识文档管理与删除（同步清理向量）
- 租户侧另有独立的 `tenant_knowledge` 上传/列表/删除接口（PDF 用 pypdf 提取、DOCX 解析，按租户 ID 隔离 collection）

以上均为 API 能力（当前前端无上传入口，可用 curl / OpenAPI 文档调用）。

### 4.8 可观测性：Trace、SSE、成本治理

**Trace 持久化**：
1. 运行开始即创建 trace 记录（trace_id + 用户问题 + status=running）
2. 每个节点的事件（node/thinking/tool_result/duration）追加进 `steps_json`
3. 结束时写 `final_answer` 与最终状态（completed/failed/awaiting_approval）
4. 前端可按 trace_id 回放完整步骤（`/replay/{trace_id}`），也可删除

**SSE 流式**：见 4.3 节。事件粒度到「每个工具调用」——前端能看到「正在调用 detect_anomalies…」级别的实时反馈。

**成本治理**（`deepseek_client.py`）：
1. 每次调用前检查会话累计费用，超过 `AGENT_BUDGET_YUAN`（默认 ¥0.50）直接拒绝请求，绝不超支
2. 响应后从 `usage` 提取真实 token 数计费并打印日志——不估算，按 API 实报记账
3. 默认模型为 DeepSeek Flash。thinking token 会先消耗 max_tokens 配额：检测到 `finish_reason=length` 且内容为空时自动按 2 倍扩大配额重试（上限 4000），避免静默降级到兜底文案；超时上限同步放宽到 90 秒
4. 全链路兜底：LLM 超时/失败时每个节点都有规则引擎降级输出，管线永不中断，报告永不空白

**Agent 基准评测**（`python -m app.scripts.benchmark_agent`）：

四维量化 Agent 整体质量，输出 Markdown 报告并落盘 `logs/benchmark.json`：

1. **意图分类准确率**：多组典型问题过 intent_router，统计分类正确率
2. **工具调用成功率**：各权限层的代表工具真实执行，验证参数校验与返回结构
3. **RAG 命中率**：SOP 测试问题检索，验证正确文档进入 top 结果
4. **响应时间**：端到端延迟采样

**评测脚本全家福**（四个，各司其职）：

| 脚本 | 测什么 |
|---|---|
| `app/tests/eval_rag_ab.py` | RRF 与 RRF+重排的 A/B 对比（README 数据来源） |
| `app/tests/eval_rag.py` | 基础召回指标（Recall@K / Precision@K / MRR） |
| `app/tests/eval_rag_detail.py` | 逐题诊断：每道题正确答案的实际排名 |
| `app/scripts/benchmark_agent.py` | Agent 四维基准（意图/工具/RAG/时延） |

加上 `@track_performance` 把每次 Agent 运行的耗时与命中率写进 `logs/agent_performance.log`，形成「上线前基准 → 线上运行留痕 → 改动后回归对比」的完整评测闭环。

### 4.9 ReAct Agent

独立引擎（`/stream-react`），与工作流的区别：

- **工作流**：结构固定，节点顺序由图定义，适合「诊断-策略-审批」这种确定流程
- **ReAct**：LLM 拿到工具清单后自主决定「下一步调什么工具」，循环执行 思考 → 行动 → 观察结果 → 再思考，直到能回答为止；支持多轮对话历史传入

两者共享工具池、权限门控、SSE 流式与 trace 持久化。简单数据问题（「昨天营收多少」）ReAct 一两轮工具调用就能答完，不需要跑 11 个节点。

**实现细节**：

- **多轮对话**：前端把之前的消息组装成 `history: [{role, content}]` 随请求传入，LLM 带着上下文理解「那静安店呢」这类追问
- **安全上限**：`MAX_ITERATIONS = 12` 防止工具调用死循环；单次工具结果截断 3000 字符防止上下文膨胀
- **演示兜底**：无 API key 时返回预置的演示回答，页面依旧可演示

### 4.10 MCP 协议扩展

**做什么**：让 Agent 能调用外部 MCP Server 的工具，演示标准协议扩展能力。

**实现步骤**：
1. 配置 `MCP_SERVERS` 环境变量（JSON 数组，声明 server 名与启动命令）
2. 后端启动时拉起子进程，通过 stdio 用 JSON-RPC 握手，`tools/list` 拉取工具清单
3. `mcp_tools_to_agent_schemas()` 把 MCP 工具描述转换成 OpenAI Function Calling 格式，注册进 `TOOL_MAP`——之后 LLM 像调内置工具一样调 MCP 工具
4. 内置演示：Filesystem MCP（4 个文件操作工具）+ SQLite MCP（3 个查询工具）；未配置时用内存实现兜底，功能不缺失

### 4.11 场景实战：七个真实问题在 Agent 里的完整旅程

用真实问题逐步走流程。每个步骤标注：节点做什么、工具/LLM 的输入输出、状态变化、前端收到的事件。以下输出均来自真实运行记录。

---

#### 场景 1（主力路由）：「深圳南山店最近为什么退单率高？给出整改建议」（门店=南山店）

**路由判定**：Skill 触发词「退单」虽然命中，但分析意图保护正则识别出「为什么/率/建议」→ 跳过快车道 → LLM 意图分类返回 `anomaly_diagnosis` → 走完整诊断流水线。

**Phase 1 逐步执行**：

| 步骤 | 节点 | 发生了什么 | SSE 事件 |
|---|---|---|---|
| 1 | intent_router | LLM 分类 → `anomaly_diagnosis`，需要 detect_anomalies + compare_periods | thinking「识别为：anomaly_diagnosis」 |
| 2 | data_analyst | 调 detect_anomalies 返回 `[{"store_name":"深圳南山店","type":"refund_spike","severity":"high","evidence":"退单率升至6.00%"}]`；再调 SKU 趋势/成本/预测/对比/排名；LLM 总结：「南山店退单率升至6%；桂花冷萃涨26%毛利77%；轻食甜品高退单；抽佣率6.3%环比降10.1%」 | tool_result（诊断摘要） |
| 3 | fetch_context | 查外部因素表：`门店3: 企业团购与峰值配送压力增加; 天气:多云; 活动:科技园发布会密集; 影响:medium` | tool_result（外部环境） |
| 4 | rag_strategist | 检索知识库，RRF+重排命中「退单率治理 SOP」（rerank 0.99）+「雨天外卖 SOP」；LLM 基于 SOP 生成策略：①轻食甜品包装加固与出品抽检 ②桂花冷萃价格回调或搭售 ③每日复盘退单 Top5 原因 ④高峰/雨天防洒漏与超时安抚 ⑤停推低毛利 SKU | rag_reference（引用卡片）+ thinking（策略） |
| 5 | risk_controller | LLM 评估：`{"risk_level":"medium","requires_approval":true,"reasons":["预算 ¥2000 处于边界，方案信息缺失"]}` | thinking（风险等级 🟡 中） |
| 6 | human_approval | LLM 生成审批提案：「即日核查临时采购及低毛利 SKU，首屏/话术主推高毛利品…」；创建审批单 → **工作流暂停，状态全量落库** | approval_required（弹审批卡片）→ end |

**人工批准** → `POST /api/agent/approve` → approval 置 approved + 创建活动草稿。

**Phase 2 恢复执行**（stream-resume）：

| 步骤 | 节点 | 发生了什么 |
|---|---|---|
| 7 | copywriter | 从断点恢复状态，生成五渠道文案（短信/Push/公众号/外卖标题/员工话术），落地为活动草稿 |
| 8 | report_generator | 汇总输出最终报告：数据诊断（自然语言）→ 外部因素 → SOP 引用 → 营收预测 → 周期对比 → 排名 → 告警 → 5 条策略要点 → 风险结构化列表 → 五渠道文案列表 |

前端全程：管线图 8 个节点依次点亮 → 审批卡片 → 批准后继续点亮 → Markdown 报告渲染。

---

#### 场景 2（Skill 快车道）：「帮我回复这条差评：等了 40 分钟才上菜，态度还差」

**路由判定**：触发词「差评」命中 review_reply，无分析意图词 → Skill 快车道，不进工作流。

**执行四步**（插件内部小流水线）：
1. `_analyze_review`：LLM 提取结构化信息 `{"complaint_type":"速度/服务","severity":"高","needs_escalation":true}`（LLM 失败兜底为「其他/中」）
2. `_match_sop`：按投诉类型查策略表——速度类 →「道歉 + 解释高峰期 + 推荐错峰 + 赠饮品券」，服务类 →「道歉 + 已约谈员工 + 加强培训」
3. `_generate_reply`：LLM 按策略生成专业回复文案（max_tokens=400，失败兜底固定致歉模板）
4. `_format_output`：组装「投诉分析 + 匹配策略 + 建议回复 + 内部处理建议」结构化输出

**前端**：1 个 final_answer 事件，秒级返回。不取数、不审批、不生成活动。

---

#### 场景 3（Skill 快车道）：「国贸店最近的经营状况怎么样？」

**路由判定**：触发词「经营状况」命中 store_health 插件。

**执行四步**：
1. `_collect_data`：调 get_daily_summary / detect_anomalies / compare_periods / rank_stores 采集多维 BI 数据
2. `_diagnose`：LLM 归因分析（600 tokens 预算，失败兜底「数据不足」）
3. `_generate_suggestions`：LLM 生成改善建议（500 tokens，兜底固定建议）
4. `_format_report`：输出完整健康度报告

---

#### 场景 4（直答）：「你好，你能做什么？」

**路由判定**：LLM 意图分类 → `general_chat`。

**执行**：general_chat 节点单次 LLM 调用介绍平台能力 → END。不取数、不检索、不审批。前端一个 final_answer。

---

#### 场景 5（写操作 + 表单确认）：「帮我加一个卖 30 块的提拉米苏」

**路由判定**：关键词「添加」→ `data_management` → data_editor 节点。

**执行**：
1. LLM 从自然语言提取 `{"action":"add_product","params":{"name":"提拉米苏","price":30,"category":"甜品"}}`
2. 调 Write 层工具 `add_product`（权限门控：Write=5 > 默认 RETRIEVE=3，越权抛 PrivilegeEscalationError 路由人工确认）
3. 前端弹 **AgentFormCard 表单**做二次确认（名称/价格/分类预填，用户可改），提交才真正入库
4. END，返回执行结果

**设计意图**：写操作「权限门控 + 人工表单确认」双保险，LLM 幻觉也写不进数据库。

---

#### 场景 6（知识问答）：「退单率超过多少算异常？」

**路由判定**：关键词「sop/知识/怎么处理」类 → `knowledge_query`。

**执行**：rag_strategist 检索 SOP（跳过取数与审批）→ LLM 基于检索到的《退单率治理 SOP》回答（如「连续 3 天高于 3% 即为异常」）→ report_generator 简版输出 → END。

---

#### 场景 7（纯数据）：「对比所有门店近 7 天营收表现并给出排名」

**路由判定**：「对比/排名」→ `data_query` → 完整流水线。

**执行**：data_analyst 调 compare_periods + rank_stores（杭州西湖 266,867 > 北京国贸 225,170 > 深圳南山 191,632）→ 后续与场景 1 相同（外部环境 → RAG → 风险 → 审批 → 报告）。

---

#### 补充：dashboard_query 直达分支

`data_analyst` 后有一个预留直达分支：意图为 `dashboard_query` 时跳过外部环境/RAG/审批直接出报告。当前意图枚举尚未产出该值，属于为「纯数据汇总场景」预留的扩展点。

---

### 4.12 SSE 事件协议（前端契约）

| 事件 type | 携带字段 | 前端行为 |
|---|---|---|
| `agent_start` | trace_id, content(用户问题) | 创建会话气泡，初始化管线图 |
| `node_start` | node | 管线图对应节点点亮为「执行中」 |
| `thinking` | node, content, duration_ms | 节点下展示 LLM 思考/分类摘要 |
| `tool_result` | node, content, anomalies | 展示工具返回（数据/外部环境），anomalies 渲染告警 |
| `rag_reference` | references[]（含 rerank 元数据） | 渲染引用卡片 + RRF+Rerank 徽章 |
| `approval_required` | approval_id, proposal, estimated_cost | 弹审批卡片（批准/驳回按钮） |
| `approval_update` | 状态变更 | 更新审批卡状态 |
| `final_answer` | content(完整 Markdown), done | 渲染最终报告 + 复制/下载按钮 |
| `error` | content | 红色错误提示，trace 置 failed |
| `end` | awaiting_approval? | 流结束；awaiting_approval=true 时保持审批卡等待 |

每个事件统一带 `trace_id / node / done / duration_ms`，trace 步骤按相同结构落库支持回放。

### 4.13 AgentState 全字段表（状态里有什么）

| 字段 | 写入节点 | 内容 |
|---|---|---|
| user_query / query / trace_id / store_id / date_range | 入口 | 请求上下文 |
| intent / tools_needed | intent_router | 意图分类结果 |
| active_skill / skill_knowledge_sources | intent_router | 命中的 Skill 与知识源 |
| data_analysis / diagnosis / anomalies / metrics | data_analyst | BI 诊断产物 |
| external_context | fetch_context | 外部环境文本 |
| strategy / retrieved_docs / rag_references | rag_strategist | 策略与引用 |
| risk_assessment | rag_strategist / risk_controller | 风险结构 |
| hitl_proposal / approval_id / approval_status / hitl_approved | human_approval / resume | 审批信息 |
| campaign_copy / copy / execution_result | copywriter / approve | 文案与活动落地 |
| final_report | report_generator / general_chat | 最终输出 |
| messages | 所有节点 | 全程消息留痕（trace 回放的数据源） |

HITL 暂停时整个状态按「JSON 可序列化原样存、其余转字符串」的策略全量落库，恢复时反序列化继续。

### 4.14 LLM 调用点清单（成本与提示词治理）

一次完整诊断流共 7 次 LLM 调用（另有 Skill 内 4 次）：

| 调用点 | 用途 | 要点 | 兜底 |
|---|---|---|---|
| intent_router | 意图分类（JSON） | 只返回 JSON 的强约束 prompt | 关键词规则分类 |
| data_analyst | 信号总结（50 字约束） | 数据计算在代码、只让 LLM 写总结 | 预格式化异常清单 |
| rag_strategist | 策略生成 | 中文 prompt + 3-5 条要点 + 200 字内（防 reasoning 过度思考超时） | 检索上下文透传 |
| risk评估 | 风险等级判定 | 输出结构化风险 JSON | 预算阈值规则引擎 |
| human_approval | 审批提案（100 字） | 摘要式提案 | 固定提案模板 |
| copywriter | 五渠道文案（JSON） | 内层工具已产 LLM 文案时跳过本调用 | 模板文案 JSON |
| report_generator | 直答/数据编辑提取 | data_editor 提取结构化 JSON | 解析失败报错给用户 |

治理机制：会话预算熔断（默认 ¥0.50，超限拒绝请求）→ reasoning 截断自动扩容重试（2x，上限 4000）→ 每次调用按 API 实报 token 计费并打日志 → 全部调用点有规则兜底，管线永不中断。

#### LLM 客户端的完整能力面

除上表的同步 `chat` 外，客户端还提供：

- **`chat_with_tools`**：Function Calling 专用入口——传工具清单，返回消息与结构化 tool_calls，ReAct 引擎的多轮循环建立在它之上
- **`chat_stream` / `chat_stream_sse`**：流式输出（预留能力，当前业务走同步调用 + SSE 事件流组合）
- **请求级配置覆盖**：`set_request_context(api_key, base_url, model)` 允许前端 Settings 页传入用户自己的 API key、接入地址与模型选择，**按请求生效**（用完即清，不污染其他会话）——项目从「绑死 DeepSeek 服务端配置」变成「每个用户可带自己的模型配置」
- **模型别名映射**：deepseek-chat/v3 等别名归一到 DeepSeek Flash，deepseek-v4/v4-pro 归一到 V4 Pro，r1/reasoner 归一到 R1；前端默认选 DeepSeek Flash，下拉框带各模型适用场景说明

---

## 5. 数据与演示环境

### 5.1 演示数据生成

启动时若库为空（或 `FORCE_RESEED_DEMO=true`）自动生成：

- 4 家风格化门店（北京国贸/上海静安/深圳南山/杭州西湖），各有商圈特征与经营剧情（静安店近 7 天雨天营收下滑、南山店退单率飙升、西湖店节假日毛利率下滑）——保证 AI 诊断有真实故事可讲
- 每店 90 天每日指标：营收/订单/毛利/退单率/外卖占比/净利（净利率按餐饮真实水平 ~14.5% 生成：毛利扣人工 22%/房租 12%/杂项 8%/平台抽佣）
- 每店每天 10 个真实 SKU 的销量快照（生椰拿铁/桂花冷萃/冰美式/提拉米苏等，带定价与单位成本）
- 外部因素（天气/节假日/活动）、营销活动与效果、SOP 文档、门店员工、Agent 记忆
- 静安店经营剧情故意与 AI 诊断联动：问「静安店为什么营收下滑」，AI 能从数据里挖出雨天+配送因素

### 5.2 测试体系与数据隔离

pytest 运行在独立数据库（`test_realkeeper.db`）且禁用 seed——API 测试创建的任何记录都不会污染演示库。这是修过的真实事故：早期测试直接写 demo 库，跑一遍测试就多出 39 家「Test Store」。

**13 个测试文件按模块分层**：

| 层 | 测试文件 | 覆盖 |
|---|---|---|
| Agent 节点 | test_graph_nodes | 工作流节点、路由逻辑、RAG 检索 |
| 权限 | test_privilege | 五级权限门控与越权拦截 |
| Skill | test_skill_registry / test_skill_routing | 注册发现、匹配、路由集成 |
| 工具 | test_tools | BI 查询、异常检测、分析类工具 |
| LLM 客户端 | test_deepseek_client | 降级、预算熔断、费用追踪 |
| MCP | test_mcp_client / test_mcp_adapter | 内存兜底客户端与工具适配 |
| 数据清洗 | test_data_cleaning | 导入清洗与字段映射 |
| API/SSE | test_api_mvp / test_api_async | 业务路由、SSE 流式、审批流转 |
| 契约 | test_agent_refactor_contracts | 重构后行为契约 |
| 数据 | test_mock | seed 数据生成与查询 |

---

## 6. 技术栈速览

| 层 | 选型 |
|---|---|
| 前端 | Vue3 + Vite + Tailwind CSS + ECharts，中英双语切换 |
| 后端 | FastAPI + LangGraph + Uvicorn，76 个 API 路由 |
| Agent | LangGraph 工作流（11 节点）+ ReAct 双引擎 + Skill 插件 + HITL 审批 |
| RAG | Qdrant + bge-large-zh-v1.5 嵌入 + bge-reranker-base 重排 + RRF 融合 |
| LLM | DeepSeek Flash，预算熔断 + 用量审计 + 多级降级 |
| 数据 | MySQL 8 + Redis 缓存（可选，内存兜底） |
| 扩展 | MCP 客户端（JSON-RPC over stdio） |

---

## 7. 目录导航

```
backend/
  app/agents/graph.py          # LangGraph 工作流（11 节点 + HITL + SSE）
  app/agents/react_agent.py    # ReAct 引擎
  app/agents/tool_schemas.py   # 21 工具 + 五级权限门控
  app/agents/toolkit/          # 工具实现（BI 计算/异常检测/任务创建）
  app/agents/nodes/            # 工作流节点实现
  app/skills/                  # Skill 插件（schema/registry/review_reply/store_health）
  app/mcp/                     # MCP 客户端
  app/services/rag_service.py  # 双通道召回 + RRF + 重排
  app/services/deepseek_client.py  # LLM 客户端（预算/重试/降级/流式/工具调用）
  app/services/agent_forms.py      # Agent 表单（写操作预览/确认/提交）
  app/services/tenant_knowledge_service.py  # 租户文档解析（PDF/DOCX）
  app/core/observability.py        # 请求追踪中间件与滚动指标
  app/core/performance.py          # @track_performance 性能落盘
  app/core/rate_limit.py           # 滑动窗口限流
  app/api/agent_import.py          # 智能数据导入（AI 语义映射）
  app/api/admin.py                 # 演示数据一键重置
  scripts/generate_mock_data.py    # 演示数据生成
  scripts/benchmark_agent.py       # Agent 四维基准评测
  app/tests/eval_rag_ab.py     # 检索 A/B 评测（可复现 README 数据）
docs/
  knowledge/                   # 8 份 SOP 经营手册（RAG 语料）
  OPTIMIZATION_LOG.md          # 优化迭代实录（问题→方案→数据→踩坑）
frontend/src/views/            # 11 个视图（8 业务页 + Landing/Login/Register）
frontend/src/composables/useAgentAnalysis.js  # Agent 交互与 SSE 解析
```

---

## 8. 快速上手

```bash
# 后端（首次会自动生成演示数据；无 API key 也能跑，LLM 输出走规则兜底）
cd backend
uv sync                                    # 或 pip install -r requirements.txt
uvicorn app.main:app --port 8001

# 前端
cd frontend
npm install
npm run dev        # http://localhost:3000

# 登录（登录页可一键填入）
real@realkeeper.dev / Demo123456!

# 检索 A/B 评测（可选，需 RAG_VECTOR_ENABLED=true，首次下载重排模型）
cd backend && python -m app.tests.eval_rag_ab
```
