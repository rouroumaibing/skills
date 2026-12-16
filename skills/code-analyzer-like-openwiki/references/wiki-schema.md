# Wiki 文档 Schema 细则 — code-analyzer-like-openwiki

> SKILL.md「Onboarding Track Schema」「Feature Story Document Schema」的完整展开。通用约束（严禁凭空构想、附 `file:line`）对全部文档生效。

## Onboarding Track Schema（`onboarding` 模式，按阅读顺序产出 00–07）

- **00-preface**：明确受众（纯新手、不限语言）、读完可达成的 3 个终态（起环境 / 第一个 PR / 解决一类问题）、阅读顺序与文档使用约定。
- **01-mental-models**：列出 4–6 个最关键心智模型，每条来自 ADR 或设计文档，附 `file:line`；解释"为什么这样设计"而非"是什么"。
- **02-concept-primers**：对 Go modules / Vue3 SPA / K8s-Kind / Gin-GORM / Keycloak 各写一段"是什么 + 在本项目干嘛 + 新手注意点"，不得假设读者懂该语言。
- **03-local-setup**：逐步操作，每步「命令 → 预期结果 → 验证命令」三段式；末尾给本地访问地址 + 冒烟清单。所有命令须通过 Phase 3b 自验证。
- **04-reading-path**：给出 5 个具体文件 + 顺序 + 每个为什么读，附 `file:line`。
- **05-first-pr**：一个低风险真实首任务，完整步骤 + 验证 gate（`go build/vet/test` 或 `pnpm build/test` 依仓而定）。
- **06-troubleshooting**：3–8 条真实雷区，每条「现象 → 原因 → 解决 → `file:line`」。
- **07-whos-who**：子系统/模块归属与"去哪问"，可引用设计文档 owner / 决策记录。

## Feature Story Document Schema（完整模板）

每个生成的 Feature Story 遵循以下结构：

```markdown
### Feature Story: [功能名称]

> **Story ID:** STORY-XXX-001
> **Core Entry:** `src/controllers/xxx.controller.ts -> handleXxx()`
> **Affected Subsystems:** `ServiceA`, `ServiceB`, `MQ`, `ServiceC`

#### 1. 业务场景描述 (Business Context)
- **Actor:** 触发该流程的角色（如未登录用户 / Cron 任务）
- **Goal:** 该流程要达成的终态业务目标
- **Pre-conditions:** 触发该流程的前置条件

#### 2. 核心执行时序图 (Feature Sequence Diagram)
（Mermaid sequenceDiagram，异步链路须画出 Message Broker 节点，
 标注 Publish 与 Consume；步骤表格标明 [MQ Produce] 与 [MQ Consume] 锚点）

#### 3. 核心步骤与代码追踪 (Execution Trace)
| 步骤 | 环节类型 | 业务逻辑说明 | 关键代码/函数 (文件+行号) | 影响数据/状态 |
|------|----------|-------------|--------------------------|--------------|
| Step 1 | HTTP API | 请求入参校验与鉴权 | `src/controllers/auth.ts:15` | - |
| Step 2 | MQ Produce | 投递消息至消息队列 | `src/producers/event.ts:30` | Topic: `user-events` |
| Step 3 | MQ Consume | 订阅消息并更新状态 | `src/consumers/notify.ts:45` | DB: `users` 表更新 |

#### 4. 边界条件与异常处理 (Edge Cases & Errors)
- **异常 A:** 处理说明及对应代码捕获位置（如 `src/errors/auth.ts:12`）。
```