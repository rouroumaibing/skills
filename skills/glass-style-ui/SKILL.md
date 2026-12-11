---
name: glass-style-ui
description: >-
  触发词：玻璃质感UI、液态玻璃、毛玻璃分层、表镜玻璃按钮、清透UI、玻璃导航、双端UI样式、手机桌面端样式分化、glass style UI、glassmorphism、去塑料泡泡玻璃、4/8px视觉对齐。
  本 skill 专注玻璃视觉样式的落地：先按移动端或桌面端分端，再共用四层材质底座（自然天光底、安静阅读卡、毛玻璃托底、顶层液态玻璃控件）并严格禁止玻璃叠玻璃；给出表镜无色切割玻璃按钮（静止透明、1px 45 度亮棱、指针悬停或按下才追光）、手机端底部悬浮胶囊导航与安全区、桌面端左侧连续毛玻璃侧栏与单轴左齐的差异化容器配方，以及四档字阶、4/8px 间距令牌、五项视觉对齐与安全底座。产出可直接落地的 CSS 令牌与结构规范；不涉及需求调研、PRD/DRD、信息架构或完整设计流程。
metadata:
  agent_created: true
  version: "1"
---

# 玻璃质感 UI · 分端样式规范

## 为什么这样设计

玻璃质感在手机和桌面上不是同一套东西：手机是拇指操作 + 竖屏单列 + 系统安全区，导航要沉到底部做成悬浮胶囊；桌面是鼠标 + 宽视口多栏 + 常驻侧栏，玻璃要连成一片托住整个工作区。把两端硬套一套样式，结果就是手机上按钮挤成一团、桌面上底栏空荡失真。

所以本 skill 把规则拆成两层：**共享底座**（材质、色彩、排版、安全，两端一致）和**分端容器**（导航形态、分栏结构、浮层、指针反馈，两端分化）。先判端，再取底座，最后套容器。

## 第一步：先判端，再动手

在写任何样式前先确定目标端。判据如下，不要跳过：

| 判据 | 移动端 | 桌面端 |
| :--- | :--- | :--- |
| 主要输入 | 触摸 | 鼠标 / 触控板 |
| 视口形态 | 窄屏竖屏，窄于约 520px 时满屏 | 宽视口，内容居中窗口 |
| 导航承载 | 底部悬浮胶囊 + 独立主操作圆钮 | 左侧连续毛玻璃侧栏 + 顶栏 + 底栏 |
| 内容布局 | 单列纵向流，详情走半屏浮层 | 多栏 grid，主区与侧区并列 |
| 玻璃重心 | 顶层控件（导航、按钮、滑块） | 侧栏与顶栏的大面积托底玻璃 |

用户没说明时先问一句目标端；两端都要就分别产出两套，不要混在一张样式表里。

## 共享底座（两端一致）

### 1. 四层材质分家，严禁玻璃叠玻璃

| 层 | 角色 | 基线参数（可按主题缩放） | 禁忌 |
| :--- | :--- | :--- | :--- |
| Z0 天光底 | 环境空气感 | 极淡天蓝 / 暖象牙 / 海玻璃青，浓度 0.16–0.34；深色底用近黑 + 极弱冷光 0.10–0.18；叠约 1.8% 纸纹颗粒 | 禁 3 团以上高饱和极光、禁高频 AI 紫粉色值、禁花哨 3D 波纹壁纸 |
| Z1 阅读卡 | 承载 80%+ 的文字列表 | 浅色 `rgba(255,255,255,0.78–0.84)` / 深色 `rgba(255,255,255,0.05)`，单层 1px 微暗边 + 双层柔影 | 禁宽白 `inset` 塑料枕头倒角、禁厚糖果反光条 |
| Z2 毛玻璃托底 | 侧栏 / 菜单 / 浮窗 / 抽屉 | `blur(24–64px)` + 约 2.5% 内联 SVG `feTurbulence` 物理微噪点 | 禁无噪点的平滑塑料感 |
| Z3 液态玻璃控件 | 导航 / 按钮 / 滑块 / 透镜 | `mask-composite: exclude` 切 1px 45 度亮棱，静止近透明，动才追光 | 禁在 Z3 上再叠一层透光玻璃（同 Z 轴组 <= 1 层） |

全屏仅保留 1–3 处视觉主角在玻璃内部透出减浓 55% 以上的淡光，其余卡片保持中性干净。核心原则：**装文字的卡安静，托底的玻璃带噪点，可点的控件才有锐利亮棱**。

### 2. 表镜无色切割玻璃按钮（核心配方）

静止态近乎无色，靠伪元素切出薄脆的 1px 亮棱；只有指针划过或手指按下时，才在玻璃内部亮起柔和追光。这样既保留玻璃质感，又没有上下厚白反光的塑料泡泡感。

```css
/* 1px 45 度锐利切割亮棱：不占内部空间、不发糊 */
.lg-rim { position: relative; }
.lg-rim::before {
  content: "";
  position: absolute;
  inset: 0;
  border-radius: inherit;
  padding: 1px;
  pointer-events: none;
  z-index: 2;
  background: linear-gradient(135deg,
    rgba(255,255,255,1) 0%, rgba(15,24,36,0.14) 44%,
    rgba(15,24,36,0.11) 60%, rgba(255,255,255,0.94) 100%);
  -webkit-mask: linear-gradient(#fff 0 0) content-box, linear-gradient(#fff 0 0);
  -webkit-mask-composite: xor;
  mask-composite: exclude;
}
/* 静止透明；--mx/--my 由 pointermove 写入，交互态才显色 */
.lg-btn {
  position: relative; overflow: hidden; border: none;
  border-radius: 999px; height: 36px; padding: 0 22px 1px;
  background-color: rgba(255,255,255,0.46);
  backdrop-filter: blur(24px) saturate(190%);
  color: #141C26;
}
.lg-btn:hover, .lg-btn:active {
  background-image: radial-gradient(112px circle at var(--mx,50%) var(--my,20%),
    rgba(120,192,255,0.36) 0%, transparent 72%);
}
```

