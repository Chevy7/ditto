# Issue tracker：本地记录（GitHub 恢复前）

## 当前模式（2026-11-17 用户指示）

GitHub 恢复前，issue、spec、wayfinder 地图、决策、依赖与交接全部使用本地 Markdown。[本地记录入口](../evidence/734-local-handoff/README.md)是当前任务索引，票面沿用其 `local-tickets/` 目录与 `local-NNN` 编号。新票创建前读取现有编号，按最大编号递增；若只有历史提及而无票面，先核对，避免复用身份。

技能要求 publish/fetch/claim/resolve 时在本地完成，不反复重试 GitHub，不将远端不可用当成本地规划与规格工作的阻塞。旧 GitHub 编号保留为历史关联；没有本地正文的远端票注明未知，不推断其当前内容或状态。研究与设计正文仍放仓库所属文档目录，票只链接，不复制持续维护的知识正文。

每张新票记录标题、状态、标签、负责人、父票/关联票、阻塞依赖、创建与更新时间、GitHub 同步状态与 URL（未同步写“无”）。评论/裁决/交接按日期追加。`ready-for-agent` 表示规格可交接；状态与依赖另列，不能代表实现或验收完成。

本地 wayfinder 以 `wayfinder:map` 票为索引，研究/决策票保留对应 type 标签。用明确的父票与 `Blocked by` 表示关系，认领写入负责人；frontier 为开放、无开放 blocker、未认领的子票。已完成研究通过日期记录结论并链接报告。实施规格与研究地图区分，地图转规格后归档，不把实施结果标成已完成。

GitHub 恢复后按以下顺序补同步：

1. 查询现有 issue 去重，核对权限与远端真实状态；以本地 ID、标题和关联身份匹配。
2. 先建立/匹配地图、规格和子票，再建立原生父子与 blocking 关系；转录标签、负责人和裁决/交接记录。
3. 将真实 URL 回填各本地票。逐项验证后记录同步时间；本地记录保留作追溯，不因一次创建成功就删除。
4. 明确记录恢复后的权威 tracker 切换日期，随后在 GitHub 维护任务状态。同步不自动 commit、push、merge，也不把本地验证记成远端 CI 成功。

本次只切换记录方式，Git、CI、发布和真实数据操作仍按当前 AGENTS 与交付约定执行；历史本地交接 playbook 不能被视为新的合并授权。

## GitHub 恢复后的操作参考

目标仓库为 [cosmos-arc/ditto 的 GitHub Issues](https://github.com/cosmos-arc/ditto/issues)。以下 CLI 约定在恢复并完成 tracker 切换后适用。

### Conventions

在此仓库的 worktree 内运行 `gh`，由 Git remote 确定目标仓库；在其他目录运行时显式指定 `--repo cosmos-arc/ditto`。

- 创建：`gh issue create --title "..." --body-file <body.md>`。
- 读取：`gh issue view <number> --json number,title,body,labels,comments`。
- 列表：`gh issue list --state open --json number,title,body,labels,comments`，按需添加 `--label` 或调整 `--state`；完整扫描时处理分页或显式设置足够的 `--limit`。
- 评论：`gh issue comment <number> --body-file <comment.md>`。
- 添加或移除标签：`gh issue edit <number> --add-label "..."` / `--remove-label "..."`，标签映射见 [triage-labels.md](triage-labels.md)。
- 关闭：`gh issue close <number>`；需要说明时先发布评论。
- 多行正文先写入文件，再通过 `--body-file` 传入，保留实际换行。

恢复并切换为 GitHub 后，skill 要求 “publish to the issue tracker” 时创建 GitHub issue；要求 “fetch the relevant ticket” 时读取该 issue 的正文、标签与评论。当前本地模式按上文处理。

### Pull requests as a triage surface

**PRs as a request surface: no.**

GitHub 的 issue 与 PR 共用编号。引用只给出 `#number` 且类型不明时，先确认资源类型；PR 使用 `gh pr view <number> --comments` 和 `gh pr diff <number>` 读取。

### Wayfinding operations

供 `wayfinder` 使用：

- **Map**：一个标记为 `wayfinder:map` 的 issue，正文包含 Notes、Decisions-so-far 与 Fog。
- **Child ticket**：每个 ticket 单独建立 issue，标签为 `wayfinder:<type>`，type 为 `research`、`prototype`、`grilling` 或 `task`。用 `gh issue edit <child> --parent <map>` 关联为 GitHub sub-issue；不可用时在 map 中维护 task list，并在 child 正文顶部写 `Part of #<map>`。
- **Blocking**：优先使用 GitHub 原生 issue dependencies。添加阻塞关系用 `gh issue edit <child> --add-blocked-by <blocker-number>`。不可用时在 child 正文顶部写 `Blocked by: #<n>, #<n>`。
- **Frontier**：按 map 顺序遍历其开放 child，选第一个未分配且无开放 blocker 的 ticket；通过 `gh issue view <number> --json state,assignees,subIssues,blockedBy` 读取关系，逐一确认 blocker 已关闭；文本关系同样检查引用的 blocker。
- **Claim**：开始工作前运行 `gh issue edit <number> --add-assignee @me`。
- **Resolve**：评论记录结果，关闭 child，再用 `gh issue edit <map> --body-file <updated-map.md>` 更新 map 的 Decisions-so-far，保留原正文并追加摘要和链接。
