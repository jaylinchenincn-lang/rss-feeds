# RSS Feeds（合并托管）

把原来分散的 `deepflood-rss` 和 `bilibili-rss` 合并为 **1 个公开 GitHub 仓库**，由 GitHub Actions 并发抓取、GitHub Pages 静态分发。

每个订阅源都是**独立的 `.xml` 文件**，在 RSS 阅读器里分别订阅，互不干扰。

## 订阅地址

- 汇总状态页：<https://jaylinchenincn-lang.github.io/rss-feeds/>
- **DeepFlood**：`https://jaylinchenincn-lang.github.io/rss-feeds/deepflood.xml`
- **科技每周补全（B 站合集）**：`https://jaylinchenincn-lang.github.io/rss-feeds/keji-weekly.xml`

## 相比旧方案的改进

- **单仓库管理多源**：以后加新源只需编辑 `feeds.json`
- **并发抓取 + 失败隔离**：单个源超时或报错不影响其他源，失败时自动保留上次成功的 XML
- **独立刷新频率**：通过 `interval_minutes` 按源控制抓取间隔（如 DeepFlood 15 分钟、B 站合集 30 分钟）
- **零 commit 历史膨胀**：更新只覆盖推送到 `gh-pages` 分支，不再往 `main` 堆提交
- **首页状态面板**：自动展示每个源的正常/异常状态、条目数、最新标题和最近成功时间
- **自续链调度**：沿用 `workflow_dispatch` 约每 15 分钟自续链（含 50 分钟 ≥6 次限流保护），`schedule` 兜底

## 新增订阅源

在 `feeds.json` 的 `feeds` 数组里追加一项即可：

- **镜像已有 RSS/XML**：`"type": "mirror"`, `"url": "https://..."`
- **B 站合集**：`"type": "bilibili_collection"`, `"uid": 12345`, `"sid": 67890`
