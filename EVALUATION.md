# Agent Flow 评测报告与修改清单

- **评测对象**：`stark-agent-flow`（`v0.1.0`）
- **评测范围**：`README.md`、`pyproject.toml`、`docs/agent-flow.md`、`src/agent_flow/review_demo.py`、`tests/test_review_demo.py`
- **首轮基线（2026-12-28）**：`3/3` 通过（`0.428s`），综合 **6.7 / 10**
- **二轮复评（2026-12-28）**：`13/13` 通过（`1.566s`），综合 **8.2 / 10**（详见第八节）
- **评测日期**：2026-12-28

---

## 一、总体评分

### 综合得分：**6.7 / 10（67 / 100）**

> 定位说明：
> - 按「**框架设计稿 + 最小可运行原型**」标准：约 **7.6 / 10**
> - 按「**可直接投入使用的多 Agent 框架**」标准：约 **5.5 / 10**
> - 综合加权得分：**6.7 / 10**

| 维度 | 权重 | 得分 | 加权分 | 简评 |
|---|---:|---:|---:|---|
| 架构与协作机制设计 | 30% | 8.5 | 2.55 | 权责边界、盲评交叉质询、防自证与裁决顺序很扎实 |
| 文档清晰度与诚实度 | 15% | 9.0 | 1.35 | 明确区分设计稿、目标架构图与确定性 Demo，零过度包装 |
| 代码质量与可靠性 | 25% | 6.0 | 1.50 | 零依赖、结构干净，但存在 `error` 静默放行 Bug 和 worktree 泄漏风险 |
| 测试覆盖与验证 | 15% | 5.0 | 0.75 | 3 个基础用例全部通过，但缺少失败/超时/边界场景 |
| 完成度与可落地性 | 15% | 4.5 | 0.68 | 通用调度器、事件日志、回放验收与模型适配尚未实现 |
| **合计** | **100%** | — | **6.83 → 6.7*** | 考虑到 `P0` 级静默放行缺陷，综合分下调至 **6.7** |

*\*注：原始加权分为 `6.825`；因存在会导致错误测试命令静默返回 `pass`（退出码 `0`）的 P0 裁决漏洞，保留稳健评测口径记为 **6.7 / 10**。*

### 专项维度：Token 控制与工作速度创新性

| 专项维度 | 得分 | 结论 |
|---|---:|---|
| **Token 控制** | **5.5 / 10** | 无方法论创新；有“不广播历史、短载荷、偏好不返工”的好习惯，但缺乏 token 计量、硬预算与分级路由 |
| **工作速度** | **5.0 / 10** | 无方法论创新；有常规并行思路，但存在木桶等待、冗余 worktree 和全量重验开销 |

---

## 二、评分规则

### 2.1 分档标准（0–10 分制）

| 分数区间 | 等级 | 判定标准 |
|---|---|---|
| **9.0 – 10.0** | 标杆 | 机制完整、边界严谨、实测完备，可直接作为生产/参考实现 |
| **7.5 – 8.9** | 优秀 | 核心思路扎实、文档清晰，仅存在少量非阻塞缺陷或待扩展项 |
| **6.0 – 7.4** | 良好 | 主干成立、可运行可复现，但有明显缺陷、覆盖不足或原型与目标差距较大 |
| **4.0 – 5.9** | 早期/偏弱 | 仅完成概念或局部演示，关键闭环缺失，尚不足以支撑稳定使用 |
| **0.0 – 3.9** | 不合格 | 存在严重设计矛盾、无法运行或核心结论失真 |

### 2.2 维度权重与扣分规则

