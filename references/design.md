# Unicorn Scout V0.1 设计说明

## 1. 一条分界线

```
            Agent（Claude Code / Codex）                         脚本（Python 标准库，离线）
  ┌───────────────────────────────────────────┐        ┌──────────────────────────────────────────┐
  │ 读网页：用宿主已有的浏览器工具            │ JSON   │ 规范化、去重、增量、断点                  │
  │ 语义判断：JD 要求 ↔ 经历证据              │ ─────▶ │ 硬性条件规则、分数与分档计算              │
  │ 写作：招呼语、跟进、回复、简历要点        │        │ 证据核对（引文必须逐字出自 JD / 事实）    │
  │ 与用户对话：展示原文、取得确认            │ ◀───── │ 发送闸门、授权、去重、限额、发送日志      │
  └───────────────────────────────────────────┘ packet │ 状态机、调度器、DOCX/PDF 渲染、SQLite     │
                                                        └──────────────────────────────────────────┘
```

- 脚本**不联网、不驱动浏览器、不调用任何大模型**。所以它不需要 Cookie、密钥，也不可能替用户发消息。
- Agent **不直接读写数据库**。它拿到的是“packet”（只含当前任务需要的 JD 与最相关的几条事实），交回的是带引文的 JSON。
- 语义判断归模型，**能被机械验证的部分全部由代码验证**：引文是否逐字存在、数字是否出自事实、是否已确认、是否重复、是否在授权内。

## 2. 模块边界

| 模块 | 文件 | 负责 | 不负责 |
|---|---|---|---|
| core | `scoutlib/core.py` | 私有目录、配置合并、SQLite schema、北京时间、状态机与审计事件 | 业务规则 |
| text | `scoutlib/text.py` | 规范化、模糊相似度、薪资/学历/经验/届别/实习条款解析、不可信文本清洗与注入模式、数字与承诺检查 | 语义理解 |
| library | `scoutlib/library.py` | 事实单元的导入、版本、确认、检索 | 生成任何表述 |
| taxonomy | `scoutlib/taxonomy.py` | 职能词库：岗位名称 ↔ 职能、模糊检索、相似扩展、学习新名称、权重 | 判断岗位是否合适 |
| discovery | `scoutlib/discovery.py` | 搜索计划、关键词扩展、卡片入库与去重、JD 保存、停机闩锁 | 打开网页 |
| matching | `scoutlib/matching.py` | 硬性条件三态规则、匹配 packet、证据核对、算分与分档、意向等级 | 给各维度打分（模型给） |
| company | `scoutlib/company.py` | 公司研究的来源分类校验、按已知项计分、公司规则 | 查资料 |
| outreach | `scoutlib/outreach.py` | 草稿校验、审批、授权、发送闸门与发送日志 | 写文案、点发送 |
| followup | `scoutlib/followup.py` | 跟进资格、时间计算、`tick` 调度、现场复查后的认领、失败处理 | 发送 |
| responses | `scoutlib/responses.py` | 回复入库、关联岗位、关键词预分类、状态联动 | 回答招聘者 |
| resume | `scoutlib/resume.py`、`docrender.py` | 计划校验、DOCX/PDF、对应表、修改说明、版本与复核状态 | 选择与改写（模型做） |
| feedback | `scoutlib/feedback.py` | 偏好学习：职能权重、公司规则、拒绝原因、措辞备注、用户改稿 | 修改事实库 |
| report | `scoutlib/report.py` | `status`（续跑点）、岗位清单、单岗位历史 | — |

六个子 Skill 与模块的对应：

| 子 Skill | 用到的命令组 |
|---|---|
| experience-library | `library` |
| job-discovery | `taxonomy` `discovery` `match` `report` |
| company-research | `company` |
| job-outreach | `outreach` `followup` |
| response-monitor | `response`（回复草稿走 `outreach`） |
| resume-tailoring | `resume` |

## 3. 数据结构（SQLite，单文件 `scout.db`，WAL）

每条命令是一个事务：成功才提交，任何错误整体回滚。时间一律 ISO-8601、固定 `+08:00`。

