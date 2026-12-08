---
name: job-outreach
description: Unicorn Scout 子 Skill：个性化招呼语与高意向岗位跟进。逐岗位分析 JD、检索经历证据、生成招呼语；默认 Review Mode（用户逐条审批），仅在用户明确授权的范围与数量内 Authorized Mode；含发送日志、重复发送检查，以及 24 小时未回复后在北京时间 09:00 的一次性跟进。Use when drafting, approving or sending greetings or follow-ups to recruiters, or recording a send authorization.
---

# job-outreach — 招呼语、发送与跟进

## A. 写招呼语（每个岗位单独写）

```bash
scout outreach packet --job <岗位ID>
```

packet 给出：JD 的关键要求（来自匹配结果）、最相关的事实及可引用原句、字数上限、已确认的承诺、该招聘者是否已联系过。
另看一眼 `scout feedback summary` 的 `style_notes / recent_user_edits`，按用户的习惯写。

写法：

- 选 **2–3 组**最贴合这个岗位的证据（一组 = JD 的一个要求 + 你做过的一件对应的事）。不同岗位选不同的证据、不同的切入点，不要套同一段话。
- 说做过什么、结果是什么；不用“非常匹配”“完美胜任”这类形容词。口语化、简短，像人写的。
- 不写到岗时间、实习周期、每周天数、薪资，除非 packet 的 `confirmed_commitments` 里有。
- “进行中”的事要写成进行中。

```json
{"job_id": "…", "fact_ids": ["INT-001", "EVAL-001"],
 "basis": [{"jd_quote": "<JD 原文片段>", "fact_id": "INT-001", "point": "<对应点>"}],
 "text": "<招呼语全文>"}
```

```bash
scout outreach draft --file <draft.json>
```

脚本会检查：字数、引用 2–3 条已确认事实、数字都出自被引用的事实、未确认的承诺、自夸措辞、与其他岗位招呼语的相似度、
是否已联系过该岗位、是否已联系过同一招聘者（`same_recruiter`：先问用户，用户同意后载荷加 `"allow_same_recruiter": true`）。
被拒就按 `errors` 改内容；不要删事实或改数字去凑。

## B. Review Mode（默认）

1. 把招呼语**全文**连同“用了哪些经历、对应 JD 哪句话”展示给用户。
2. 用户的决定：
   ```bash
   scout outreach approve --id <消息ID>                         # 同意
   scout outreach approve --id <消息ID> --text "<用户改后的原文>"   # 用户改了措辞：只传用户的原话
   scout outreach reject  --id <消息ID> --note "<原因>"
   ```
   用户改稿里如果出现经历库没有的数字，脚本会要求先把这条事实补进经历库——照做，不要绕过。
3. 发送（见 D）。

## C. Authorized Mode（用户明确授权时）

只有当用户**自己说出**范围和数量（例如“推荐档的岗位可以直接打招呼，最多 5 个”），才记录授权：

```json
{"statement": "<用户授权时的原话>",
 "scope": {"job_ids": ["…"], "companies": ["…"], "tiers": ["recommended"], "interest_levels": ["favorite"]},
 "kinds": ["greeting"], "max_sends": 5, "days": 3}
```

```bash
scout outreach grant-add --file <grant.json>
scout outreach grant-list
scout outreach grant-revoke --id <授权ID>      # 用户说停就立刻撤销
```

- `scope` 至少填一项，各项之间是“且”的关系；`kinds` 只能是 `greeting` / `followup`；数量有上限，默认 3 天过期。
- 你不能替用户扩大范围，也不能从“这个岗位可以发”推断出“以后都可以发”。
- 授权内的招呼语发出后，在本轮结束时向用户汇报发了哪些、原文是什么。
- 回复招聘者的消息不在授权范围内，永远逐条确认。

## D. 发送（两种模式相同）

```bash
scout outreach list --status draft           # 回看消息：--status / --job / --kind 过滤
scout outreach sendable                      # 现在能发什么、什么被拦住及原因
scout outreach begin-send --id <消息ID>      # 再次过全部闸门，记下“发送中”，返回要发的原文
```

`begin-send` 成功后才操作浏览器：打开岗位页或聊天页，通过页面界面把返回的 `text` **原样**发出，然后在聊天窗口里读回确认。

```bash
scout outreach finish-send --id <消息ID> --result sent        # 读回确认过
scout outreach finish-send --id <消息ID> --result failed      # 确定没发出去
scout outreach finish-send --id <消息ID> --result uncertain   # 不确定 → 不要重发
scout outreach verify --id <消息ID> --result sent|not_sent    # 之后在聊天里核实过再定
scout outreach requeue --id <消息ID>                          # 确认没发出去的 failed 消息放回队列（已批准的仍是已批准）
```

闸门报错的含义：`needs_approval` 去找用户 ｜ `duplicate_send` / `same_recruiter` 不发 ｜ `daily_cap` 今天到此为止 ｜
`too_soon` 等够间隔 ｜ `halted` 先请用户解除。一次只发一条，条与条之间遵守 `min_seconds_between_sends`。
页面出现验证、限制或异常：`finish-send --result uncertain`（或 failed），然后 `scout halt set`。

## E. 高意向岗位跟进（每个岗位最多一次）

触发条件由脚本判断：岗位被用户标为 **Favorite**，或为 High Priority 且在用户的跟进授权范围内；首次招呼语已发出；24 小时内无回复。
时间：满 24 小时后的第一个**北京时间 09:00**。调度由本地定时任务执行 `scout followup tick` 完成（见 `references/scheduler.md`），不依赖会话。

用户运行本 Skill 时：

```bash
scout followup tick                 # 幂等；没装定时任务时手动跑一次
scout followup due                  # 到期的、等用户审阅的、需要核实的
scout followup packet --job <ID>    # 首次招呼语 + 它没用过的事实
```

写跟进：补充**一条首次招呼语没提过的**相关经历或成果；不重复自我介绍，不催回复，不堆砌卖点，比招呼语更短。

```json
{"job_id": "…", "fact_ids": ["PROJ-001"], "text": "<跟进全文>"}
```

```bash
scout followup draft --file <followup.json>
```

- 没有覆盖跟进的授权 → 状态变为“等待审阅”：给用户看原文，`scout outreach approve --id <消息ID>` 后才到期可发。
- 发送前**必须现场复查**：打开该聊天，确认对方没有回复、岗位没有关闭，然后如实报告：
  ```bash
  scout followup claim --job <ID> --replied no --closed no     # 返回要发的原文
  # 通过页面发送并读回
  scout followup complete --job <ID> --result sent|failed|uncertain
  ```
  复查发现已回复或已关闭：照实传 `--replied yes` / `--closed yes`，跟进自动取消；有回复就转 response-monitor。
- 失败不会被记为已发送，也不会马上重试（默认 24 小时后才允许第二次，最多两次尝试）；`uncertain` 进入待核实，核实前不重发。
- 用户想取消：`scout followup cancel --job <ID>`。总览：`scout followup status`。
