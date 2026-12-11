# 客户版地图找房工具（client_map_finder）第二期工程规格书

> 适用范围：第二期（基于 Leaflet + BD-09 的租售一体双端响应式地图找房前端 + 少量向后兼容的后端筛选增强 + Playwright 双端全交互验收）。
> 业务覆盖：租房（普租 + 省心租）+ 二手房一键切换，保持当前地图视野不丢。
> 严禁事项：
> 1. 绝不使用任何个人百度/高德地图 Key；沿用第一期已实测验证的开源 Leaflet + 自定义 BD-09 `L.CRS` 免 Key 瓦片直连方案（见 `services/client_map_finder/scripts/verify_bd09_tiles.py`），瓦片与房源图片均 `referrerpolicy="no-referrer"` 且 **0 落盘缓存**。
> 2. 绝不修改 `services/crm_connector`、`services/store_media` 或工作区其他无关未提交文件；改动严格收敛在 `services/client_map_finder/` 及 `docs/client-map-phase2-*`。
> 3. 界面严禁出现任何经纪人内部噪音词汇（如 A/B/C 房屋等级、外网呈现、点点通、聚焦盘、HQI、跟进、原始贝壳房源号、手机号、UCID）。

---

## 一、轻量后端增量增强（仅限 `services/client_map_finder`，100% 向后兼容）

1. **静态前端挂载（`app/main.py`）**：
   - 新增静态资源目录 `services/client_map_finder/app/static/`（含 `map.html`、`css/map.css`、`js/` 模块化脚本，以及本地化静态库 `vendor/leaflet/` 防止微信 WebView 外部 CDN 波动；注意：仅 vendor 开源 Leaflet JS/CSS，绝不落盘任何地图瓦片或房源图片）。
   - 路由挂载：
     - `GET /map` 与 `GET /`：返回 `map.html`（`Cache-Control: no-cache`）。
     - `GET /s/{short_id}`：返回 `map.html`（前端自动解析路径或 `?collection=` 参数加载分享/定制视图）。
     - `/static/*`：托管静态 CSS/JS/Vendor 文件（`Cache-Control: no-cache`）。
2. **筛选器微调增强（`schemas.py` / `public_index_store.py` / `map_service.py`）**：
   - `ListingFiltersSchema` 与 `_build_where` 新增 2 个实用字段：
     - `toilet_type: Literal["sitting", "squat"] | None = None`（支持客户端一键筛选「坐便器」）。
     - `exclude_floor_bands: list[str] | None = None`（支持实用负向楼层排除：「不看一层」「不看顶层」「不看地下室」，精准过滤 `floor_band`）。
   - `_client_filter_dictionaries()` 补充 `exclude_floor_bands` 选项与租房 `toilet_type`（「坐便器」）选项，方便前端直接驱动渲染。
   - `POST /api/map/listings` 当请求携带 `community_key` 时，响应 `data` 额外附带 `community_profile`（含建成年份、建筑类型、物业费、梯户比、绿化率、车位比、电梯、学区、小区在架统计），使左侧/底部列表头部零额外请求直接渲染**小区档案卡**。
   - 放行 `/map`、`/s/*`、`/static/*` 不受 API 滑动窗口限流影响。

---

## 二、前端架构与视觉设计规范

