# Unicorn Scout — BOSS 求职 Agent Skill

面向中国市场、以 BOSS直聘 为核心的**半自动**求职 Skill，可在 Claude Code 与 Codex 中使用。
它以你的个人经历证据库为基础，帮你完成：岗位发现 → 公司筛选 → 两阶段匹配 → 个性化招呼语 → 回复处理 → 高意向岗位跟进 → 定制简历。

设计上只有一条主线：**Agent 负责阅读、判断和写作；一组零依赖的 Python 脚本负责事实、规则、状态和闸门。**

- 不虚构：每一句对外的话都必须能追溯到你确认过的经历事实 ID，数字必须出自事实，脚本逐字核对。
- 人在回路：默认每条消息都要你看过原文并同意；自动发送只在你明确给出的范围和数量内；简历永远要你复核后才能发。
- 守规矩：只在你自己已登录的浏览器里通过页面界面操作；遇到验证码或限制就停；不绕过任何反自动化措施。
- 私有：个人数据只在本机的私有目录，不进 Git；脚本不联网、不保存任何登录凭证。

> **V0.1 状态**：确定性层（脚本、数据库、调度、文档生成）已完成并有 110 项自动化测试和一个端到端演示。
> **在真实的 BOSS直聘 页面上只跑通过“搜索 → 读列表 → 读详情 → 预筛 → 匹配”**（2026-12，Claude in Chrome）；发送招呼语、跟进、回复和简历都还没有实测。
> 页面读取由宿主的浏览器工具完成，首次使用请从小范围开始并留意 `references/browser-playbook.md` 里的边界和实测记录。
> 其他已知限制见文末。

## 目录结构

```
unicorn-scout/
├── SKILL.md                    # 主入口：硬性规则 + 调度表（宿主只注册这一个 Skill）
├── skills/                     # 六个子 Skill，按需读取
│   ├── experience-library/     #   经历事实库
│   ├── job-discovery/          #   岗位发现、采集、两阶段匹配
│   ├── company-research/       #   公司研究与评分
│   ├── job-outreach/           #   招呼语、授权、发送、跟进
│   ├── response-monitor/       #   回复检查与分类
│   └── resume-tailoring/       #   定制简历
├── scripts/
│   ├── scout.py                # 唯一的命令行入口
│   ├── demo.py                 # 端到端演示（虚构数据）
│   └── scoutlib/               # 14 个模块，仅用 Python 标准库
├── references/                 # 设计、数据约定、浏览器指引、安全、调度器、参考项目分析
├── templates/                  # 通用配置、职能词库种子、城市代码、示例文件
├── tests/                      # unittest，9 个文件 110 项
├── agents/openai.yaml          # Codex 的界面元数据
├── install.sh
└── private/                    # 你的数据（Git 忽略）：config.json、scout.db、master-resume/、resumes/、portfolios/
```

## 安装

需要：Python 3.9+（只用标准库，无需 `pip install`），以及宿主里任意一种浏览器工具（见下）。

```bash
git clone <本仓库地址> unicorn-scout
```

```bash
cd unicorn-scout && ./install.sh
```

`install.sh` 会把本目录以**软链接**方式注册到已存在的 `~/.claude/skills/` 和 `~/.codex/skills/`（可用 `--claude` / `--codex` 指定，`--copy` 改为复制，`--uninstall` 卸载）。
它不安装任何定时任务，也不改动其他配置。手动安装等价于：

```bash
ln -s "$(pwd)" ~/.claude/skills/unicorn-scout
```

```bash
ln -s "$(pwd)" ~/.codex/skills/unicorn-scout
```

建议把私有数据放到仓库之外（写进你的 shell 配置）：

```bash
export UNICORN_SCOUT_HOME="$HOME/.unicorn-scout"
```

然后初始化：

```bash
python3 scripts/scout.py init --pretty
```

