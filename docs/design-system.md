# FinRAG Saturn 视觉设计规范

> 深空金环 · Deep-space gold ring
> 版本 0.1 · 2026-11-04

![FinRAG Saturn 界面预览](ui-preview.png)

## 1. 设计概念

FinRAG Saturn 的视觉把「土星环」翻译为产品的核心能力：

| 视觉元素 | 产品语义 |
| --- | --- |
| 行星 | 金融知识本体：财报、研报、公告、监管文件 |
| 三道轨道环 | 分层知识组织与多级检索（BM25、向量、RRF 融合） |
| 中央竖脊 | 文档页脊，强调原文定位与引用可溯源 |
| 环内三道横线 | 文本块与知识层，克制表达「文档」而非具象插画 |
| 深海军蓝 | 本地优先、稳定、机构级基础设施 |
| 土星金 | 金融价值与可信引用，仅用于强调，不大面积铺底 |

关键词：**沉稳、精确、可溯源、克制的高级感**。

避免：霓虹紫渐变、彩虹色星球、卡通化描边、纯黑 `#000` 背景、大面积金色填充。

## 2. 标志与图标

![FinRAG Saturn 应用图标](../assets/brand/saturn-app-icon-128.png)

| 文件 | 用途 |
| --- | --- |
| [`saturn-mark.svg`](../assets/brand/saturn-mark.svg) | 透明底品牌符号，用于深色背景、页头、加载态 |
| [`saturn-app-icon.svg`](../assets/brand/saturn-app-icon.svg) | 圆角方形应用图标源文件 |
| [`saturn-app-icon-512.png`](../assets/brand/saturn-app-icon-512.png) | 高清位图，GitHub / 商店 / 文档 |
| [`saturn-app-icon-128.png`](../assets/brand/saturn-app-icon-128.png) | Streamlit `page_icon`、favicon |
| [`saturn-logo-on-dark.svg`](../assets/brand/saturn-logo-on-dark.svg) | 深色背景横向组合标志 |
| [`saturn-logo-on-light.svg`](../assets/brand/saturn-logo-on-light.svg) | 浅色背景横向组合标志（README 浅色模式） |

### 构图

- 行星居中，三道椭圆轨道统一倾斜 `-16°`，环宽由外向内递减。
- 行星使用左上方高光、右下方阴影，保持球体感；环带前端覆盖行星下缘，后端被行星遮挡。
- 竖脊线延伸出行星上下方，不与轨道同角度，形成「轨道 + 页脊」的双重读法。
- 应用图标使用 `118/512` 圆角、深空渐变底、极轻金色描边和稀疏星点。

### 使用规则

- 最小尺寸：品牌符号 ≥ `24px`；应用图标 ≥ `32px`；横向组合标志宽度 ≥ `180px`。
- 安全边距 ≥ 符号宽度的 `25%`，图标内不叠加文字。
- 不要旋转、拉伸、改色、加投影或描边；不要用金色以外的强调色替换环带。
- 深色背景使用 `on-dark` 组合标志，浅色背景使用 `on-light` 组合标志。
- 小尺寸优先使用应用图标位图，避免细环在低分辨率下丢失。

## 3. 色彩

| Token | 色值 | 用途 | 对 `#0B1220` 对比度 |
| --- | --- | --- | --- |
| `--fs-void` | `#070C16` | 页面最深层、渐变终点 | — |
| `--fs-night` | `#0B1220` | 页面主背景 | — |
| `--fs-surface` | `#111A2B` | 卡片基础层 | — |
| `--fs-surface-2` | `#162135` | 卡片渐变亮端、侧边栏 | — |
| `--fs-text` | `#E8EDF7` | 标题与正文主色 | 15.95:1 |
| body text | `#D7DEEA` | Markdown 正文 | 13.84:1 |
| `--fs-muted` | `#93A0B8` | 标签、说明、次级信息 | 7.10:1 |
| `--fs-gold` | `#E3B353` | 主强调、主按钮、活动态 | 9.66:1 |
| `--fs-gold-bright` | `#F4D68C` | 高亮文字、重点数值、环带高光 | 13.23:1 |
| `--fs-gold-deep` | `#B9852F` | 金色阴影与分隔线 | 5.76:1 |
| `--fs-ice` | `#8FB7D9` | 检索排名、相似度、次级数据 | 8.87:1 |
| `--fs-danger` | `#E57373` | 错误状态 | — |

- 主按钮文字使用 `#1A1204`，与金色渐变对比度约 `9.57:1`。
- 金色是**强调色**，用于 1 个主操作、活动页签、引用编号和数值；不要用于大段正文或整块背景。
- 分隔线使用 `rgba(232, 237, 247, 0.08)`；需要更明确层级时使用 `0.15`。
- 页面背景叠加两处极低透明度径向光：右上金色 `rgba(227,179,83,0.13)`、左上冷蓝 `rgba(143,183,217,0.08)`。

## 4. 字体

本地优先，不加载外部字体；使用系统中立无衬线字体。

```css
--fs-font-sans: Inter, "Segoe UI", "PingFang SC", "Microsoft YaHei",
  "Noto Sans SC", system-ui, sans-serif;
--fs-font-mono: "JetBrains Mono", "SFMono-Regular", Consolas,
  "Liberation Mono", monospace;
```