### 1. 文件结构（零构建依赖、清晰模块化 ES Modules）
```text
services/client_map_finder/app/static/
├── map.html                 # 主入口（viewport-fit=cover，no-referrer meta）
├── vendor/leaflet/          # 本地托管开源 Leaflet 1.9.4 JS + CSS（免外部 CDN 依赖）
├── css/map.css              # 现代清爽房产地图视觉体系（浅色通透底、高对比主题蓝 #2563EB / 翡翠绿性价比标、响应式双态布局）
└── js/
    ├── api.js               # 全部 7 个后端接口封装 + 请求取消（AbortController）+ 300ms 防抖
    ├── bd09.js              # 复用第一期已实测零偏移的 BD-09 投影与无 Key 瓦片图层（referrerpolicy=no-referrer）
    ├── state.js             # 统一前端状态机（biz_type、zoom、bounds、lockedViewport、activeFilters、subway、circle、polygon、selectedCommunity、visitedCommunities、wishlist、compareList）+ localStorage 持久化
    ├── map_engine.js        # Leaflet 地图实例、Z11-13区/Z14-15商圈/Z16+小区三层气泡、hover 边界轮廓 border 绘制、已看置灰态、17 线地铁白幕蒙层与站点气泡、地标半径圈、PC鼠标+手机触摸自由画圈
    ├── filters_ui.js        # 顶栏「租房|二手」胶囊、搜索框+联想+历史记录、即点即生效一级筛选 + AI 视觉精筛胶囊 + 更多面板
    ├── list_drawer.js       # PC 左侧 420px 列表栏 + 手机端三段式可拖拽手势抽屉（collapsed / half / full）、小区档案卡、排序条、房源卡片、骨架屏与无限加载/分页
    ├── detail_drawer.js     # 不跳页房源详情侧拉/底部抽屉（分组图集轮播、真实户型图、AI 客观亮点与提醒清单、同小区 P25/P50/P75 性价比水位条、小区档案、最近地铁、同小区可比房）
    └── app.js               # 总控初始化（加载 /api/map/init、解析 /s/{short_id} 或 ?collection=、绑定模块联动）
```

### 2. 双端自适应布局（PC 分栏 + 手机微信 H5 三段式抽屉）
- **PC / 平板端（`>= 900px`，如 `1440×900`）**：
  - 顶部精简一体化控制条（高 `60px`，干净无冗余后台壳层）：
    - 左：**「租房 | 二手」** 一键切换胶囊（切换时保持当前地图中心、缩放与区域范围不跳回默认）；
    - 中左：搜索框（`搜小区、商圈、地铁站或地标...`，支持本地搜索历史 + 实时联想下拉，选中地标/地铁站后地图飞跃并在工具条弹出 **500m / 1km / 2km / 3km** 半径圈切换）；
    - 中右：高频一级筛选下拉（**价格 / 房型 / 面积 / AI 特色精筛 / 更多**），全部**即点即生效**（勾选标签瞬间刷新地图与列表，仅自定义区间保留「应用」按钮）+ 醒目「重置」与已选条件计数徽章；
    - 右：**「地铁找房」** + **「画圈找房」** 两大快捷工具按钮 + 心愿单计数角标（基础收藏入口，第三期深化对比/定制）。
  - 主区左右分栏（`height: calc(100vh - 60px)`）：
    - **左侧 420px 房源列表栏**（支持一键折叠/展开为左侧浮标，给地图留出 100% 视野）：顶部统计条（如「当前范围找到 1,941 套房」+ 排序下拉「性价比优先 / 价格低→高 / 价格高→低 / 面积大→小 / 最新上架」+ 「锁定当前区域」开关）；选中单小区时顶部展示**小区档案卡**（小区名、均价/中位价、建成年份、建筑类型、物业费、梯户比、绿化率、返回区域列表按钮）；下方卡片流支持悬停卡片高亮地图对应小区气泡。
    - **右侧全屏交互地图**：右下角自带简洁缩放 `+/-`、回到成都中心、比例尺；左下角无冗余版权遮挡。