浏览器工具（任选其一，由 Agent 使用，脚本不碰浏览器）：Claude in Chrome 扩展、Claude 桌面应用的内置浏览器、Playwright 等浏览器 MCP，
或自行安装的 [agent-browser](https://github.com/vercel-labs/agent-browser)。请先在该浏览器里**自己登录** BOSS直聘。

## 使用

在 Claude Code 里直接用自然语言，或输入 `/unicorn-scout`；在 Codex 里用 `$unicorn-scout`。例如：

| 你说 | 发生什么 |
|---|---|
| “用 unicorn-scout 帮我建经历库，这是我的简历和项目文档 …” | 拆成带 ID 的事实单元 → 逐条给你核对 → 你确认后入库 |
| “我想找北京的 AI 产品实习，2027 届硕士，每周能到 4 天” | 写入私有配置 → 推导目标职能与相似岗位名 → 生成搜索计划 |
| “开始搜岗位” | 在你登录的浏览器里逐个关键词读取结果与 JD → 去重入库 → 硬性条件初筛 → 证据匹配 → 给出分档清单 |
| “看看星河智能这家公司怎么样” | 分开列出：招聘信息里写的 / 公开资料查到的（附链接）/ 推断 |
| “给推荐档前三个岗位写招呼语” | 每个岗位单独写，附引用的经历 ID；**等你逐条同意** |
| “推荐档的可以直接发，最多 5 个，三天内有效” | 记录为一条有界授权；范围内的招呼语无需逐条确认，发完汇报 |
| “把这个岗位标成 Favorite” | 招呼语发出 24 小时无回复后，在下一个北京时间 09:00 安排一次跟进 |
| “看看有没有回复” | 读取新回复 → 分类 → 起草回复供你确认；对方要简历则进入定制 |
| “给云帆数据这个岗位做一份简历” | 生成 Word + PDF + JD 对应表 + 修改说明，状态 Pending Human Review |
| “这份可以，发吧” | 记录你的批准后才允许发送 |

也可以直接用命令行查看状态（Agent 每次会话也是从这里开始）：

```bash
python3 scripts/scout.py status --pretty
```

```bash
python3 scripts/scout.py help
```

## 完整工作流演示

不需要浏览器、网络或账号，用虚构数据把八个阶段走一遍，并演示各个闸门如何拒绝不该发生的事：

```bash
python3 scripts/demo.py
```

你会看到类似这样的输出（节选）：

```
== Phase 3 - two-stage screening, company research, evidence-bound matching
   ok       stage 1: match prefilter (Python rules) -> {'pass': 3, 'needs_info': 1, 'hard_reject': 1}
   refused  agent invents an achievement -> [invalid_match] requirements[0].evidence[0]: quote is not found verbatim in fact INT-001
   ok       agent submits evidence-bound matches -> demoA1b2c3 88.0 recommended; demoB2c3d4 82.5 recommended; …
== Phase 4 - greetings: Review Mode by default, Authorized Mode only inside a grant
   refused  draft with a number that is in no fact -> [invalid_draft] numbers not found in the cited facts: 40
   refused  sending before approval -> [needs_approval] message 1 is not approved and no active grant covers it
   ok       finish-send sent -> follow-up scheduled for 2026-03-04T09:00:00+08:00
== Phase 6 - tailored resume (only after a recruiter asked), pending human review
   ok       resume build -> v1 pending_human_review; pdf engine: builtin; facts: EDU-001,INT-001,RES-001,PROJ-001,SKL-001
   refused  sending it before the user's review -> [needs_approval] resume 1 is 'pending_human_review'; …
```

结束时会打印生成的简历、对应表、报告和数据库所在的临时目录，可以打开看看。`--clean` 会在结束后删除它。
演示里标为 `agent_*` 的数据代表“Agent 读完 packet 后交回的内容”，其余全部是真实的脚本逻辑。

## 测试

```bash
python3 -m unittest discover -s tests -t tests
```

110 项，覆盖：文本解析与相似度、经历库的确认与版本、搜索计划/去重/扩展/停机、硬性条件三态、证据核对与分档、
草稿守卫、Review/Authorized 模式、发送日志与限额、跟进时间计算（含跨时区）与失败不重试、回复分类与联动、
简历生成与复核闸门、反馈不改事实、`.gitignore` 对私有数据的覆盖、源码不含网络与浏览器驱动导入、端到端演示。
已在 Python 3.9 / 3.12 / 3.14 上通过。

## 高意向岗位跟进的定时任务（可选）

调度器是一条只改状态、不发送的命令 `followup tick`。想让它到点自动运行：

```bash
python3 scripts/scout.py followup install-schedule --minutes 15 --pretty
```

它只**打印** launchd plist 和 crontab 行，由你自己决定是否安装。不装也行：每次使用 Skill 时会先手动 tick 一次。
细节见 [references/scheduler.md](references/scheduler.md)。

## 隐私与开源

- `private/`（或 `UNICORN_SCOUT_HOME`）里的一切都被 Git 忽略；程序里没有任何个人求职条件，默认配置全部为空。
- 不保存 Cookie、密码、Token；脚本不发起网络请求。
- 你的经历会进入所用大模型的上下文，这取决于你对该服务的设置与信任。
- 推送到公开仓库前的自查命令见 [references/safety.md](references/safety.md) 第 7 节。

## 已知限制（V0.1）

1. **真实页面上只实测过读取与匹配，发送类操作未实测。** 搜索地址模板与北京的城市代码在 2026-12 可用，其余城市代码未逐个核对；
   都可能随网站改版失效，可在 `config.json` 里改，或让 Agent 用页面搜索框。
   已知缺口：`discovery plan` 会按经历推导出用户没有选择的方向，也可能漏掉已选方向，目前靠 `discovery record --status skipped` 与 `discovery add` 手动修正；
   `keyword_suffix` 不能把结果限定为实习岗位，需要用页面上的“求职类型”筛选。
2. **脚本里的“模糊搜索”是词面相似度**，没有向量模型；字面不重合的同义岗位名靠 Agent 判断并写回词库。
3. **调度器不发送。** 到期的跟进仍需一次 Agent 会话或你本人来发，并在发送前现场复查。
4. **内置 PDF 是简易排版**、不嵌入字体。正式投递建议用生成的 Word 另存为 PDF，或安装 LibreOffice（会自动使用）。Word 版尚未在 Microsoft Word 中逐项核对版式。
5. **代码无法阻止 Agent 绕开脚本直接点页面上的发送按钮**——这一条靠 SKILL.md 的规则和你给宿主设置的权限模式。
6. 回复分类是关键词规则，需 Agent 复核；改写是否“把参与写成主导”这类语义夸大，代码查不出来，仍需你在审批时把关。
7. 只支持 BOSS直聘 的岗位链接规则；单用户、单机。
8. 是否允许使用自动化工具以平台用户协议为准，请自行确认你的使用方式合规。

## 文档

| 文件 | 内容 |
|---|---|
| [references/design.md](references/design.md) | 模块边界、数据结构、状态机、调用方式 |
| [references/data-contracts.md](references/data-contracts.md) | 配置项、全部 JSON 载荷、错误代码 |
| [references/browser-playbook.md](references/browser-playbook.md) | 浏览器读取指引与合规边界 |
| [references/safety.md](references/safety.md) | 每条安全规则由谁保证 |
| [references/scheduler.md](references/scheduler.md) | 跟进调度器 |
| [references/reference-projects.md](references/reference-projects.md) | 六个参考项目的许可证、质量、安全分析与取舍 |

## 许可证

MIT，见 [LICENSE](LICENSE)。未复制任何参考项目的代码。
