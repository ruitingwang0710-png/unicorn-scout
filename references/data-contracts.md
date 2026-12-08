# 配置项与 JSON 载荷

## 1. 配置：`<私有目录>/config.json`

`scout init` 从 `templates/config.example.json` 复制一份。程序里的默认值都是通用的；**个人条件只写在这个私有文件里**。
缺省的键自动使用模板里的默认值，所以只需要保留你改过的部分。

### preferences — 用户的求职条件

| 键 | 含义 |
|---|---|
| `career_goal` | 长期职业目标，一句话；公司研究的 `goal_fit` 以它为准 |
| `target_functions` | 目标职能或岗位名，随意写法即可（会经词库模糊匹配）；留空则完全由经历库推导 |
| `cities` | 工作城市，如 `["北京", "上海"]`；城市代码见 `templates/boss_cities.json` |
| `job_types` | `intern` / `campus` / `fulltime` 的子集；留空不限 |
| `keyword_suffix` | 附加在每个搜索关键词后的词，如 `实习` |
| `hard.*` | 硬性条件，**只评估填了值的项** |
| `hard.degree` | 用户的学历（大专/本科/硕士/博士）：岗位要求高于它则淘汰 |
| `hard.graduation_year` | 用户的毕业年份（届别） |
| `hard.max_experience_years` | 可接受的岗位最低经验要求上限（在校生填 0） |
| `hard.min_monthly_salary` / `min_daily_wage` | 薪资下限（元/月、元/天），按岗位薪资区间的上限判断 |
| `hard.intern_days_per_week` / `intern_months` | 用户能保证的每周天数 / 实习月数：岗位要求更多则淘汰 |
| `hard.exclude_title_keywords` / `exclude_jd_keywords` / `exclude_companies` | 排除词与排除公司 |
| `hard.must_know` | 这些规则“未知”时岗位进入 Pending 而不是继续推进。规则名：`city` `job_type` `salary` `degree` `graduation_year` `experience` `intern_days` `intern_months` |
| `confirmed_commitments.*` | 用户**已确认可以对外说**的到岗时间、实习月数、每周天数、期望薪资。没填的项，任何对外文字都不得提及 |

### 其余分组

| 分组 | 键（默认值） |
|---|---|
| `discovery` | `search_url` 搜索地址模板 ｜ `max_functions`(5) ｜ `titles_per_function`(3) ｜ `max_keywords`(12) ｜ `min_results`(8，少于它就扩展相似岗位名) ｜ `expand_limit`(4) ｜ `rerun_after_days`(3) ｜ `max_pages_per_keyword`(3) ｜ `page_delay_seconds`([5,12]) ｜ `detail_batch`(10) |
| `matching` | `max_jd_chars`(2500) ｜ `facts_per_job`(8) ｜ `fact_chars`(420) ｜ `weights` 五个维度的权重 ｜ `recommend_min`(70) ｜ `potential_min`(50) ｜ `high_priority_min`(85) ｜ `company_min`(50) ｜ `company_weights` 八个评估项的权重 |
| `outreach` | `greeting_max_chars`(180) ｜ `greeting_min_facts`(2) ｜ `greeting_max_facts`(3) ｜ `max_similarity`(0.75) ｜ `daily_send_cap`(15) ｜ `min_seconds_between_sends`(45) ｜ `grant_default_days`(3) ｜ `grant_max_sends_cap`(30) |
| `followup` | `enabled`(true) ｜ `delay_hours`(24) ｜ `send_hour_cst`(9) ｜ `max_per_job`(1) ｜ `max_chars`(160) ｜ `max_similarity_to_greeting`(0.6) ｜ `max_attempts`(2) ｜ `retry_hours`(24) ｜ `claim_timeout_minutes`(30) ｜ `on_due_command`(null) ｜ `on_due_timeout_seconds`(900) ｜ `launch_cooldown_minutes`(360) |
| `resume` | `default_lang`(`zh`) ｜ `pdf_engine`(`auto` / `libreoffice` / `builtin` / `none`) |

## 2. 私有目录里的其他文件

| 文件 | 格式 | 模板 |
|---|---|---|
| `master-resume/profile.json` | `{"name": "…", "contacts": ["电话", "邮箱", "链接"]}` | `templates/profile.example.json` |
| `master-resume/base_resume.json` | `{"sections": [{"title": "…", "items": [{"fact_id": "…", "bullets": [{"text": "…"}]}]}]}` | `templates/base_resume.example.json` |

## 3. 载荷

所有载荷经 `--file <路径>` 或 stdin 传入，UTF-8 JSON（数组载荷也可用 JSONL）。下面只列字段；完整示例见 `templates/` 与 `tests/fixtures/demo_data.json`。

### `library import` — 事实单元（对象或数组；也可 `{"facts": [...]}`）

| 字段 | 必填 | 说明 |
|---|---|---|
| `kind` | 是 | `education` `course` `work` `internship` `research` `publication` `project` `product` `skill` `evaluation` `portfolio` `award` `other` |
| `status` | 是 | `completed` / `ongoing` / `planned` / `achieved` |
| `title` | 是 | 经历名称 |
| `source` | 是 | 事实来源 |
| `id` | 否 | 不填则按类型自动编号；填了且已存在 = 修订 |
| `org` `role` `start_date` `end_date` `parent_id` | 否 | 机构、个人角色、时间（建议 `YYYY.MM`）、父单元 |
| `responsibilities` `actions` `methods` `outcomes` | 否 | 字符串数组：具体职责 / 实际完成的工作 / 技术及方法 / 项目成果 |
| `metrics` | 否 | `[{"text": "…", "verifiable_by": "…"}]` 可核实的量化指标 |
| `function_tags` `skills` `target_roles` `links` | 否 | 职能标签 / 相关技能 / 适用岗位 / 链接 |