| 表 | 内容 | 关键字段 |
|---|---|---|
| `facts` | 经历事实单元 | `id` `kind` `title` `org` `role` `start_date` `end_date` `status` `parent_id` `body(JSON)` `source` `confirmed` `retired` |
| `fact_revisions` | 事实的历史版本 | `fact_id` `snapshot` `replaced_at` |
| `functions` / `titles` | 职能词库 | 职能：`duties` `skills` `related` `weight`；名称：`title` `function_id` `source` `seen` |
| `search_runs` | 每一次搜索 | `keyword` `city` `function_id` `source` `parent_id` `status` `result_count` `new_count` |
| `companies` | 公司 | `name_norm` `industry` `size` `stage` `research(JSON)` `score` `coverage` `rule` |
| `jobs` | 岗位（见下） | — |
| `job_sources` | 岗位由哪次搜索发现 | `job_id` `run_id` |
| `matches` | 每次匹配结果（保留历史） | `job_id` `jd_hash` `payload(JSON)` `score` `tier` |
| `messages` | 发出与收到的每条消息 | `direction` `kind` `text` `original_text` `fact_ids` `basis` `status` `category` `mode` `grant_id` `text_hash` 各时间戳 |
| `grants` | 发送授权 | `statement` `scope` `kinds` `max_sends` `used` `expires_at` `revoked_at` |
| `resumes` | 定制简历版本 | `job_id` `version` `lang` `trigger` `plan` 四个文件路径 `status` `review_note` |
| `feedback` / `learned` | 反馈记录与学到的偏好 | 与 `facts` 分表管理 |
| `events` | 审计：每一次状态变化 | `entity` `entity_id` `field` `old` `new` `actor` `note` `ts` |

`jobs` 的字段分组：

- 原始信息：`id` `url` `title` `company` `salary_raw` `city` `district` `experience_req` `degree_req` `tags` `recruiter_name/title/active` `jd_text` `jd_hash` `jd_fetched_at`
- 解析值：`salary_min/max/unit/months` `job_type`
- 去重：`dup_key` `dup_of`
- 流水线：`stage`（discovered → detailed → prefiltered → matched）`prefilter_status` `hard_checks` `missing_info` `function_id` `score` `tier` `tier_reason` `core_duties`
- 沟通：`app_status` `closed` `interest_level` `first_contact_at` `last_recruiter_reply_at` `last_checked_at`
- 跟进：`follow_up_eligible_at` `scheduled_follow_up_at` `follow_up_message` `follow_up_count` `follow_up_status` `cancellation_reason`，以及调度用的 `follow_up_attempts` `follow_up_next_attempt_at` `follow_up_claimed_at`

事实单元 `body` 内的列表字段：`responsibilities` 职责、`actions` 实际完成的工作、`methods` 技术与方法、`outcomes` 成果、
`metrics[{text, verifiable_by}]` 可核实的量化指标、`function_tags` 职能标签、`skills` 相关技能、`target_roles` 适用岗位、`links`。

岗位 ID：URL 形如 `zhipin.com/job_detail/<id>.html` 时取 `<id>`；没有 URL 时取 公司+岗位名+城市 的哈希（`h_…`）。
入库前去掉 URL 里的 `securityId`、`lid` 等跟踪参数。同公司、同岗位名、同城市且薪资相同的重复发布记为 `dup_of`，不重复处理。

## 4. 状态机

所有状态变更都经过 `Ctx.set_state`：不在表里的跳转被拒绝（`bad_transition`），每次变更写入 `events`。

**沟通状态 `jobs.app_status`**

```
not_contacted ─▶ drafted ─▶ approved ─▶ contacted ─┬▶ replied ─────────┬▶ resume_sent ─▶ interviewing ─▶ offer
                                                   ├▶ resume_requested ─┘
                                                   ├▶ interviewing
                                                   └▶ rejected（终态）          任意阶段 ─▶ withdrawn（终态）
```

**消息 `messages.status`**

```
draft ─▶ approved ─▶ sending ─┬▶ sent（终态）
  │          │                ├▶ failed ─▶（requeue）draft / approved
  │          │                └▶ needs_verify ─▶ sent / failed
  └──────────┴▶ rejected / superseded（终态）            收到的消息：received
```

`draft → sending` 只在有覆盖它的授权时允许；否则必须先 `approved`。

**跟进 `jobs.follow_up_status`**