1. **架构与协作机制设计（30%）**：看角色与权限边界、状态机完备性、防幻觉/防自证能力、异常处理与可验证性。
2. **文档清晰度与诚实度（15%）**：看是否清楚区分「已实现 / 设计稿 / 目标态」，命令是否可复现，限制是否透明。
3. **代码质量与可靠性（25%）**：看结构可读性、依赖克制、错误路径处理、资源清理与语义一致性；**若存在会导致错误结果被静默放行（false `pass`）的漏洞，总分额外扣减或取下限**。
4. **测试覆盖与验证（15%）**：看是否覆盖正向路径、负向阻断、异常/超时、边界条件及设计稿声明的验收用例。
5. **完成度与可落地性（15%）**：看设计稿与可运行代码的闭环程度、是否具备通用调度、回放验收与真实模型接入基础。

### 2.3 创新性专项评分规则（Token 控制 / 工作速度）

- **8.0 – 10.0**：提出并实现了行业内较少见且有实测收益的新机制（如自适应短路、增量复核图、成本感知路由等）。
- **6.0 – 7.9**：在设计层面形成系统化优化方案，并有部分代码或量化指标落地。
- **4.0 – 5.9**：仅具备常规工程节制/并行思路，缺乏计量、预算、自适应策略或代码尚未落地。
- **0.0 – 3.9**：无相关考量或存在明显的 token/延迟浪费且无控制手段。

---

## 三、核心亮点

1. **防幻觉与防自证的协作机制设计到位**
   - 脚本独写 `state.json` / `events.jsonl`，Agent 只能提交版本化产物，杜绝“自己改规则、自己签通过”。
   - 核验者与精益者首轮盲评、到齐后再开放交叉质询，并要求“无意见也要交代覆盖了什么、没覆盖什么”。
   - 明确区分了两个常见陷阱：**「停止重试 ≠ 通过验收」**、**「证据可定位 ≠ 证据支持结论」**。
2. **先做回放验收，再接真实模型**
   - `docs/agent-flow.md` 第 4 节给出了不依赖真实模型的回放预期表（如缺证据必须 `BLOCKED`、迟到的旧版本 `PASS` 必须归档），工程路径正确。
3. **代码克制、零依赖、易复现**
   - `pyproject.toml` 声明 Python 3.11+ 且无第三方运行时依赖；`src/agent_flow/review_demo.py` 使用标准库完成 Git worktree、diff 解析、规则审查、报告渲染与退出码控制。
   - CLI 退出码语义严谨：只有 `PASS` 返回 `0`，避免 CI 把缺证据、阻断或运行错误误当通过。

---

## 四、发现的具体问题

### 4.1 【P0 / Bug】测试命令 `error` 状态会被静默判定为 `pass`
- **位置**：`src/agent_flow/review_demo.py` L302–L335（`run_command`）、L512–L518（`run_demo` 裁决逻辑）
- **原因**：`run_command()` 在命令语法非法（`ValueError`）、命令不存在（`OSError`）或超时（`TimeoutExpired`）时返回 `status: "error"`。但裁决逻辑只检查了 `tests["status"] == "fail"` 和 `tests["status"] == "not_run"`，漏掉了 `"error"`，导致无 P0/P1 规则命中时直接落入 `else: verdict = "pass"`（退出码 `0`）。
- **修复建议**：将 `tests["status"] in {"fail", "error"}` 判为 `block`（或至少 `conditional`），并补对应单测。

### 4.2 【P0 / 资源泄漏】异常路径下 git worktree 未清理
- **位置**：`src/agent_flow/review_demo.py` L483–L539
- **原因**：`manager.cleanup()` 仅在函数末尾执行。如果创建后续 worktree 或执行过程中抛出异常，已创建的 worktree 会残留在磁盘和目标仓库的 `.git/worktrees` 注册表中。
- **修复建议**：在 `keep_worktrees=False` 时使用 `try ... finally` 确保清理。

### 4.3 【P1 / 语义失真】「独立通道复现」实质是同一组正则跑了两遍
- **位置**：`src/agent_flow/review_demo.py` L254–L261、L494–L503
- **原因**：diff 中出现领域关键词时，`domain` lane 会运行 `GENERIC_RULES + DOMAIN_RULES`；随后合并阶段将同一条通用规则标记为 `same finding reproduced by independent lanes` 并升级为 `confirmed`。
- **修复建议**：`domain` lane 仅运行领域规则，或在合并时明确区分「跨模型/跨方法独立复现」与「同规则重复命中」。

