# 跟进调度器（Priority Job Follow-up）

## 它是什么、不是什么

调度器就是一条命令：

```bash
python3 scripts/scout.py followup tick
```

它**只改状态**：把到点的跟进从 `scheduled` 推进到 `due`，取消不该再发的，把中断的发送转入待核实，并把结果写到
`<私有目录>/outbox/followups_due.json`。它幂等、耗时毫秒级、不联网、不开浏览器、**不发送任何消息**，所以可以放心交给系统定时任务，
不需要 Agent 会话一直开着。

真正把跟进发出去，仍然需要一次 Agent 会话（或用户本人）：写跟进 → 审批或在授权内 → **现场复查** → 通过页面发送 → 读回确认。
这是有意的分工：定时任务保证“到点不漏、状态正确”，发送保证“有人在回路、遵守平台规则”。

## 谁会被安排跟进

同时满足：

1. 首次招呼语已发出（`first_contact_at` 有值），沟通状态仍是 `contacted`；
2. 用户把岗位标为 **Favorite**；或岗位是 High Priority **且**落在一条含 `followup` 类型的有效授权范围内；
3. 招聘者没有回复、没有拒绝，岗位没有关闭，用户没有撤回或标为不感兴趣；
4. 该岗位还没有跟进过（每个岗位最多一次，`followup.max_per_job`）。

招呼语发送成功时自动评估；之后用户才标 Favorite 的，在标记时评估（也可手动 `scout followup schedule --job <ID>`）。

## 时间怎么算

- `follow_up_eligible_at` = 首次招呼语发送时间 + 24 小时；
- `scheduled_follow_up_at` = 不早于上述时刻的第一个**北京时间 09:00**。

| 首次招呼语（北京时间） | 满 24 小时 | 计划跟进 |
|---|---|---|
| 周一 08:10 | 周二 08:10 | 周二 09:00 |
| 周一 09:00 | 周二 09:00 | 周二 09:00 |
| 周一 10:30 | 周二 10:30 | 周三 09:00 |
| 周一 23:59 | 周二 23:59 | 周三 09:00 |

计算全部用固定的 +08:00，与电脑所在时区无关（有测试在不同 `TZ` 下验证）。
电脑当时没开机也没关系：下次 `tick` 运行时发现已过点，照样转为 `due`。

## 到期之后

```
tick: scheduled ──▶ due ──（无跟进授权）──▶ 写草稿 ──▶ awaiting_review ──用户批准──▶ due
                      └──（有跟进授权）──▶ 写草稿 ─────────────────────────────────────┐
                                                                                        ▼
            followup claim --replied no --closed no  ──▶ sending ──▶ complete sent ──▶ sent
```

- **发送前现场复查**是 `claim` 的必填参数：必须如实报告刚刚在页面上看到的“是否已回复”“是否已关闭”。任一为是，跟进取消。
  `claim` 同时再次检查：是否已跟进过、同一招聘者是否已有其他岗位的跟进在进行、每日上限、发送间隔、停机闩锁。
- 跟进内容校验：必须引用至少一条首次招呼语没用过的事实；与首次招呼语的相似度不得超过 `max_similarity_to_greeting`；
  不得含催促措辞；字数上限 `max_chars`；数字与承诺规则同招呼语。

## 失败与中断

| 情况 | 结果 |
|---|---|
| `complete --result failed` | 消息记为 `failed`，**不计为已发送**；跟进进入 `retry_wait`，`retry_hours`（24 小时）后才会再次到期 |
| 第二次仍失败（`max_attempts`） | 跟进记为 `failed`，不再尝试 |
| `complete --result uncertain` | 进入 `needs_verify`；用户/Agent 在聊天里核实后 `outreach verify --result sent|not_sent`；核实前不会重发 |
| 认领后会话中断，超过 `claim_timeout_minutes` | 下次 `tick` 转为 `needs_verify`（可能已经发出，所以不自动重发） |
| 定时任务本身没跑起来 | 状态不变；下次运行时照常处理 |
| `tick` 反复运行 | 幂等，不会重复推进，也不会重复发送 |

## 安装定时任务（由用户自己安装）

```bash
python3 scripts/scout.py followup install-schedule --minutes 15 --pretty
```

这条命令**只打印**，不安装任何东西。输出包含：

- macOS：一份 launchd plist（保存到 `~/Library/LaunchAgents/com.unicorn-scout.followup.plist`，再 `launchctl load` 它）；
- Linux/macOS：一行 crontab。

两者都只是每 15 分钟执行一次 `followup tick`，日志写到 `<私有目录>/outbox/scheduler.log`。卸载：`launchctl unload` 后删除 plist，或删掉那行 crontab。
不装也可以：每次使用 Skill 时 Agent 会先手动 `tick` 一次，只是“到点”要等到你下次打开它。

## 可选：到期时拉起执行器

`config.json` 的 `followup.on_due_command`（默认 `null`）可以设为一个**参数数组**（不经过 shell），例如拉起一次无界面的 Agent 会话去处理到期的跟进：

```json
"on_due_command": ["/path/to/your-runner", "--task", "unicorn-scout followups"]
```

`tick` 发现有到期项时执行它，并传入环境变量 `SCOUT_DUE_JOBS`、`UNICORN_SCOUT_HOME`。
执行器失败或超时**不会改变任何发送状态**，并且在 `launch_cooldown_minutes`（默认 6 小时）内不会再次拉起。
是否启用、用什么执行器、给它什么权限，完全由你决定；执行器发出的每条跟进仍然要经过 `claim` 的全部闸门——
也就是说，没有覆盖跟进的授权时，它只能把草稿放到“等待审阅”，发不出去。

## 查看

```bash
scout followup status      # 各状态计数、即将到期的项、上次 tick 与执行器记录
scout followup due         # 现在需要处理的
scout followup cancel --job <ID>
```