配套的追光逻辑只需监听指针位置，不改 DOM 结构：

```js
document.querySelectorAll(".lg-btn, .lg-rim").forEach((el) => {
  el.addEventListener("pointermove", (e) => {
    const r = el.getBoundingClientRect();
    el.style.setProperty("--mx", `${(e.clientX - r.left).toFixed(1)}px`);
    el.style.setProperty("--my", `${(e.clientY - r.top).toFixed(1)}px`);
  });
});
```

### 3. 排版、间距与视觉对齐

- **四档字阶**：唯一主角数字 48–62px / 字重 300–400 / 行高 1.02，配收窄字距；页面标题 15–30px 单一字重（禁一个中文词前粗后细混拼）；正文 13.5–15px / 500；辅助信息 11–12.5px 低饱和灰。自检：转灰模糊后仍能 1 秒分出主次。
- **4/8px 令牌**：`--sp-1:4px` 到 `--sp-8:32px`（4/8/12/16/20/24/32），杜绝 7px/13px 这类随手数；组内紧（2–4px）< 行距（12px）< 卡外留白（16–24px）。
- **禁双边框套娃**：卡内嵌输入框、统计格、画布去掉黑灰实线外框，改用 3%–6% 同色系浅底色差承托；同心圆角满足 `R_inner = max(0, R_outer - Padding)`。
- **五项视觉对齐**：超大数字 `margin-left:-2px` 抵消字形留白；播放三角 `translateX(1px)`；胶囊 `padding-bottom:1px` 且带图标时左边距收窄；数字与单位 `align-items:baseline`；全局 `font-variant-numeric:tabular-nums`。

### 4. 安全底座（两端都要）

- 视口用 `100dvh` 不用 `100vh`；补 `viewport-fit=cover`、`overscroll-behavior:contain`、`-webkit-tap-highlight-color:transparent`、`user-select:none`、`touch-action`、`:active` 反馈、`prefers-reduced-motion`。
- 文本输入框字号 >= 16px，避免聚焦时整页被放大。
- 在低调的设置入口提供深浅色切换、玻璃通透度调节与降低透明度（Reduce Transparency）实底回退：`backdrop-filter:none` + 实底背景。
- 用户输入一律走 `textContent` 或显式转义，严禁拼进 `innerHTML`；图标用统一线宽内联 SVG，不用 Emoji。
- 字体只用开源授权的无衬线中文字体栈，禁闭源系统字体名与外链字体，保证离线双击即开。

## 分端容器（按第一步结果二选一）

### 移动端容器

- **视口**：窄屏设备满屏 `100dvh`、无圆角无外影；在宽屏预览时按真机比例（约 393×852）居中呈现、内部滚动。读 `env(safe-area-inset-top/bottom)` 注入顶部与底部占位，避免刘海与底部指示条遮挡。
- **底部导航**：悬浮胶囊 Tab Bar，`border-radius:999px`、`padding:4px`、高约 56px，选中态用另一层绝对定位胶囊滑动；主操作是独立圆形按钮（约 56px）贴在导航右侧，二者同处底栏容器、不要叠放。底栏下缘要留出安全区内边距。
- **内容流**：单列纵向卡片；详情用自下而上的半屏浮层（Sheet），带顶部抓手条与 `blur` 托底。
- **指针反馈**：以 `pointerdown` 追光为主，手指按下即亮；顶部留状态栏 / 灵动岛占位，设置入口收在右上角小图标里。

### 桌面端容器

- **视口**：内容居中窗口，`100dvh` 满高；主结构用 `grid-template-columns: 224px 1fr`（侧栏宽度可按主题调），侧栏 + 主区 + 顶栏 + 底栏四块拼合。
- **左侧连续侧栏**：一整片毛玻璃从顶到底，`blur(36px)` + 微噪点；选中项用滑动胶囊高亮，导航图标锁死 20×20 占位槽，保证所有文字左缘钉在同一垂线。
- **顶栏与底栏**：顶栏约 52px 高、`blur` 更强（约 64px）作视觉收口；底栏做常驻任务栏，失焦状态下关掉 `backdrop-filter` 让位给当前窗口。
- **多栏主区**：用 2–3 栏 grid 分配主次（例如 `1.44fr 0.76fr`）；列表分割线从文字左对齐轴起笔（约 `left:52px`，跳过图标圈），实现单轴左齐。
- **指针反馈**：以 `hover` 追光为主，悬停即亮；窗口状态（激活 / 失焦）要有玻璃通透度差异。

## 交付前自检

按端逐条过，任一条不满足都算未完成：

- [ ] 已明确目标端，导航形态与该端一致（移动底栏 / 桌面侧栏），没有混用
- [ ] 四层材质分家，同 Z 轴组无第二层透光玻璃，装文字的卡安静
- [ ] 表镜按钮静止透明、有 1px 45 度亮棱、仅交互时追光，无厚白塑料倒角
- [ ] 四档字阶 + 4/8px 令牌 + 五项视觉对齐齐全
- [ ] 移动端：安全区、满屏 100dvh、底部胶囊导航；桌面端：连续侧栏、单轴左齐、顶栏底栏
- [ ] 安全底座齐全（dvh / safe-area / 触控 detox / 输入框字号 / 降透回退 / 减弱动效 / 无 innerHTML 直拼 / 无 Emoji 图标 / 开源字体）