### 4.4 【P1 / 概念未对齐】设计稿与 Demo 状态词汇不一致
- **位置**：`docs/agent-flow.md` 第 3 节 vs `src/agent_flow/review_demo.py` L512–L518
- **原因**：设计稿使用 `PASS / REWORK / BLOCKED / NEEDS_HUMAN`，Demo 使用 `pass / conditional / block`；设计稿第 4 节的 5 个回放验收场景尚未写成自动化测试。

### 4.5 【P2 / 细节与冗余】
- **冗余 worktree**：`domain` 与 `challenger` 两个 worktree 每次都会创建（`src/agent_flow/review_demo.py` L483–L486），但当前只有 `generic` worktree 被用于跑测试/基准命令。
- **未接线字段**：`ReviewPolicy.max_fix_rounds`（L83）已定义并序列化到 `manifest.json`，但未在逻辑中使用或暴露到 CLI。
- **路径匹配语义**：`evaluate_minimality` 使用 `Path(path).match(pattern)`（L342），例如 `Path("a/b/app.py").match("app.py")` 为 `True`，做严格白名单时容易放宽匹配范围。
- **日志截断**：`run_command` 仅保留 `stdout`/`stderr` 最后 4000 字符，可能丢失位于开头的根因报错。
- **Diff 上下文偏重**：`git diff --unified=80`（L480）在后续接 LLM 时会明显放大 token 消耗。

---

## 五、Token 控制与工作速度专项分析

### 5.1 Token 控制（5.5 / 10）

**已做对的地方（工程节制）：**
- 首次派工只发必要输入，不开放全局历史（`docs/agent-flow.md` L21）。
- 意见采用结构化短 JSON 并通过 `reply_to` 引用编号，避免复述大段散文。
- 硬要求通过后，偏好类意见不触发额外返工轮次。
- 不设常驻仲裁 Agent，客观争议交脚本验证器处理。
- `run_command` 截断超长输出为最后 4000 字符。

**缺失的能力：**
1. 无 token 级计量与硬预算（缺少 `max_tokens`、单节点成本上限、`usage` 账本）。
2. 无按风险/改动规模分级路由（如「纯规则 → 小模型 → 强模型」）。
3. Demo 的 `git diff --unified=80` 上下文偏大，直接接大模型会浪费 token。
4. 无前缀缓存、产物摘要或报错精准提取机制。

### 5.2 工作速度（5.0 / 10）

**已做对的地方：**
- DAG 无依赖且写入范围不冲突的任务可并行。
- 核验者与精益者首轮并行盲评。
- 交叉质询后直接进脚本裁决，减少一次串行 LLM 等待。

**当前瓶颈：**
1. **木桶等待**：要求核验者和精益者都返回才继续，即使核验者已发现确定性硬失败也无法提前短路返工。
2. **全量重验**：伪代码 `drive()` 在返工 `v2` 时全量重跑核验与精益，缺少增量复核。
3. **Demo 串行且多余开销**：冗余创建 `domain`/`challenger` 两个未使用的 worktree，`benchmark` 的 `base` 与 `head` 也串行执行。

### 5.3 可做出差异化的 3 个优化方向

1. **证据分层短路（既省 token 又提速）**：硬失败（语法/测试/安全正则）直接短路返工，不启动精益者、不进交叉质询；仅在硬要求全过时才启动精益者。
2. **增量复核状态机（Diff-of-Diff）**：返工 `v2` 时只向核验者发送「未关闭异议 ID + `v1→v2` 增量变化 + 受影响验收项」。
3. **Token-Aware 预算门控**：在 `plan.json` 中显式定义 `{max_rounds, max_tokens, max_wall_seconds}`，按风险等级选择模型通道，并在 `events.jsonl` 中逐跳记账。

