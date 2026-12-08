# private/ — 你的个人数据（不会进入 Git）

这个文件夹是 Unicorn Scout 的默认私有目录。除了本说明和 `.gitignore`，这里的所有内容都被 Git 忽略。
也可以用环境变量 `UNICORN_SCOUT_HOME` 把它指到仓库之外的任意位置（推荐，例如 `~/.unicorn-scout`）。

运行 `python3 scripts/scout.py init` 后会生成：

```
private/
├── config.json          # 你的求职条件、搜索范围、沟通授权上限
├── scout.db             # SQLite：岗位、公司、匹配、招呼语、回复、简历、状态历史
├── master-resume/       # 经历事实库的来源文件
│   ├── profile.json     #   简历抬头（姓名、联系方式）
│   └── base_resume.json #   基础简历的结构，用于生成“修改说明”
├── resumes/<岗位ID>/v<N>/   # 定制简历：resume.docx / resume.pdf / jd_mapping.md / changes.md
├── portfolios/          # 作品集、Demo、论文等原始材料
├── reports/             # 岗位清单（md / csv / json）
└── outbox/              # 调度器输出：followups_due.json、scheduler.log
```

登录凭证不在这里，也不在任何地方：Unicorn Scout 不保存 Cookie、密码或 Token，
浏览器登录状态始终留在你自己的浏览器里。
