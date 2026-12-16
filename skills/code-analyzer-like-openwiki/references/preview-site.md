# 本地预览站点生成模板 — code-analyzer-like-openwiki

> SKILL.md Phase 4（Docsify + Python 预览）的完整模板汇总。生成位置 `<项目根>/docs/wiki/<YYYYMMDD-wiki>/`；`docs/wiki/` 不存在时自动创建。

## index.html（Docsify 入口，全文）

```html
<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8">
  <title>OpenWiki Architecture Docs</title>
  <meta http-equiv="X-UA-Compatible" content="IE=edge,chrome=1" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0, minimum-scale=1.0">
  <link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/docsify@latest/lib/themes/vue.css">
</head>
<body>
  <div id="app"></div>
  <script>
    window.$docsify = {
      name: 'OpenWiki',
      repo: '',
      homepage: 'README.md',
      loadSidebar: true,
      subMaxLevel: 3,
      search: { placeholder: '搜索文档...' }
    };
  </script>
  <script src="https://cdn.jsdelivr.net/npm/docsify@latest/lib/docsify.min.js"></script>
  <script src="https://cdn.jsdelivr.net/npm/docsify@latest/lib/plugins/search.min.js"></script>
  <script type="module">
    import mermaid from 'https://cdn.jsdelivr.net/npm/mermaid@latest/dist/mermaid.esm.mjs';
    mermaid.initialize({ startOnLoad: true });
    window.mermaid = mermaid;
  </script>
  <script src="https://cdn.jsdelivr.net/npm/docsify-mermaid@latest/dist/docsify-mermaid.js"></script>

  <!-- 右上角「重新生成」按钮：调用本地 wiki_server.py 的 /refresh 端点刷新依赖 -->
  <button id="wiki-refresh-btn" style="position:fixed;top:12px;right:12px;z-index:9999;padding:6px 12px;border:1px solid #4a90d9;border-radius:6px;background:#fff;color:#4a90d9;cursor:pointer;font-size:13px;box-shadow:0 1px 4px rgba(0,0,0,.15)">⟳ 重新生成</button>
  <span id="wiki-toast" style="position:fixed;top:14px;right:120px;z-index:9999;font-size:13px;color:#333"></span>
  <script>
    (function () {
      var btn = document.getElementById('wiki-refresh-btn');
      var toast = document.getElementById('wiki-toast');
      if (!btn) return;
      btn.onclick = function () {
        btn.disabled = true; btn.textContent = '刷新中…';
        fetch('/refresh').then(function (r) { return r.json(); }).then(function (j) {
          toast.textContent = (j.status === 'pass')
            ? '✅ 已更新为最新'
            : '⚠️ ' + (j.message || j.status);
        }).catch(function (e) {
          toast.textContent = '❌ 刷新失败: ' + e.message;
        }).then(function () {
          btn.disabled = false; btn.textContent = '⟳ 重新生成';
          setTimeout(function () { toast.textContent = ''; }, 5000);
        });
      };
    })();
  </script>
</body>
</html>
```

## _sidebar.md（导航侧边栏，模式感知）

- **`reference` 模式**（按类型分组）：

```markdown
* **概览 (Overview)**
  * [项目概览与技术栈](overview.md)

* **系统架构 (Architecture)**
  * [架构设计与分层](architecture.md)
  * [领域模型与实体关系](domain-models.md)

* **业务链路 (Workflows & Stories)**
  * [核心工作流](workflows.md)
  * [Feature Stories](stories.md)

* **API 参考 (API Reference)**
  * [模块定义与源码索引](api-reference.md)
```

- **`onboarding` 模式**（按阅读顺序，含 00–07 教程轨道 + reference 文档作为深入参考）：