- **手机微信 H5 端（`< 900px`，如 `390×844`）**：
  - 全屏交互地图铺底（`100dvh`，兼容微信底部安全区 `env(safe-area-inset-bottom)`）；
  - 顶部悬浮紧凑两行浮层：
    - 第一行：租/买切换胶囊 + 搜索框；
    - 第二行：横向可滑动筛选胶囊条（价格、房型、**AI 视觉亮点快捷胶囊**、更多筛选、地铁、画圈）；
  - 底部 **三段式可拖拽抽屉**（`data-snap="collapsed" | "half" | "full"`）：
    - `collapsed`（约 `112px`）：露出手柄 + 统计文案（如「找到 304 套好房 · 上滑查看」）+ 快捷排序，留出 80%+ 地图视野点气泡；
    - `half`（约 `46vh`）：上半屏地图、下半屏流畅滑动房源卡片，点地图小区气泡自动弹至半屏展示该小区档案与房源；
    - `full`（约 `88vh`）：沉浸式浏览全部房源列表，向下拉手柄顺滑回落半屏或收起；
    - 同时支持 **触摸手势拖拽（`pointerdown/move/up` / `touchstart/move/end`）** 与 **点击手柄/标题栏循环切换**，确保桌面模拟和真机微信里都丝滑顺手。

### 3. 核心交互功能清单（逐项对标 CRM 并全面超越）
1. **三层丝滑聚合与边界轮廓**：
   - Z11–13 行政区气泡（圆形，展示区名 + 真实在架套数 + 均价，hover 绘制 `border_text` 多边形蓝色半透明边界，点击缩放至 Z14）；
   - Z14–15 商圈气泡（圆形，展示商圈名 + 套数 + 均价，hover 绘制商圈轮廓，点击缩放至 Z16）；
   - Z16–19 小区胶囊气泡（展示 `小区名 · X套 · 均价`，点击高亮选中并联动左侧/底部列表；**已点看的小区记录进 `visitedCommunities` 自动切换浅灰已看态**，防止几十个气泡重复误点）。
   - 拖拽/缩放地图 300ms 防抖自动刷新；开启 **「锁定当前区域」** 后缩放看道路不冲掉当前列表。
2. **17 线地铁白幕找房（同时赋能租房与二手房）**：
   - 点击「地铁找房」展开成都全部 **17 条地铁线**（含 1 号线双分支及 13/19/27/30 号线）；
   - 选中线路后：
     - 地图上叠加柔和白色半透明蒙层（复刻并优化 CRM `showWhiteOverlay` 体验），清晰突出该线路连线与沿线所有站点胶囊气泡；
     - 顶部/浮层展示步行距离切换（**500m / 1km / 1.5km**）与「退出地铁找房」按钮；
     - 点击任意地铁站气泡，地图聚焦该站并画出步行半径虚线圆，左侧/底部列表实时筛出该站周边房源，卡片醒目标注「距 X 号线 XX 站约 XXXm」。
3. **PC 鼠标 + 手机触控自由画圈找房**：
   - 点击「画圈找房」进入绘制态，顶部浮出清晰提示条（`按住拖动画出想找的区域` + `重画` + `退出画圈`）；
   - 支持 PC 鼠标拖拽与手机单指触摸（绘制期间自动临时禁用地图拖拽 `map.dragging.disable()`，松手自动闭合多边形并恢复地图缩放）；
   - 多边形抽稀（RDP/步长采样至 ≤ 80 个顶点防请求超长）后调用 `POST /api/map/bubbles` 和 `POST /api/map/listings`，圈中心浮显 `圈内 X 个小区 · Y 套房`，并允许叠加任意筛选条件不丢圈。
4. **独家 AI 视觉精筛（CRM 地图没有的护城河）**：
   - 租房快捷视觉胶囊：**坐便器**、**明卫**、干湿分离、**带阳台**、落地窗、带洗衣机、带冰箱、**过滤假户型图**（默认开启提示）；
   - 二手房快捷视觉胶囊：**带花园**、**带露台**、独立书房、衣帽间、开放式厨房、复式、明卫、**过滤假户型图**；
   - 全部与普通条件（价格/面积/室数/整租合租/省心租/朝向/装修/电梯/不看一层/不看顶层）自由组合，即点即生效。
