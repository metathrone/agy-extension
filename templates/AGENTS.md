
## 计划文件与接力规范

- **计划输出目录与命名**：所有实现计划统一保存在 `/Users/alice/gemini/plans/` 目录下（如 `/Users/alice/gemini/plans/YYYY-MM-DD-<主题>.md`），不要散落在其他目录。
- **实时勾选进度**：每完成当前计划文件中的 1 个步骤并修改完代码，必须立即将该步骤标记为 `[x]`，并在其下方用 1 行简短备注写明修改的文件与验证结果，再进入下一步。
- **断点接力启动**：每次开始或接力执行任务时，先运行 `git status -s` 对照 `/Users/alice/gemini/plans/` 下最新计划文件中的未勾选项（`[ ]`），跳过已完成的 `[x]` 步骤，直接从第一个未完成项继续。

## Cloudflare 工具规范

- **统一使用 `cf` CLI**：所有 Cloudflare 相关操作（DNS、Tunnel、Workers、Pages、R2、D1、KV、Zero Trust 等）一律使用新版 `cf` CLI（`cloudflare`），不再使用旧版 `wrangler`。
- **旧 Wrangler 服务自动迁移**：遇到仍使用旧版 `wrangler`（如 `wrangler.toml`、`wrangler deploy`、`cloudflare/wrangler-action`）部署的服务时，将其改写迁移为 `cf` CLI 部署（使用 `cf migrate` 或编写 `cloudflare.config.ts` + GitHub Actions 中使用 `npx cf deploy`），提交推送到 GitHub 并触发部署验证。
- **命令发现**：优先使用 `cf cli search "<任务描述>"` 与 `cf docs search "<问题>"` 查找准确命令与文档，避免猜测参数。

## Fly.io 多账户操作规范

- **检查全部本机账户**：本机配置了 3 个 Fly.io 账户（`~/.zshrc` 别名 `fly1` / `fly2` / `fly3`），操作或排查 Fly.io 应用、Secrets、部署状态时，不要只看默认 `flyctl` 账户，需按需在全部账户中定位目标应用：
  - `fly1`：`FLY_CONFIG_DIR=~/.fly flyctl`
  - `fly2`：`FLY_CONFIG_DIR=~/.fly-acc2 flyctl`
  - `fly3`：`FLY_CONFIG_DIR=~/.fly-acc3 flyctl`
- **非交互式 Shell 兼容**：在非交互式终端命令中直接使用 `FLY_CONFIG_DIR=~/.fly[-acc2|-acc3] flyctl <args>`（或先 `source ~/.zshrc`），避免别名未展开。

## 云编译项目 GitHub Actions 规范

- **仅手动触发**：所有固件、镜像、二进制云编译工作流只配置 `workflow_dispatch`，不配置 `schedule` 定时触发。
- **Releases 仅保留最新制品**：每次发布新 Release 后，自动删除其余旧 Release 及其对应的 Git Tag（`gh release delete "$old_tag" --yes --cleanup-tag`），保持 Releases 列表中仅有一份最新产物。
- **避免 GitHub API 限流**：工作流中查询上游版本或下载 Release 资产时，优先使用 `gh api` 并显式配置 `GH_TOKEN: ${{ github.token }}`，避免匿名 `curl` 触发 HTTP 403 限流。

## 云平台自托管项目（Vercel / Fly.io / CF Workers）上游同步规范

- **每周一次自动同步**：Fork 或独立追踪上游后部署在 Vercel、Fly.io、Cloudflare Workers 等云平台的项目，统一配置自动同步上游并联动部署的 GitHub Actions 工作流，定时频率统一设为**每周一次**（并保留 `workflow_dispatch` 手动触发）。
- **项目间错峰调度**：不同项目的 `schedule` cron 应错开星期或时段，避免多个项目同时触发造成并发争抢、部署拥堵或平台 API 限流。
- **消除 Actions Warning**：每次新增或维护工作流时，主动排查并修复 Actions 运行日志中的 Warning（如升级已触发 Node 20 弃用告警的旧版 Action、修正缺失的 `permissions` 与弃用环境变量），保证工作流长期健壮运行。