这些数组里的每一句话就是之后可以被逐字引用的“证据原句”，所以写成完整、具体的短句。

### `taxonomy add`

`{"id": "…", "name": "…", "category": "…", "titles": ["…"], "duties": ["…"], "skills": ["…"], "related": ["<职能ID>"]}`

### `discovery ingest --run N` — 岗位卡片数组

`url` `title`* `company`* `salary` `city` `district` `experience` `degree` `tags[]` `job_type`
`recruiter{name,title,active}` `industry` `size` `stage`（* 必填）

### `discovery save-detail` — 详情（对象或数组）

`id`（或 `url`）* `jd_text`* 以及可选的更正字段 `salary` `city` `district` `experience` `degree` `recruiter{…}` `job_type`
`company_info{industry,size,stage}` `closed`

### `match save` — 匹配结果（对象或数组，整批原子提交）

| 字段 | 说明 |
|---|---|
| `job_id`* | |
| `requirements[]`* | `text`、`jd_quote`（JD 原文，逐字）、`importance` must/nice、`met` yes/partial/no、`evidence[]` |
| `requirements[].evidence[]` | `fact_id`、`quote`（事实原句片段，逐字）、`type` direct/transferable |
| `scores`* | `duties` `skills` `experience` `transferable` `growth`，各 0–5 |
| `function` | 职能名或 ID，用于把这个岗位名称学进词库 |
| `core_duties[]` `gaps[]` `reasons` | 核心职责、能力差距、理由 |
| `missing_info[]` | 影响决定但 JD 未说明的信息 → 岗位进入 Pending |
| `hard_resolved[]` | `rule`、`status` pass/fail、`jd_quote`：把初筛的“未知”依据 JD 原文定性 |
| `open_questions[]` | 想问招聘者的问题（仅记录） |

### `company save`

`company`*、`items{<评估项>: {value, basis: posting|public|inference, source}}`、`scores{<评估项>: 0–5 或 null}`、`summary`、`risks[]`。
评估项：`business` `ai_direction` `growth` `team_importance` `career_value` `training` `conversion` `goal_fit`。

### `outreach draft`

`job_id`*、`text`*、`fact_ids[]`、`kind`（`greeting` 默认 / `reply`）、`basis[{jd_quote, fact_id, point}]`、`allow_same_recruiter`。

### `followup draft`

`job_id`*、`text`*、`fact_ids[]`*（至少一条首次招呼语未用过的事实）、`basis[]`。

### `outreach grant-add`

`statement`*（用户原话）、`scope`*（`job_ids[]` / `companies[]` / `tiers[]` / `interest_levels[]`，至少一项，多项为“且”）、
`kinds[]`（`greeting` / `followup`，默认 `["greeting"]`）、`max_sends`*、`days` 或 `expires_at`。

### `response ingest` — 回复数组

`text`*、`job_id` 或 `url` 或（`company` + 可选 `recruiter` `title`）、`received_at`、`category`（可选，覆盖预分类）。

### `resume build` — 定制计划

`job_id`*、`lang`、`header{name, contacts[]}`（一般不填，取自 profile.json）、`summary{text, fact_ids[]}`、
`sections[{title, items[{fact_id, bullets[{text, fact_ids[]}]}]}]`*、`jd_mapping[{requirement, jd_quote, fact_ids[], note}]`*。

## 4. 错误代码

| 代码 | 含义 | 怎么办 |
|---|---|---|
| `halted` | 已停机（验证码/登录/限流） | 请用户处理，`halt clear` |
| `bad_argument` `bad_payload` `unknown_command` | 调用方式不对 | 看 `scout help` |
| `not_found` `unknown_fact` `unconfirmed_fact` | 对象不存在 / 事实未确认 | 回到经历库 |
| `bad_fact` | 事实单元字段不合法 | 按提示补全 |
| `no_profile` | 还没有可推导目标职能的信息 | 建库或填 `target_functions` |
| `wrong_stage` `hard_rejected` | 岗位还没到这一步 / 已被硬性条件淘汰 | 按流程推进 |
| `invalid_match` `invalid_research` `invalid_draft` `invalid_resume` | 校验未通过，`errors` 列出每一条 | 修正内容后重交 |
| `job_closed` `not_eligible` `already_contacted` `same_recruiter` `duplicate_send` `recruiter_replied` | 不应联系 | 不发；必要时问用户 |
| `needs_approval` | 未经用户批准且无授权覆盖 | 给用户看原文 |
| `daily_cap` `too_soon` | 限额/间隔 | 等待 |
| `bad_grant` | 授权不完整或超限 | 按用户原话重填 |
| `bad_transition` | 状态机不允许 | 用 `status` / `report history` 看当前状态 |
| `not_requested` `no_header` `no_draft` | 缺前置条件 | 按提示补 |
| `internal` | 程序错误（退出码 1） | 设 `SCOUT_DEBUG=1` 重跑并报告 |