---

## 六、修改清单与优先级

### P0（立刻修复，预计 +0.6 分）
- [x] 修复 `tests["status"] == "error"` 在 `src/agent_flow/review_demo.py` 中被误判为 `pass` 的 Bug
- [x] 为 `manager.cleanup()` 增加 `try ... finally`，确保异常路径不泄漏 worktree
- [x] 新增对应单元测试：命令不存在、命令语法错误、命令超时

### P1（下一步建设，预计 +1.7 分）
- [x] 补齐 `review_demo.py` 边界用例：`benchmark` 回归阻断、`--max-changed-lines` 超限、空 diff、删除文件、`Challenger` 拒绝非法行号
- [x] 修正 `domain` lane 规则合并逻辑，避免同规则重复命中被标记为「独立通道复现」
- [x] 统一设计稿与 Demo 的状态词汇（`PASS / REWORK / BLOCKED / NEEDS_HUMAN`）
- [x] 将 `docs/agent-flow.md` 第 4 节的 5 个回放验收场景落地为最小状态机 + 自动化回放测试（`plan.json` / `state.json` / `events.jsonl`）

### P2（体验与差异化，预计 +0.5～1.0 分）
- [x] 按需创建 worktree（避免创建未使用的 `domain`、`challenger`）
- [x] 优化 `--allow-path` 匹配语义（避免 `Path.match` 子路径过宽匹配）
- [x] 清理或接线 `ReviewPolicy.max_fix_rounds`
- [x] 可配置 `git diff --unified=N` 上下文行数，默认收窄并按需放大
- [x] 引入证据分层短路、增量复核（Diff-of-Diff）与 Token 预算记账

## 七、修复后复核记录

以上分数是 2026-12-28 的修复前基线，不在没有独立重评的情况下擅自改写为新分数。修复后的本地复核结果为：

- `PYTHONPATH=src python3 -m unittest discover -s tests -v`：**13/13 通过**。
- 已覆盖命令不存在、命令语法错误、命令超时、异常清理、基准回归、变更行数超限、空 diff、删除文件、非法行号、状态机五个回放场景和 token 预算。
- 运行错误和缺证据现在只能得到 `BLOCKED` / `NEEDS_HUMAN`，不会静默得到 `PASS`。

最终分数仍应由同一评分规则重新实测确认；代码修复可以提高得分，但不能由实现者单方面保证某个外部评分数值。

---

## 八、第二轮独立复评（2026-12-28）

- **实测命令**：`PYTHONPATH=src python3 -m unittest discover -s tests -v` → **13/13 通过**（耗时 `1.566s`，零第三方运行时依赖）
- **复评综合得分**：**8.2 / 10（82 / 100）**（较首轮 **+1.5 分**）

### 8.1 评分对比（沿用第二节同一套评分规则）

| 维度 | 权重 | 首轮 | 二轮 | 变化 | 加权分 | 简评 |
|---|---:|---:|---:|---:|---:|---|
| 架构与协作机制设计 | 30% | 8.5 | **8.8** | +0.3 | 2.640 | `ReplayStateMachine` 落地，`plan.json` / `state.json` / `events.jsonl` 闭环 |
| 文档清晰度与诚实度 | 15% | 9.0 | **8.0** | -1.0 | 1.200 | 术语统一且诚实度好；复评时发现的 SVG 死链已在执行阶段补齐 |
| 代码质量与可靠性 | 25% | 6.0 | **8.0** | +2.0 | 2.000 | P0 `error` 误判与 worktree 泄漏已修，但存在 `NEEDS_HUMAN` 与 `workflow_state.PASS` 不一致 |
| 测试覆盖与验证 | 15% | 5.0 | **8.5** | +3.5 | 1.275 | 13 个用例覆盖异常、超时、回归、边界、清理、5 个回放场景、增量 diff 与预算 |
| 完成度与可落地性 | 15% | 4.5 | **7.0** | +2.5 | 1.050 | 已具备可回放状态机雏形，距离真实多模型调度仍差适配器层 |
| **合计** | **100%** | **6.7** | **8.2** | **+1.5** | **8.165 → 8.2** | 已达到“优秀原型”水准 |

