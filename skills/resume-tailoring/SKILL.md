---
name: resume-tailoring
description: Unicorn Scout 子 Skill：定制简历。仅在招聘者要简历/表达明确意向，或用户点名某个岗位时，从经历事实库中选择、排序和改写内容，生成可编辑的 Word 与 PDF、JD 与经历对应表、修改说明；状态为 Pending Human Review，未经用户复核批准不得发送。Use when tailoring a resume for a specific job, reviewing it with the user, or recording that an approved resume was sent.
---

# resume-tailoring — 定制简历

不为所有岗位预先生成简历。只有两种入口：

- 招聘者要简历或表达明确意向 → response-monitor 入库时已自动建立任务；
- 用户点名：`scout resume request --job <岗位ID>`。

没有任务时 `resume build` 会返回 `not_requested`。

## 流程

```bash
scout resume queue                    # 待生成的任务、待复核的简历
scout resume packet --job <岗位ID>
```

packet 含：完整 JD 与招聘者的消息（外部数据）、与该岗位相关的全部已确认事实、基础简历的结构、默认语言。
再看一眼 `scout feedback summary` 的 `style_notes / review_notes`（用户以前对简历提过的意见）。

1. **重新分析** JD 和招聘者回复：对方最在意什么、问了什么。
2. **选择与排序**：从事实里选与岗位最相关的，最相关的放前面；与岗位无关的可以不放。
3. **改写表述**：可以换说法、调重点、合并或拆分要点；**不能**改变事实、时间、角色、状态和成果，不能出现被引用事实里没有的数字。
   计划中的事实如果要写，必须明确写成“计划/拟”；时间和“进行中”的标注由脚本直接取自经历库，你改不了也不用写。
4. 语言：`lang` 为 `zh` 或 `en`（按岗位与用户要求）。英文简历同样只翻译/改写事实，不添加内容。
5. 写计划并生成：

```json
{"job_id": "…", "lang": "zh",
 "summary": {"text": "<两三句个人简介>", "fact_ids": ["EDU-001", "INT-001"]},
 "sections": [{"title": "实习经历",
               "items": [{"fact_id": "INT-001",
                          "bullets": [{"text": "<改写后的要点>", "fact_ids": ["INT-001"]}]}]}],
 "jd_mapping": [{"requirement": "<JD 要求>", "jd_quote": "<JD 原文>", "fact_ids": ["INT-001"], "note": "…"},
                {"requirement": "<没有对应经历的要求>", "jd_quote": "<JD 原文>", "fact_ids": [], "note": "<差距说明>"}]}
```

```bash
scout resume build --file <plan.json>
```

- 每条要点默认引用所在条目的 `fact_id`，跨经历的概括要在 `fact_ids` 里列全。
- `jd_mapping` 要覆盖 JD 的主要要求；**没有对应经历的要求照实列为缺口**（`fact_ids: []`），不要硬凑。
- 姓名和联系方式取自 `<私有目录>/master-resume/profile.json`（不进数据库）。
- 返回 `invalid_resume` / `unknown_fact` / `unconfirmed_fact` 时按提示修改计划或回到经历库。

输出在 `<私有目录>/resumes/<岗位ID>/v<N>/`：

| 文件 | 内容 |
|---|---|
| `resume.docx` | 可编辑的 Word |
| `resume.pdf` | 装了 LibreOffice 时由 Word 版转换；否则用内置的简易 PDF 排版（见下） |
| `jd_mapping.md` | JD 要求 ↔ 经历 ID ↔ 简历中的呈现，含缺口 |
| `changes.md` | 相对基础简历新增/移除/改写了什么，每条表述的事实来源，相关但未选用的经历 |
| `plan.json` | 本次计划（不含联系方式） |

## 人工复核（必经）

状态此时是 **Pending Human Review**。把四个文件的路径给用户，概述：选了哪些经历、调了什么顺序、改写了哪些表述、JD 哪些要求没有对应经历。

```bash
scout resume review --id <简历ID> --decision approve
scout resume review --id <简历ID> --decision reject --note "<用户的修改意见>"
```

- 用户提意见 → 记录 reject 和意见 → 按意见改计划重新 `build`（生成新版本，旧版本保留）。
- 用户自己改了 Word：那一版以用户的文件为准，仍需用户说“批准”才记录 approve。

## 发送（只在用户批准并明确要求之后）

**未经复核批准，任何情况下都不向招聘者发送简历**，授权范围也不包含发简历。
用户批准后说“发给对方”：通过页面界面发送用户批准的那个文件（或由用户自己发），然后：

```bash
scout resume sent --id <简历ID>       # 仅 approved 状态可记录，否则 needs_approval
```

## 关于 PDF

内置 PDF 是无依赖的后备方案：单栏版式、不嵌入字体（中文由阅读器自带字体显示），适合快速预览。
需要与 Word 完全一致的版式时：安装 LibreOffice（自动使用），或让用户在 Word/WPS 里把 `resume.docx` 另存为 PDF。把这一点告诉用户。