```markdown
* **新人上手教程（建议按顺序读）**
  * [00 · 序言：你能做到什么](00-preface.md)
  * [01 · 核心心智模型](01-mental-models.md)
  * [02 · 跨语言概念 primer](02-concept-primers.md)
  * [03 · 本地起环境](03-local-setup.md)
  * [04 · 该先读哪 5 个文件](04-reading-path.md)
  * [05 · 你的第一个 PR](05-first-pr.md)
  * [06 · 排障与雷区](06-troubleshooting.md)
  * [07 · 模块归属与去哪问](07-whos-who.md)

* **深入参考（按需查阅）**
  * [项目概览与技术栈](overview.md)
  * [架构设计与分层](architecture.md)
  * [领域模型与实体关系](domain-models.md)
  * [核心工作流](workflows.md)
  * [Feature Stories](stories.md)
  * [模块定义与源码索引](api-reference.md)
```

## README.md（聚合首页，物理拼接）

- **`reference` 模式**：

```markdown
# OpenWiki — [项目名]

> 自动生成于 YYYY-MM-DD | 源码溯源技术 Wiki

[include: overview.md]
[include: architecture.md]
[include: domain-models.md]
[include: workflows.md]
[include: stories.md]
[include: api-reference.md]
```

- **`onboarding` 模式**（教程轨道在前，深入参考在后）：

```markdown
# OpenWiki — [项目名] · 新人上手教程

> 自动生成于 YYYY-MM-DD | onboarding 模式 | 纯新手按顺序读到 [07 · 模块归属与去哪问] 即可动手

[include: 00-preface.md]
[include: 01-mental-models.md]
[include: 02-concept-primers.md]
[include: 03-local-setup.md]
[include: 04-reading-path.md]
[include: 05-first-pr.md]
[include: 06-troubleshooting.md]
[include: 07-whos-who.md]
[include: overview.md]
[include: architecture.md]
[include: domain-models.md]
[include: workflows.md]
[include: stories.md]
[include: api-reference.md]
```

> 实际生成时将各 `.md` 文件内容拼接至 `README.md`（Docsify 不支持 include 语法，需物理拼接）。onboarding 模式按上方顺序拼接，保证 README 首页即为教程序章。

## 输出目录树（onboarding 模式）

```
docs/wiki/20260730-wiki/
├── 00-preface.md           # [onboarding] 序言：受众与终态目标
├── 01-mental-models.md     # [onboarding] 核心心智模型（溯源 ADR/设计文档）
├── 02-concept-primers.md   # [onboarding] 跨语言概念 primer
├── 03-local-setup.md       # [onboarding] 本地起环境（逐步 + 验证）
├── 04-reading-path.md      # [onboarding] 新人先读哪 5 个文件
├── 05-first-pr.md          # [onboarding] 第一个 PR 走查 + gate
├── 06-troubleshooting.md   # [onboarding] 排障与雷区
├── 07-whos-who.md          # [onboarding] 模块归属与去哪问
├── overview.md             # Overview & Getting Started
├── architecture.md         # System Architecture（含全局架构图）
├── domain-models.md        # Domain Models & Core Concepts（含 ER 图）
├── workflows.md            # Key Workflows & Call Chains（含时序图）
├── stories.md              # Feature Stories（含异步链路时序图）
├── api-reference.md        # API & Module Reference（含源码索引）
├── index.html              # Docsify 入口（Phase 4 默认生成，含「重新生成」按钮）
├── _sidebar.md             # Wiki 导航侧边栏（模式感知：分组 / 阅读顺序）
├── wiki_server.py          # 本地预览服务器 + /refresh 端点（从本 skill 复制）
└── wiki_refresh.py         # 依赖刷新 + 健康检验 + 回退（从本 skill 复制）
```

## Step 4 预览卡片文案模板

```
OpenWiki 文档已成功生成并启动本地预览！

本地查看交互式 Wiki 网页：
1. 终端切换到文档目录: cd docs/wiki/<YYYYMMDD-wiki>/
2. 启动服务: python3 wiki_server.py 8000
3. 浏览器访问: http://localhost:8000
   （支持 Mermaid 架构图渲染、侧边栏导航、全文搜索）
4. 右上角「⟳ 重新生成」按钮：一键刷新依赖到 @latest（资产异常时自动回退）
```

`onboarding` 模式额外提示：建议从 `00-preface.md` 开始按顺序阅读；若只想查架构细节，用侧边栏「深入参考」分组。