5. **不跳页「零幻觉」房源详情抽屉**：
   - 点击任意卡片，从右侧（PC 宽 `480px`）或底部（手机全屏滑入）平滑展开详情抽屉，**不刷新页面、不丢地图视角**；
   - 顶部**智能分组图集轮播**（封面 / 真实户型图 / 实勘分组图，全部 `referrerpolicy="no-referrer"` + 懒加载 + 优雅缺图占位；若 `floor_plan_url` 为空绝不伪造展示）；
   - 核心参数卡片（价格、单价、户型、面积、朝向、粗楼层/总层数、装修、对外短码 `CD-R-XXXX` + 一键复制短码）；
   - **AI 实勘客观清单**：绿色胶囊展示 `vision.highlights`（已核实亮点），中性灰胶囊展示 `vision.notices`（客观提醒）；
   - **同小区同户型性价比水位条**：可视化横向刻度条展示 `P25 — P50 — P75` 区间与当前房源位置锚点，直观标出「低于小区中位价 X%」或「处于小区中位水平」；
   - **小区档案 + 最近地铁** + **同小区可比房（Top 4，点击直接切换详情）**；
   - 底部操作栏：免登录收藏心愿单（写入 `localStorage`）+ 一键生成分享短链（调用 `POST /api/map/collections` 复制链接）。

---

## 三、测试与双端 Playwright 验收门禁

1. **后端新增测试**：补充测试 `toilet_type`、`exclude_floor_bands`、`/api/map/listings` 携带 `community_key` 返回 `community_profile`、`/map` 与 `/s/{short_id}` 页面返回 200，保证 `pytest` 全绿无回归。
2. **Playwright 双端真机级自动化验收（`services/client_map_finder/scripts/verify_phase2_ui.py`）**：
   - 拉起真实 `client_map_finder` 本地服务（使用第一期已构建好的 `services/client_map_finder/run/geo_master.sqlite3` 与 `public_map_index.sqlite3`，全程 0 CRM 请求）；
   - **PC 端验收（`1440×900`）**：
     1. 首次加载 `/map`：24 行政区气泡渲染、无 AK、BD-09 瓦片 HTTP 200、0 控制台错误、0 页面 JS 报错、无横向溢出；
     2. 悬停/点击区气泡、缩放至 Z14 商圈与 Z16 小区气泡、点击小区气泡展示小区档案卡并校验已看置灰态；
     3. 顶部切换「租房 ↔ 二手」保持地图中心与 zoom 不变；
     4. 搜索框输入「牛市口」/「翡翠」验证联想下拉与选中飞跃 + 半径圈切换（1km）；
     5. 点选 AI 视觉筛选胶囊（「带阳台」/「不看顶层」等）验证即点即刷新、计数变化；
     6. 点开「地铁找房」→ 选择「2号线」→ 验证白幕蒙层与站点气泡 → 点击站点筛选周边房源 → 退出地铁；
     7. 点开「画圈找房」→ 模拟鼠标拖拽画闭合多边形 → 验证圈内汇总与「重画 / 退出」；
     8. 点击房源卡片 → 验证不跳页详情抽屉、图集 `no-referrer`、AI 亮点清单、性价比水位条、可比房切换、收藏与生成分享短链；
     9. 界面文案红线扫雷（整页 `innerText` 与 DOM 中 0 出现 `外网呈现`、`点点通`、`HQI`、`房屋等级`、真实手机号、原始 12 位贝壳编号）。
   - **移动端微信 H5 验收（`390×844`，`has_touch=True`）**：
     1. 零横向溢出（`scrollWidth <= clientWidth`）、0 控制台与 JS 错误；
     2. 底部三段式抽屉 `collapsed ↔ half ↔ full` 切换流畅正常；
     3. 租/买切换、AI 视觉胶囊点选、详情抽屉全屏展开与关闭、触摸画圈正常。
   - 产出脱敏验收报告 `docs/client-map-phase2-ui-acceptance.json` 与 PC/移动端关键状态截图（保存至 `C:\Users\shipi\AI-work\crm-map-research-20261205\phase2_screenshots\`）。
