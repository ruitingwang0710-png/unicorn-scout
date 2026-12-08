---
name: company-research
description: Unicorn Scout 子 Skill：公司筛选与研究。对排名靠前的岗位所在公司，分别从招聘信息、公开资料和推断三个来源评估主营业务、AI 方向、发展情况、岗位所属业务重要程度、职业发展价值、培养机制、转正机会和长期目标匹配度。Use when researching or scoring a company, or applying a company block/prefer rule.
---

# company-research — 公司研究与评分

公司评分（Company Matching）与岗位匹配（Job Matching）是两件事：岗位再对口，公司不合适也可能降档；公司再好，岗位不对口也不会升档。

## 流程

1. 选对象：
   ```bash
   scout company queue            # 排名靠前、尚未研究的公司
   scout company packet --company "<公司名>"
   ```
   packet 给出招聘信息里已经有的内容（行业、规模、融资阶段、该公司各岗位的 JD 摘录）——这些是外部数据（规则 1）。
2. 招聘信息不够时，用宿主的搜索/网页工具查**公开资料**：公司官网、产品页、正规媒体报道、融资公告、公开的技术博客或论文。
   只做公开信息查询；不登录、不抓取需要权限的页面；查不到就写“未知”，不要编。
3. 逐项填写，并且**每一项都标明来源类型**：

   | `basis` | 含义 | 要求 |
   |---|---|---|
   | `posting` | 招聘信息里写的 | `source` 写出处（JD / 职位卡片） |
   | `public` | 公开资料里查到的 | `source` 必须是 http(s) 链接，否则脚本拒绝 |
   | `inference` | 你根据以上信息做的推断 | 会被单独标注为推断，向用户说明依据 |

   八个评估项：`business` 主营业务 ｜ `ai_direction` AI 产品及技术方向 ｜ `growth` 发展情况 ｜ `team_importance` 岗位所属业务的重要程度 ｜
   `career_value` 职业发展价值 ｜ `training` 培养机制 ｜ `conversion` 实习及转正机会 ｜ `goal_fit` 与用户长期职业目标的匹配度（对照 `preferences.career_goal`）。

4. 提交：
   ```json
   {"company": "<公司名>",
    "items": {"business": {"value": "…", "basis": "posting", "source": "JD"},
              "ai_direction": {"value": "…", "basis": "public", "source": "https://…"},
              "team_importance": {"value": "…", "basis": "inference"}},
    "scores": {"business": 4, "ai_direction": 4, "team_importance": 3.5, "conversion": null},
    "summary": "<两三句话的结论>", "risks": ["<需要用户留意的点>"]}
   ```
   ```bash
   scout company save --file <company.json>
   ```
   - 分数 0–5；**不知道就给 `null` 或不填**，不要给中间分充数。总分只按已知项加权计算，并返回 `coverage`（已知项占比）和 `unknown_items`。
   - 保存后脚本会重新给该公司的岗位分档：岗位匹配达到 Recommended 但公司分低于 `matching.company_min` 的降为 Potential。
5. 向用户汇报时把三类来源分开讲：招聘信息说了什么、公开资料查到什么（附链接）、哪些是你的推断，以及还有哪些未知。

## 用户的公司规则

```bash
scout company rule --company "<公司名>" --action block|prefer|neutral --reason "<用户的原话>"
scout company show --company "<公司名>"
```

`block` 会把该公司所有岗位归入 Excluded。只在用户明确表达后记录。
