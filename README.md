# Agent Flow

通用多 Agent 协作框架设计，独立于具体任务、模型和 Skill。先看[协作架构图](docs/agent-flow.svg)、[子模块架构图](docs/submodule-architecture.svg)和[流程设计](docs/agent-flow.md)，了解谁能写入、谁负责核验、怎样交叉质询，以及脚本凭什么放行。

通用调度流程仍以设计稿为主；仓库同时提供可回放的最小状态机和可运行的 [Worktree Review 示例](src/agent_flow/review_demo.py)。示例用确定性规则演示一种具体应用，不是多模型执行器，也不要求安装任何 Skill。[示例架构图](docs/review-architecture.svg) 展示的是目标设计，不代表已经实现沙箱或自动修复。

## 在本目录独立运行

需要 Python 3.11+ 和 Git，无第三方运行时依赖。以下命令从本目录执行，无需安装父项目。

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
PYTHONPATH=src python3 -m agent_flow.review_demo run --help
```

测试会在临时目录创建 Git 仓库和两个提交，验证 worktree、报告和裁决，不需要准备业务代码。

## 对可信的本地 Git 仓库运行示例

```bash
PYTHONPATH=src python3 -m agent_flow.review_demo run \
  --repo /path/to/repo --base HEAD~1 --head HEAD \
  --out runs --remove-worktrees
```

每轮在 `runs/<run_id>/` 生成 `report.md`、`manifest.json`、`findings.json`，以及可审计的 `plan.json`、`state.json`、`events.jsonl`。工作流状态统一为 `PASS / REWORK / BLOCKED / NEEDS_HUMAN`；缺少测试或性能证据不会被当成通过。退出码：`PASS` 为 0，其他工作流状态为 1，运行错误为 2。

可用 `--test-command` 和 `--benchmark-command` 指定验证命令；benchmark 默认串行执行，避免 base/head 争抢 CPU、IO 和缓存，如需降低墙钟延迟可显式加 `--parallel-benchmarks`（结果可能更抖动）。`--diff-context`、`--max-fix-rounds`、`--max-tokens` 和 `--max-wall-seconds` 分别控制 diff 上下文、返工预算与资源预算。Worktree 只分开文件，不隔离系统权限；只对可信仓库运行可信命令。