| 层级 | 字号 | 字重 | 行高 | 备注 |
| --- | --- | --- | --- | --- |
| Hero 标题 | `clamp(1.9rem, 3.2vw, 2.7rem)` | 650 | 1.06 | `Saturn` 使用 `--fs-gold-bright` |
| 页面标题 | `1.4rem–1.6rem` | 600 | 1.3 | 保持负字距 `-0.01em` |
| 区块标题 | `1.05rem–1.2rem` | 600 | 1.4 | 与上方内容留 `1.2rem` |
| 正文 | `0.95rem–1rem` | 400 | 1.65 | 中文优先 1.65，英文 1.55 |
| 卡片元信息 | `0.84rem` | 400/500 | 1.5 | 路径使用 `--fs-muted` |
| 眉题 / 标签 | `0.68rem–0.72rem` | 600 | 1.4 | 全大写，字距 `0.12em–0.24em` |
| 代码 / 原文片段 | `0.82rem` | 400 | 1.6 | 等宽字体，保留换行与空白 |

## 5. 布局与组件

### 页面骨架

- 内容最大宽度 `1180px`，桌面内边距 `2.4rem 2.2rem 4rem`，移动端 `1.6rem 1rem 3rem`。
- 间距以 `8px` 为基准：`8 / 12 / 16 / 24 / 32`。
- 圆角：Hero `24px`；卡片 `12–14px`；输入框与按钮 `11–14px`；标签 `999px`。

### Hero

- 单行横向布局：品牌符号 `112px` → 眉题 / 标题 / 标语 → 右侧能力标签。
- 背景为深空渐变，叠加两道极淡椭圆轨道线；金色描边透明度不超过 `0.20`。
- 移动端允许换行，能力标签左对齐。

### 页签

- 胶囊式顶部圆角，默认文字 `--fs-muted`。
- 选中态使用淡金底 `rgba(227,179,83,0.07)`、亮金文字、2px 金色渐变下划线。
- 页签数量保持 2–4 个，避免横向滚动。

### 卡片

用于引用来源与检索片段：

- 背景为 `--fs-surface` 到 `--fs-void` 的低对比渐变，左侧 2px 金色竖线。
- 引用编号使用金色徽章；检索排名使用冷蓝徽章，相似度使用冷蓝数值。
- 原文片段使用等宽字体并保留换行，不截断、不省略。
- 卡片之间只用 `8px` 垂直间距，不使用分割线。

### 指标与状态

- 侧边栏指标卡：小号全大写标签 + 大号金色数值 + 等宽数字。
- 警告 / 信息 / 错误沿用 Streamlit 容器，统一圆角与深色底，不使用高饱和铺底。
- 上传区使用金色虚线边框与 `rgba(227,179,83,0.035)` 淡金底。

### 按钮

- 主按钮：金色渐变、深色文字、轻微上浮与金色阴影。
- 次按钮：透明深色底、`0.15` 白色描边；悬停时描边与文字转金。
- 动效 `150ms`，并遵循 `prefers-reduced-motion`。

## 6. Streamlit 落地

| 文件 | 职责 |
| --- | --- |
| [`.streamlit/config.toml`](../.streamlit/config.toml) | 深色主题基色、主色、字体类别 |
| [`src/finrag_saturn/ui/streamlit_app.py`](../src/finrag_saturn/ui/streamlit_app.py) | 品牌 CSS、Hero、侧边栏标志、引用与检索卡片 |
| [`assets/brand/`](../assets/brand) | 标志、应用图标与位图导出 |

启动：

```bash
streamlit run src/finrag_saturn/ui/streamlit_app.py
```

主题映射：

| Streamlit 配置 | 值 |
| --- | --- |
| `base` | `dark` |
| `primaryColor` | `#E3B353` |
| `backgroundColor` | `#0B1220` |
| `secondaryBackgroundColor` | `#131D30` |
| `textColor` | `#E8EDF7` |
| `font` | `sans serif` |

页面图标读取 `assets/brand/saturn-app-icon-128.png`；文件缺失时回退为 🪐。品牌符号以 base64 内联，避免额外网络请求，同时保持本地优先。

## 7. 可访问性

- 正文、次级文字和金色强调在深色背景上均达到 WCAG AA，主文本达到 AAA。
- 不只依赖颜色传达状态：引用编号、排名、相似度均有文字说明。
- 主按钮深色文字与金色底对比约 `9.57:1`。
- 保持键盘焦点可见；不要移除 Streamlit 默认 focus ring。
- 尊重 `prefers-reduced-motion`，关闭按钮位移动画。
- 图标与标志均提供替代文本；纯装饰轨道线设置 `pointer-events: none`。

## 8. 检查清单

- [ ] 新页面使用 `--fs-*` 设计令牌，不硬编码新色值。
- [ ] 金色只用于强调，单一视图内主操作不超过 1 个。
- [ ] 卡片原文完整展示，可换行、可复制。
- [ ] 深浅背景使用对应的组合标志。
- [ ] 移动端 Hero 换行后不溢出，页签不横向滚动。
- [ ] 新增交互补全 hover、focus、disabled 状态与 reduced-motion 处理。