```
none ─▶ scheduled ─▶ due ─┬▶ awaiting_review ─▶ due（用户批准后）
                          └▶ sending ─┬▶ sent（终态，每岗位一次）
                                      ├▶ retry_wait ─▶ due（24 小时后）/ failed
                                      └▶ needs_verify ─▶ sent / retry_wait / failed
scheduled / due / awaiting_review / retry_wait / needs_verify ─▶ cancelled ─▶ scheduled（仅当重新符合条件）
```

取消原因 `cancellation_reason`：`recruiter_replied` `recruiter_rejected` `job_closed` `user_cancelled` `user_withdrawn`
`user_not_interested` `not_priority` `not_in_authorized_scope` `same_recruiter` `status_changed` `max_reached` `max_attempts`。

**简历 `resumes.status`**

```
requested ─▶ pending_human_review ─┬▶ approved ─▶ sent
                                   ├▶ rejected
                                   └▶ superseded（有了新版本）
```

**分档 `jobs.tier`**（由代码决定，顺序即优先级）

1. 任一硬性条件 `fail`、公司被屏蔽、岗位关闭、用户不感兴趣 → `excluded`
2. `must_know` 的硬性条件未知，或匹配时列出了 `missing_info` → `pending`
3. 匹配分 ≥ `recommend_min` → `recommended`（已研究且公司分 < `company_min` 时降为 `potential`）
4. 匹配分 ≥ `potential_min` → `potential`
5. 否则 `excluded`

匹配分 = Σ(权重 × 维度分) ÷ (5 × Σ权重) × 100，维度：职责 30、技能 25、已有经历 25、可迁移能力 10、成长性 10（可配置）。
学历、毕业时间、地点、到岗、实习周期这些硬性条件**不进分数**，单独三态处理。

## 5. 调用方式

- 宿主加载主 `SKILL.md`（唯一注册的 Skill），它按用户意图让 Agent 再读取一个子 Skill 文件——子 Skill 的正文只在用到时才进入上下文。
- Agent 通过 `python3 scripts/scout.py <组> <动作> [--选项 值] [--file 载荷.json]` 调用脚本；输出恒为一个 JSON 对象；
  业务拒绝退出码 2（`{"ok": false, "error": "<代码>", …}`），内部错误退出码 1。
- 载荷从文件或 stdin 读取，命令行只接受各命令签名里声明过的选项，未知选项直接报错。
- `scout status` 是会话入口与断点续跑点；`scout help` 是命令清单。
- 测试与演示在进程内调用同一个 `scout.run(argv, home, payload)`，与命令行行为一致。
- 环境变量：`UNICORN_SCOUT_HOME`（私有目录）、`SCOUT_NOW`（覆盖当前时间，测试用）、`SCOUT_DEBUG`（内部错误时打印堆栈）。

## 6. 省 Token 与增量

- 卡片级硬性条件淘汰：标题/城市/经验/学历/公司已不符合的岗位不再访问详情页。
- 两阶段：规则先筛，模型只看通过的；`match packet` 截断 JD（`max_jd_chars`）并只附最相关的 `facts_per_job` 条事实。
- JD 以哈希判断是否变化；未变化的不重新匹配。搜索按关键词+城市记录，`rerun_after_days` 内不重复规划。
- `discovery ingest` 只返回新增岗位；报告写文件，默认不回显全文。

## 7. V0.1 的边界（如实说明）

- **没有在真实 BOSS直聘 页面上运行过**：页面读取完全由宿主浏览器工具完成，`references/browser-playbook.md` 是操作指引而非经过实测的选择器；搜索 URL 模板与城市代码为尽力整理，可在配置中修改。
- “模糊/语义搜索”在脚本层是**词面相似度**（英文词 + 中文二元组），没有向量模型；语义相近但字面无重合的说法靠 Agent 判断，并通过 `taxonomy learn` 写回词库。
- 调度器只改状态、不发送。到期后真正发出跟进仍需一次 Agent 会话（或用户本人），并经过现场复查。
  可选的 `followup.on_due_command` 能在到期时拉起用户自己配置的执行器，默认关闭。
- 内置 PDF 是简易排版且不嵌入字体；正式投递建议用 Word 版另存，或安装 LibreOffice。
- 回复分类是关键词规则，需 Agent 复核纠正。
- 单用户、单机；未做多平台（仅 BOSS直聘 的 URL 规则）。
