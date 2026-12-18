---
name: multi-agent-github-mr-review
description: "触发词：@某agent+MR链接、GitHub MR 检视、PR review、本地生成代码后自检、提交前代码审查、第一性原理审查、根因审查、方案推演。十阶段对抗式代码审查流水线：对 GitHub MR 产出行级 DiffNote 并阻塞合入，内嵌根因/意图/二阶影响/最强反对者等深度质疑点；无 MR 的本地自检场景，套用相同检查维度对本地 diff/分支审查并直接输出意见集。"
metadata:
  version: "2"
---

# GitHub MR Review — 10 阶段全链路代码检视

> **上一步**: 无（由群内 @某agent+MR链接 触发）| **下一步**: 无（闭环后通知完成）

## 价值门禁

这不是"用 gh pr diff 看一眼"——是**双 agent 对抗式结构化代码审查**，产出可追溯的行级意见并阻塞合入直到闭环。
和 multi-agent 内部 review 链的区别：内部链是 author 自驱（quality-gate → request-review → merge-gate）；
本 skill 是**外部触发**（群里 @某agent+MR链接），检视对象是外部 MR，产出物是 MR 上的行级 DiffNote。

**本地自检模式（无 GitHub MR 时）**：当用户在本地生成 / 修改代码后要求"提交前自检 / 代码审查"但无可贴 MR 链接，进入本地模式——Phase 1 改为识别本地 diff / 分支（`git diff <base>...HEAD` 替代 `gh pr diff`），Phase 3 套用相同检查维度产出意见集，Phase 6/7/10 的 GitHub 提交与群通知跳过、改为把意见集直接回给用户；其余对抗验证（Phase 4/5）不变。

## 10 阶段速查

```
Phase 1  监听触发    群内 @某agent+MR链接 → 解析 MR URL → propose_thread 开检视 thread
Phase 2  检视准备    clone 代码 → gh pr diff → 构建代码知识（文件树+变更范围+依赖关系）
Phase 3  代码检视    检视 agent A 逐文件审查 → 产出 P1/P2/P3 三级意见（附行号+证据）
Phase 4  意见验证    验证 agent B adversarial verify → 逐条质疑 + 反向审视（Q5）→ 确认/推翻/降级每条意见
Phase 5  辩论收敛    A↔B 最多 3 轮辩论 → 不一致以检视 agent A 为准 → 输出最终意见集
Phase 6  提交意见    行级 DiffNote 批量提交到 MR → 设置 review blocking（REQUEST_CHANGES）
Phase 7  通道通知    群通知 MR 作者：有 N 条检视意见需处理 + 意见摘要
Phase 8  等修改      监听"已修改完成"消息 → hold_ball 等待（事件驱动优先）
Phase 9  审视修改    检视 agent A 逐条确认修改是否修在根因 → 仍有问题 / 只消症状 → 回 Phase 6 补充意见
Phase 10 闭环       resolve discussions → 门禁审批（0 P1/P2 → APPROVE）→ 群通知完成
```

## 分工

| 角色 | 职责 | 约束 |
|------|------|------|
| **检视 agent A** | Phase 3 逐文件审查，产出三级意见；Phase 9 复审修改 | ≠ MR 作者 |
| **验证 agent B** | Phase 4 对抗验证，逐条质疑检视意见 | ≠ 检视 agent A，≠ MR 作者 |
| **协调 agent** | Phase 1 触发+开 thread，Phase 7/10 通知，全程协调 | 可由 A 或 B 兼任，但不做检视/验证 |

> **no self-review 铁律**：检视 agent A ≠ 验证 agent B ≠ MR 作者。跨 family 优先。

## 深度质疑点（内嵌于 Phase 2/3/4/9，不新增阶段）

逐行找 bug 只是检视的底线。以下质疑点嵌入对应阶段执行，防止检视停在"直接效果"层；每个质疑点要么产出带证据的结论，要么明确写"未发现 / 未被推翻 / 未触发"。

| # | 质疑点 | 挂载阶段 | 核心要求 |
|---|--------|----------|----------|
| Q1 | 根本质疑 | Phase 3 建议 + Phase 9 判定 | 每条意见的 suggestion 须指向根因；修改只消症状未动根因判 `SYMPTOM_PATCHED`，不判 RESOLVED |
| Q2 | 意图质疑 | Phase 2 + Phase 4 | 核对 MR 声称解决的问题 vs 代码实际行为；作者把症状当原因、把手段当目标时，直接指出更值得解决的问题 |
| Q3 | 影响推演 | Phase 3 | 触发条件满足时推演二阶、三阶影响：其他模块、用户行为、系统复杂度、长期维护成本 |
| Q4 | 跨领域参照 | Phase 3 | 方案选型类 MR 检索其他领域的类似解法，输出 P3 观察项；未发现则写"未发现更优参照" |
| Q5 | 最强反对者 | Phase 4 | 验证 agent B 对 A 的方案级结论找反例与边界；找不到推翻证据时明确输出"X 未被推翻" |
| Q6 | 认知成本 | Phase 3 | 以"零上下文强工程师"视角审 MR delta 的命名 / 抽象 / 职责清晰度；历史遗留只记观察不阻塞 |

触发条件、执行方式与输出级别见 [refs/core-knowledge.md](refs/core-knowledge.md)「深度质疑点」。

## 详细文档

| 文档 | 内容 |
|------|------|
| [refs/core-knowledge.md](refs/core-knowledge.md) | 核心知识：角色分离、三级意见、Inbound 五问、复杂 PR 策略、深度质疑点、复用关系 |
| [refs/phase-details.md](refs/phase-details.md) | 10 阶段详细执行规范（触发条件、步骤、命令、输出格式） |
| [refs/closing-flow.md](refs/closing-flow.md) | 收尾流程：Phase 6-10 操作清单 + 闭环标志 |
| [refs/reference.md](refs/reference.md) | 速查表 + 常见错误 + skill 区别 + 通知通道 + 测试记录 |
