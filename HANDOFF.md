# 译读 · 项目交接文档

> 最后更新：2026-11-06 · 安卓最新版 **1.0.30**（version_code 30）· 新增账号 + 云端同步

## 1. 源码在哪

| 用途 | 路径 |
|---|---|
| **唯一开发目录（桌面版 + 手机版，含完整 .git）** | `D:\EPUBReader` |
| **远程仓库** | https://github.com/zihangchu301-source/Yidu |
| 主仓库原始副本（同样含 .git） | `E:\workbuddyClaw\2026-11-03-18-15-07\Yidu-repo` |
| 桌面版工作副本（2026-11-05 迁移，已过时） | `E:\workbuddyClaw\2026-11-03-18-15-07\Yidu_desktop` |
| 手机版源码快照（无 .git，别改） | `E:\workbuddyClaw\2026-11-03-18-15-07\Yidu_phone` |
| 安卓签名密钥备份（**勿外泄**） | `E:\workbuddyClaw\2026-11-03-18-15-07\signing\` |
| 本次会话工作日志 | `E:\workbuddyClaw\2026-11-05-22-51-55\.workbuddy\memory\` |

**2026-11-06 起，`D:\yidu` 已并入 `D:\EPUBReader` 并删除。** 现在只有一个目录：

```
D:\EPUBReader\
├── EPUBReader.exe        旧版打包产物（无云端同步，可当回退）
├── 启动阅读器.bat         ← 以后双击这个（跑 .venv\Scripts\pythonw.exe source\app.py）
├── config.ini            唯一配置（含 API Key 与 [cloud]）
├── state\                唯一数据目录（reader.db / cloud.json / webview）
├── static\               唯一静态目录（app.js / style.css / books\ 书在这里）
├── source\               唯一源码（桌面版和安卓版共用）
├── .venv\                运行环境（约 200MB，别提交）
├── android\ .github\ docs\ tests\ python_shims\
└── .git\                 完整仓库，git push 即触发 APK 打包
```

关键规则（改代码前必读）：
- `config.py` / `app.py` 的基准目录：**脚本模式的运行目录 = `source\` 的上一级**，和 exe 模式完全一致。
  所以源码跑和 exe 跑用的是**同一份 config.ini / state / static**，不会出现两套书库。
- `create_app()` 的 static 目录由 `cfg.books_dir` 反推（`<运行目录>\static`），
  源码模式也读这里，不再读 `source\static`（那份是历史残留，已废弃）。
- `source\启动阅读器.bat` 保留只为兼容老快捷方式，内容改成转发到上一级启动器。

## 1.5 云端（Supabase）看这两份

| 文档 | 内容 | 能不能上传 |
|---|---|---|
| `docs/后端与云端说明.md` | 云端是什么、数据长什么样、RLS、同步协议、控制台操作、排错、重建步骤 | ✅ 可公开，不含密码 |
| `docs/云端凭据（勿上传）.md` | 项目 ID / 两把 key / 数据库密码 / Dashboard 密码、轮换与恢复 | ❌ 被 `.gitignore` 排除 |

要点（详见上面第一份）：

- 用的是**阿里云 AnalyticDB PostgreSQL 版里的 Supabase 兼容实例**（杭州，1核2G 免费），不是官方 Supabase
- 数据只有一张业务表 `yidu_records`（user_id / kind / key / payload / deleted / updated_at），按 user_id 开了 RLS
- 客户端里那把 **anon key 是公开的**（写死在 `python_shims`，随 APK 发布）；权限边界在 RLS 上，不在 key 上
- **`service_role` key 和数据库密码绝不能进客户端、绝不能进仓库**
- 阿里云的 Studio 界面是坏的（API Keys 页面 404 转圈），取 key / 跑 SQL 要用 curl 打 `api/platform/*` 接口

## 2. 仓库结构

```
D:\EPUBReader/                       # 仓库根 = 桌面版运行目录
├── .github/workflows/build-apk.yml   # CI：推 main 自动打包并发布
├── android/                          # Chaquopy + WebView 壳
│   ├── app/build.gradle              # 版本、签名、资源同步、version.json 生成
│   └── app/src/main/java/.../MainActivity.java
├── source/                           # Python 后端（Flask）
│   ├── server.py / config.py / translator.py / state_manager.py
│   ├── cloud.py                      # 账号 + 云端同步（Supabase）
│   └── templates/index.html
├── static/                           # 前端（桌面和安卓共用，也是书库 books/ 所在）
│   ├── app.js  style.css
│   └── mobile.css  mobile.js         # 仅安卓生效
├── docs/                             # cloud-sync.md（接入步骤）、supabase_schema.sql
├── tests/                            # test_sync_local.py（假 Supabase 跑双设备同步）
├── python_shims/                     # 安卓启动入口 + openai 兼容层
├── config.example.ini                # 配置模板
└── README.md                         # 对外说明（保持简洁）
```

注意：`source/static/` 是桌面版旧副本，**已废弃**（源码模式现在也读根目录 `static/`）。改前端只改根目录 `static/`，一处生效、桌面和安卓都吃到。

关于 `_ensure_static_in_base()`：只在 exe（frozen）模式下运行，作用是拿打包内的 css/js 覆盖 exe 旁的 `static\`。
2026-11-06 起源码模式也直接读 `D:\EPUBReader\static\`，所以**改完样式刷新页面就能看到，不用再同步 `source/static/`**。
如果哪天用新 exe 覆盖了样式、想保住手工改动，把目标文件设只读即可（覆盖会抛 `PermissionError` 被忽略）。

⚠️ **`index.html` 不在上面这条规则里**：exe 模式下 Flask 的模板目录是打包进 exe 的 `_MEIPASS\templates`，
**改 `source/templates/index.html` 不重新打包完全不生效**（`static/` 却是读磁盘的，两者行为不一样）。
2026-12-04 加右侧滚动滑块时踩过：模板里加了 `#scroll-rail`，但 exe 仍在用旧模板 → 元素为 null →
`app.js` 顶层 `scrollRail.addEventListener` 抛错，**整个脚本停止执行**（表现为 `openBook` 报 `Cannot access 'tts' before initialization`）。
处理方式：滑块改由 `app.js` 的 `ensureScrollRail()` 在运行时创建。以后往模板里加新元素，记得同步在 JS 里做"取不到就创建"的兜底，
或者干脆重新打包 exe。

## 3. 架构一句话

- **桌面**：Python Flask + pywebview，书/进度/划线存在电脑本地
- **安卓**：Chaquopy 17.2 把 Python 3.10 运行时和 `source/*.py` 打进 APK，App 启动在手机本地起 Flask，WebView 打开 `127.0.0.1`；数据存在手机私有目录，**与桌面版不互通**
- 两边共用同一套前端，`/?android=1` → 服务端给 `<html class="is-android">` → 加载 `mobile.css` / `mobile.js`

## 4. 构建与发布

推送到 `main` 且改动命中 `android/**` `source/**` `static/**` `python_shims/**` 或 workflow 本身 → GitHub Actions 自动构建（约 1~2 分钟）→ 覆盖 `android-latest` Release。

- 也能手动触发：Actions → Build Android APK → Run workflow
- `versionCode` / `versionName` 取 `GITHUB_RUN_NUMBER`，每次自动递增
- 固定下载地址：`https://github.com/zihangchu301-source/Yidu/releases/download/android-latest/yidu-1.0-debug.apk`
- **每版唯一地址**（应用内更新用）：`.../yidu-1.0.<构建号>.apk`，CI 只保留最近 3 版
- Release 页面（手动下载选这里）：https://github.com/zihangchu301-source/Yidu/releases/tag/android-latest

## 5. 签名与 Secrets

固定签名保证可直接覆盖安装、不丢数据。GitHub 仓库 Secrets：

```
YIDU_KEYSTORE_BASE64 / YIDU_KEYSTORE_PASSWORD / YIDU_KEY_ALIAS / YIDU_KEY_PASSWORD
```

本地备份：`signing/yidu-release.jks` + `signing/keystore.pass`（**不要提交、不要外传**）。
APK 同时开启 v1 + v2 签名，否则部分国产手机报「安装包没有签名文件」。

## 6. 应用内检查更新链路

1. Gradle 配置阶段生成 `assets/version.json`（`built_at` / `version_name` / `version_code` / `apk` 唯一链接）
2. 同一份文件既打进 APK，也由 CI **最后**上传到 Release
3. Java 启动时把 assets 的 version.json 复制到 `filesDir`，**再用 PackageManager 读到的真实 versionCode/versionName 覆盖写入**（1.0.28 起）——这是权威值，避免本地版本变成 0 导致"永远提示有新版本 → 反复下载同一个包 → 安装器说已安装相同版本"
4. Java 启动时复制 assets 失败**不删**旧 version.json（删了就等于本地 0 版）
5. 后端 `GET /api/app/update` 比对版本号；本地版本信息缺失时直接返回 `has_update=false`，不误报
6. 前端弹窗 → `window.YiduNative.downloadUpdate(url, version)` → DownloadManager → 系统安装器
7. 安装器拉起后 60 秒 `DownloadManager.remove(id)` 删安装包，并清理历史遗留的 `yidu-update-*.apk`
8. 防缓存：唯一文件名 + `?v=` 参数 + 本地文件按版本命名

CI 有发布自检（三个 asset 必须齐全）和并发排队，别随意删。

## 7. 安卓适配层（改动前必读）

| 文件 | 作用 |
|---|---|
| `static/mobile.css` | 所有规则以 `html.is-android` 开头，桌面零影响 |
| `static/mobile.js` | 触摸交互、底栏显隐、长按删除、检查更新、主题同步 |
| `app.js` 顶部 `IS_ANDROID` | 关掉桌面鼠标专属逻辑（hover / 拖动 / 顶栏自动收起） |
| `MainActivity.java` | 全屏铺满、状态栏隐藏、文件选择、下载安装、主题底色 |

当前交互约定：

- **书架**：底部 5 个入口常驻；长按书封面 600ms 删除（垃圾桶图标已隐藏）
- **阅读页**：默认只有正文、无任何 UI，点一下正文浮出底部工具栏，再点收起
- 顶部系统状态栏隐藏，页面自己画满整屏；窗口/WebView/网页三层底色跟随深/浅主题
- 安卓不显示书名、左下角浮层返回、TTS 朗读

之前踩过的坑（**别改回去**）：`python.srcDirs` 相对路径按模块目录解析、Chaquopy 任务需显式 `dependsOn`、代码包叫 `app.imy` 不是 `app.zip`、固定链接会被 CDN 缓存成旧包。
**顶部黑条 + 沉浸式（1.0.26 → 1.0.29，别再改回深色主题）**：
- 黑条第一层原因是主题 `Theme.Material.NoActionBar`（深色）—— 隐藏状态栏后那块区域由窗口背景填充，白色页面就露纯黑条。1.0.26 已换成浅色 `AppTheme`。
- **第二层原因（1.0.29 才修掉，决定性）**：没有设 `layoutInDisplayCutoutMode`。有挖孔的屏幕在默认 DEFAULT 模式下，系统把「状态栏 + 挖孔安全区」整条留黑。微信读书只有一个摄像头黑点，就是因为它设了 `SHORT_EDGES`。
- 现在的完整实现见 `MainActivity.hideSystemBars()`：`setDecorFitsSystemWindows(false)` + `WindowInsetsController.hide(statusBars())` + `LAYOUT_IN_DISPLAY_CUTOUT_MODE_SHORT_EDGES`（API 28+）+ legacy 标志 `LAYOUT_FULLSCREEN|FULLSCREEN|IMMERSIVE_STICKY`，并在 `onPageFinished` / 600ms / `onWindowFocusChanged` 里重设。
- WebView 外包一层同色 `FrameLayout`，两者都 `setFitsSystemWindows(false)`，保证任何缝隙只露页面色。
- **不要**把主题改回 `Theme.Material`，也**不要**删掉 cutout 设置 —— 这两个任一缺失，黑条就回来。

## 8. 当前状态与待办

**已完成**：1.0.29 发布（挖孔屏黑带根治：`layoutInDisplayCutoutMode=SHORT_EDGES`；更新流程改为只点一次 + 同版本不再拉起安装器），1.0.28 同色容器/安装包清理/版本号以系统为准，1.0.27 沉浸式，1.0.26 主题换浅色 + 黑条第一层根因。

**2026-12-04 试卷类版面（四六级真题）**：`tools/fix_exam_layout.py` + `static/style.css` 末尾「考试卷版面」一节。

- 问题：市面上的真题 EPUB 整份卷子都是扁平 `<p>`，Part / Section / Directions / 题干 / 选项 / 语篇全长一个样，做精读分不清哪句属于哪道题。
- 做法：只给段落加 `exam-*` class 并把「题干 + B/C/D 选项」包进 `.exam-q` 卡片，**一个字都不改**。
  `data-i` 与 seg 内文字一字不动是硬约束（译文和划线全靠它定位），脚本里有断言式设计，改之前先读文件头注释。
- 用法：`python tools/fix_exam_layout.py --book <hash前缀>`（修已导入的书）/ `--epub X.epub`（修源文件，以后导入也好看）。幂等，重复跑会跳过；改动前自动留 `.bak`。
- 已处理：`2026年06月六级真题第1/2/3套`（前两套已导入并译完，`ch_0.html` 就地改，译文和划线全部保留；三份源 EPUB 也已改好）。
- **选词填空的「空」**：原文里空位只是一个裸数字（`…the proposals 26 caps on…`），脚本把词库前面那串正文标成 `.exam-cloze`；
  前端 `renderSegText` 对 `.exam-cloze` 里的 26–35 两位题号渲染成 `<span class="exam-blank">`（下划线 + 主色），像真卷子。
  **注意**：`renderSegText` 为此改成了「先算装饰区间（划线 / 填空），再统一生成 HTML」的 `buildSegHtml()`。
  改这个函数要保证：① 普通书籍没有 `.exam-cloze` → 空格数与原来完全一致；② `mark.hl` 划线行为不变（已回归测试过）。
- **词库两列 + 译文对齐**：不再用制表符对列（制表位受首列长度影响，永远对不齐）。
  改成渲染时把 `"A) anywhere\tI) exemption"` 切成两格（`splitBankCells()`），
  英文 `.seg.bank-split` 和下面中文 `.seg-zh-bank` 用**同一套** `grid-template-columns: 1fr 1fr`，
  上下两行天然对齐（实测左右边缘误差 0px / 0.27px）。
  只有切开两格的行才加 `.bank-split`；单单词行（`H) entails`）保持普通排版，
  否则 grid 会把行内 `<mark>` 当成第二列，高亮块会被拉成一整条。

**2026-12-04 右侧滚动滑块（快速拖动定位）**：`static/app.js`「右侧滚动滑块」一节 + `static/style.css` 同名小节。

- 需求：正文区为了干净藏掉了原生滚动条，长书里想挪位置只能滚滚轮；用户要一个"平时藏着、鼠标靠近右边缘才出现、能拖着走"的滑块。
- 实现：`#scroll-rail`（13px 命中区，`pointer-events:none` 且 `opacity:0`）+ 内部 `#scroll-thumb`（高度按 `clientHeight/scrollHeight` 算，最短 36px）。
  鼠标进入窗口右侧 `RAIL_EDGE=52`px 才 `.show`；离开 `RAIL_HIDE_DELAY=900ms` 收起；拖滑块按比例改 `readerContent.scrollTop`，点轨道空白处跳到该位置。
- **元素由 JS 创建（`ensureScrollRail()`），不依赖模板** —— 见下面坑 23。
- 安卓不启用（`IS_ANDROID` 直接 return），触摸滚动不受影响。

**待确认**：1.0.29 装好后顶部是否只剩挖孔那一个小黑点（和微信读书一致），并确认「检查更新」显示当前版本 1.0.29。

**待办**：

1. `D:\EPUBReader\config.ini` 里 DeepSeek API Key 明文存储 → 需轮换密钥并改用环境变量/系统凭据
2. ~~手机与电脑数据不互通~~ → **已做**：Supabase 账号 + 云端同步，见第 9 节与 `docs/cloud-sync.md`（等用户建好云端项目后真机验证）
3. 安卓版 TTS 朗读不可用（依赖 Windows .NET 语音）
4. 若 1.0.29 仍有黑带：检查系统「隐藏屏幕刘海/挖孔」是否开启；再不行回退 1.0.26 方案（保留状态栏 + 染色，用户已确认无黑框）
5. 前端还有一批未提交的样式改动已被 1.0.29 打包（划线底色改柔和米黄 `--highlight`、对照译文左侧竖线 `--quote-line`），如需回退单独处理

## 9. 云端账号与同步（2026-11-06 新增）

目标：一个账号，手机和电脑的书库 / 进度 / 笔记 / 查词自动对齐。完整操作步骤见 `docs/cloud-sync.md`，建表 SQL 见 `docs/supabase_schema.sql`。

| 文件 | 作用 |
|---|---|
| `source/cloud.py` | Supabase Auth + Data API 客户端（纯 `urllib`）、会话持久化、`SyncEngine` |
| `source/config.py` | `[cloud]` 段（`supabase_url` / `supabase_anon_key` / `sync_enabled`）；`ensure_cloud_section()` 给老配置自动补段；`save_cloud_settings()` 界面回写 |
| `source/state_manager.py` | 新增 `reading_progress` / `app_kv` / `sync_meta` / `sync_tombstone` 四张表；`annotations.uid`；`sync_source()` / `apply_remote()` / `_upsert()` |
| `source/server.py` | `/api/cloud/{status,config,login,register,logout,sync}`、`/api/books/<h>/progress`、`/api/progress`、`/api/prefs` |
| `static/app.js` | 设置面板「账号与同步」；进度落库（防抖 1.5s）；偏好同步 |
| `tests/test_sync_local.py` | 本地假 Supabase，双设备双向同步回归（`python tests/test_sync_local.py`） |

**几条硬约束，改之前先看**：

- **前端不直连 Supabase**。WebView 的 origin 是 `http://127.0.0.1:<端口>`，端口漂移会让 localStorage 全丢；令牌放后端才与 origin 无关。
- **不引入 `supabase-py`**。它依赖 pydantic v2（Rust 扩展），Chaquopy 打不进 APK。`cloud.py` 只用标准库，`build.gradle` 的 pip 列表不用动。
- **不能用 `ON CONFLICT ... DO UPDATE`**。minSdk 24 = Android 7 = SQLite 3.9（3.24 才有 upsert），一律走 `Store._upsert()`。
- **同步水位只和云端时间比**，本地时间是本机时区的裸字符串，混着比会差 8 小时。
- **`config.ini` 的 `[cloud]` 只能用 anon key**，`service_role` 绝不能进客户端。
- 主题**故意不同步**（存 config.ini，设备各管各的）；翻译缓存与阅读时长也不同步，原因写在 `docs/cloud-sync.md`。

## 10. 常用命令

```bash
cd /d/EPUBReader
git status && git log --oneline -3
git add -A && git commit -m "..." && git push origin main   # 自动触发打包

# 查最新版本
curl -sL https://github.com/zihangchu301-source/Yidu/releases/download/android-latest/version.json

# 看构建结果
# https://github.com/zihangchu301-source/Yidu/actions

# 验 APK 内容
unzip -l yidu.apk | grep -E "META-INF/CERT|assets/version.json|mobile.css|mobile.js"
unzip -p yidu.apk assets/version.json
```

本机代理不稳定，`git push` 报 `CONNECT tunnel failed 502` 时切换代理节点重试即可。

## 11. 给接力的 AI

- 先读 `.workbuddy/memory/` 里最近的日志，再动手
- `.workbuddy/` 是项目数据，**不要删**
- **源码统一在 `D:\EPUBReader`**（完整 git 仓库），桌面版和手机版是同一套代码，改完 `git push` 即自动发布；E 盘 `Yidu-repo` 是原位置备份，别两边同时改
- 改完跑一下 `启动阅读器.bat` 自测，再 `git push`
- 工作区另有 `Yidu_desktop`（桌面版副本）、`Yidu_phone`（无 .git 的源码快照）、`signing`（密钥），都不要在里面改手机版代码
- 改安卓前端只动 `static/` 下文件和 `app.js` 的 `IS_ANDROID` 分支；桌面行为不能回归
- 改完推 `main`，等 Actions 成功，把**带版本号的唯一链接**给用户；不要给会被缓存的固定链接
- 用户偏好：直接给方案、先说风险与改动范围、文档简洁、参考图只作参考不照搬、不臆测系统原因
- 产出文件不要放 C 盘（用户明确要求 D/E 盘）

## 12. 图片双语翻译（2026-12-21 新增）

- 需求：图表里的英文保持原样，每行英文正下方叠一行加粗中文小字；不设专门按钮，
  点「对照」或「中文」时本章图片自动一起翻译，切回「原文」隐藏中文小字层。
- 模型分工：正文继续本地 Hy-MT2；图片走云端视觉模型，凭据复用 [lookup] 查词配置，
  只把模型名切到 `[vision] model`（默认 `deepseek-v4-flash-vision-exp`，
  config.py 的 `ensure_vision_section()` 会给老 config.ini 自动补 [vision] 段）。
- 后端：`POST /api/translate-image`（server.py，只接受
  `/static/books/<hash>/assets/<文件>`，防目录穿越）→
  `Translator.translate_image()` 发 base64 图片、要求模型返回
  `{items:[{en,zh,x,y,w,h}]}`（坐标为图片宽高百分比）→
  结果按图片内容 sha256 存 `image_translations` 表（空结果也缓存，只存本机不同步）。
- 前端：`static/app.js` 的 `processChapterImages()` / `renderImageZh()`，
  模式切换与章节加载（append/prepend/reset）时触发；并发上限 2、跳过自然宽 <200px 的图、
  失败静默跳过只打 console；小字底色用 canvas 采样图片背景色，复杂背景用半透明底。
  样式在 `static/style.css` 末尾「图片双语翻译」一节。未改模板、未碰 span.seg/data-i 锚点。
- 生效方式：源码启动（启动阅读器.bat）重启即生效；旧 exe 里是打包时的旧后端，
  前端虽读磁盘 static，但 exe 没有新接口，图片翻译不会工作，需重新打包 exe；
  安卓需 push 后等 CI 出新 APK（本次未 commit、未 push）。
- 回退：本次改动未做 git commit（工作区原有未提交改动且无法干净分离），
  完整 diff 在 `D:\EPUBReader-图片翻译.patch`，在项目根目录执行
  `git apply -R D:\EPUBReader-图片翻译.patch` 即可回退本次改动。

## 13. 2026-12-21 晚：图片双语重排 + 多实例后端修复

**A. 截图「加载失败: Failed to fetch」的根因（app.py）**
- 旧逻辑：新开的 exe 只要探测到 `127.0.0.1:5000` 有服务在应答，就**复用**它，自己不起后端。
- 实测：先开实例 A → 再开实例 B（复用 A 的 5000）→ 关掉 A 的窗口 → A 的 Flask 跟着退出，
  B 窗口还在但 5000 已无人监听，点什么都是 `Failed to fetch`（已用两个实例 100% 复现）。
- 修复：**每个窗口自己起一个 Flask**；`cfg.port` 被占用就顺延到下一个空端口（`5000→5001…`，最多试 19 个）。
  改的是 `source/app.py` 的启动段（不再有 `already_running` 复用分支）。打开多个窗口互不影响，
  关掉哪个都不会让另一个变空壳。实测两实例分别监听 5000/5001，关 A 后 B 仍正常。

**B. 图片双语排版重做（用户样图：英文大字不动 + 正下方小小的加粗中文，不要贴纸感）**
- 旧版问题：① 提示词要求「逐行返回」，两行折行的词组被拆成「包括实物」+「社会转移」，
  拼不成一句；② 视觉模型 y/h 偶尔偏 20~30px；③ 中文按英文框高 65% 放大 + `line-height:1.3`，
  一行中文 18px 高而英文行间隙只有 10~20px，直接盖住下一行或原文。
- 提示词改「按文字块，不按行」（`translator.translate_image`）：折成两行的词组合成一条、整块翻译，
  `y+h` 是整块最后一行的底边；`h` 给整块高。缓存键改为 `v2:<sha256>`（旧行级缓存不再用；
  `items=[]` 的空结果沿用旧键以免重新调用）。
- 前端 `renderImageZh` 完全重写：canvas 读原图像素 → 低饱和深色像素的「真实文字行」检测，
  把模型给的框吸附到实测行（标题/脚注/两行块的底边都按字形实测）→ 字号 = 实测行高×0.55，
  并受「到下一行英文还剩多少空」限制（放不下自动缩）→ 中文无衬线 **font-weight:800**、
  `line-height:1.12`、`white-space:nowrap`（`style.css` 的 `.img-zh-label`）。
  底色取标签覆盖区域里**出现最多的颜色**（原图纸面底色，平涂处看不出底框），花背景才退回半透明底。
- 不再出现「中文压住 Retail sales / China, % change / 下一行脚注」；长词组在整块第二行之下
  用一条完整中文（`包括实物社会转移†`）。已用 Playwright 在真实页面对比两张问题图（608×627）验证，
  并测了 480px 窄屏（字号随显示宽度等比缩小）与 原文↔对照 切换（图层 display 正确）。
- 另改：`server.py`（v2 缓存键+空结果沿用）、`static/style.css`；没有动 `span.seg`/`data-i`/模板。

**C. 备份 / 回退**
- 改动前备份：`D:\EPUBReader\backup\before-bilingual-fix-20261221-2310\`
  （含旧 exe、旧 app.py/translator.py/server.py/app.js/style.css/HANDOFF.md）。
- 重新打包：在 `source` 下 `pyinstaller --noconfirm --clean EPUBReader.spec`，再把
  `source\dist\EPUBReader.exe` 复制覆盖根目录 `EPUBReader.exe`。改完必须重启 exe（静态资源可热读，
  Python 代码不会）。未 commit、未 push。
- 图片翻译缓存：旧 v1 行保留不动；新版用 `v2:<sha256>` 键重新请求并落库（本机已生成 3 条 v2 正常结果）。
  旧行不参与新版排版，留着不影响功能；以后想彻底清可 `DELETE FROM image_translations WHERE image_key NOT LIKE 'v2:%'`。