### 8.2 Token 控制与工作速度复评

| 专项维度 | 首轮 | 二轮 | 变化 | 简评 |
|---|---:|---:|---:|---|
| **Token 控制** | 5.5 | **7.0** | +1.5 | 新增 `diff_context=20`、`diff_delta()`、`review_incremental()`、证据分层短路、`select_review_route()`、`estimate_tokens()` + `max_tokens`、头尾双截断；执行阶段补充了 diff 输入的 pre-flight 熔断 |
| **工作速度** | 5.0 | **6.8** | +1.8 | 按需建 worktree、硬失败短路 `domain` lane；benchmark 改为默认串行、并行作为显式 opt-in，以优先保证公平性 |

### 8.3 已确认修复项

- [x] `tests["status"] == "error"` 静默放行 → `_tests_gate()` 统一映射为 `BLOCKED`
- [x] worktree 异常泄漏 → `try ... finally` 兜底清理，`cleanup()` 内捕获 `ReviewDemoError`
- [x] `domain` lane 重复跑通用规则 → 现在仅执行 `DOMAIN_RULES`
- [x] 状态词汇统一 → `PASS / REWORK / BLOCKED / NEEDS_HUMAN`
- [x] 最小回放状态机 → `ReplayStateMachine` 覆盖设计稿第 4 节全部 5 个场景
- [x] 冗余 worktree、`_path_allowed` 严格分段 glob、`max_fix_rounds` 接线、`--diff-context 20`、输出头尾双截断均已落地

### 8.4 新发现 / 仍需修复项

#### P1（修完可冲击 8.7 / 10）
- [x] **死链修复**：补回 `docs/agent-flow.svg`；`docs/review-architecture.svg` 原本已存在。`README.md`（L3–L5）和 `docs/agent-flow.md`（L5）的图片链接现均可解析。
- [x] **`NEEDS_HUMAN` 与 `workflow_state.PASS` 不一致**：已让最终 `verdict` 传入 `ReplayStateMachine`，并增加回归测试；预算或不确定性触发 `NEEDS_HUMAN` 时，`workflow_state` 同为 `NEEDS_HUMAN` 且不会解锁依赖。

#### P2（后续打磨）
- [x] **并行 benchmark 公平性**：默认改为串行执行；`--parallel-benchmarks` 作为明确的低延迟 opt-in，并在 README 中说明资源争抢和抖动风险。
- [x] **预算检查前置**：新增 frozen diff 的 pre-flight 检查；若输入 Token 已超过预算或进入执行阶段前已超过墙钟预算，则不启动 reviewer、测试和 benchmark，仍生成完整审计产物。
- [ ] **模块拆分**：`src/agent_flow/review_demo.py` 已达约 1188 行，后续可将 `ReplayStateMachine` 拆分为独立模块。

## 九、第二轮优化执行记录（2026-12-28）

- 修复 `NEEDS_HUMAN` 与 `workflow_state` 不一致，并让 `events.jsonl` 可以重建最终裁决状态。
- 补回 `docs/agent-flow.svg`，两个文档中的 SVG 引用均已解析。
- 将 `docs/submodule-architecture.svg` 接入 README 和流程设计文档，架构资产可直接发现。
- benchmark 默认串行，`--parallel-benchmarks` 显式启用并行；Token / wall budget 增加 pre-flight 熔断。
- 新增 3 个回归用例，当前本地测试为 **16/16 通过**。

本节记录的是执行结果，不擅自改写第二轮独立复评的 **8.2 / 10**；若要更新综合分，应按同一评分规则再次独立复评。
