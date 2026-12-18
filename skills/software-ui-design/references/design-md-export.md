# DESIGN.md 导出细则 — software-ui-design

> 本文件是 `SKILL.md` 阶段9「写入文档」第⑤项的条件导出细则。只在阶段9 触发导出时读取；默认不生成 DESIGN.md。

## 何时导出

仅当这份视觉规格需要交给独立小组/独立编码 agent 长期消费（即「最终设计文档」章节里不该合并成单文件的那类场景）时，才把 SKILL.md 阶段9 ①里的色彩/字体/间距**理由（不只是数值表）**整理成一份独立的 `DESIGN.md`。

## 格式要求

- 遵循 google-labs-code/design.md 的格式：**以 prose（设计意图的叙述）为主、token 作为被 prose 引用的具名常量**，不要只填一张数值表。
- **格式细节一律以官方 `spec` 命令实时获取为准，本skill 不复制任何 schema**——该规范当前是 alpha、格式仍在变，本地抄一份副本必然过期：
  - 查看规范原文：`npx @google/design.md spec`（加 `--rules` 会连 lint 规则表一起输出），不必先建好文件。
  - 校验产出：`npx @google/design.md lint DESIGN.md`；Windows/PowerShell 下改用 `designmd` 别名，避免 `.md` 后缀触发文件关联导致的静默失败。

## 与 DRD 的关系

DESIGN.md 只是 DRD 视觉规格面向编码 agent 的一种**导出形态**，不是 DRD 的替代或等价物，真相源始终是 DRD。
