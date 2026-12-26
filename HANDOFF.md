# Yidu 维护交接

本文是唯一的项目交接入口。安装与截图见 [README](README.md)，同步协议和建表文件见 [同步说明](docs/cloud-sync.md)、[SQL](docs/supabase_schema.sql)。

## 安装

- Windows 解压 ZIP 到可写目录，打开 EPUBReader.exe。升级前退出程序，替换 EXE 和包内三个静态文件，保留配置、state、static/books 和 local-llm。
- Android 7 及以上 ARM 设备下载带版本号的 APK。已安装的用户也可在应用内检查更新。请保留原应用和数据。
- 导入 EPUB 即可阅读。新译文需在设置中选择服务。配置外部翻译、查词或图像服务会将相应文字或图片发给所选服务。可选同步说明见 [云端配置](docs/cloud-sync.md)。
- Windows 本地翻译需另行获取许可允许使用的 GGUF 模型和适配 NVIDIA 的 llama.cpp Windows x64 CUDA 12.4 运行包及配套 DLL。运行库解压到应用旁的 local-llm/llama，权重放入 local-llm/models，在翻译设置中选本地模型并重启。

## 本次更新

- Windows 1.3.1 和 Android 1.0.45 共用 Yidu 显示名与米白色日出书页图标。保留 EPUBReader.exe、Android 包名 com.zihang.yidu、原签名及原有数据目录。下载记录识别兼容旧中文名称。
- Android 书架由页面根元素滚动。旧样式在 body 同时设置横向裁切和禁止滚动传递，导致这个等高容器吞掉上下滑动。保持 body 默认溢出行为，仅在 html 设置横向裁切和边界策略。正文和目录保留独立滚动。
- 复现时 390 × 844 的书架有 2,375 px 高，旧版滑动后 scrollY 仍为 0。相同手势修复后移动 339 px，反向滑动回到 0。另测 360 × 640 和 812 × 375。长按封面时仅在触发确认框后取消本次松手的合成点击。已测长按取消、末行可见、打开最后一本书和返回后继续滑动。自动化没有覆盖真实设备厂商的所有 WebView。
- 在安装了 Chrome、Playwright 和项目 Python 依赖的环境执行 `python tests/scroll_android.py`。也可以追加 APK 路径直接测试包内模板、脚本与样式。发布工作流会在上传前运行这项检查。
- 维护图标时编辑 `tools/yidu.svg`，保留背景与前景分组。生成器只在开发时需要 Node.js 和 resvg。安卓 7 使用五档位图，8 以上使用自适应图层，13 以上增加主题单色层。改图标后一起更新 EXE、根目录图标、网页资源和 APK。

```powershell
$renderer = Join-Path $env:TEMP 'yidu-icon-renderer'
npm install --prefix $renderer --no-save @resvg/resvg-js@2.6.2
$env:NODE_PATH = Join-Path $renderer 'node_modules'
node tools/make_icon.cjs
```

## 当前发布与核验

[Windows 1.3.1](https://github.com/zihangchu301-source/Yidu/releases/tag/windows-v1.3.1) 和 [Android 1.0.45](https://github.com/zihangchu301-source/Yidu/releases/download/android-latest/yidu-1.0.45.apk) 均已回下载。见 [构建记录](https://github.com/zihangchu301-source/Yidu/actions/runs/51978587087)。1.0.44 修复了书架上下滑动，1.0.45 另修复长按松手误触。

已验证 Windows 首次启动及十档图标，安卓 v1/v2 签名、前版证书、版本、页面和 Python 资源。安装包内的书架在三个触屏视口各完成两组双向滑动，长按取消通过。仍需真机检查更新和厂商 WebView。

| 文件 | SHA-256 |
|---|---|
| Yidu-Windows.zip | b2bc29d9e45925ddd53f07f3fcce21ab00425765361afb7dd0e97c1aa64d7b81 |
| EPUBReader.exe | 377beb18ef9d43959593ec7ebc51e668c839ab054e01064c4d96fa85c242f1a6 |
| yidu-1.0.45.apk | bd484dd519e0e184552b5d8163bfb3e3a64c32d4ae6fe7d4eacc4b469b18048d |

## 上一版发布与核验

- [桌面包](https://github.com/zihangchu301-source/Yidu/releases/tag/windows-v1.3.0) 来自 `39ae2b3`。[Android 1.0.43](https://github.com/zihangchu301-source/Yidu/releases/download/android-latest/yidu-1.0.43.apk) 来自 `d4cf2ba`，后者只更新校验与发布流程。[构建记录](https://github.com/zihangchu301-source/Yidu/actions/runs/51975471684)。
- 已回下载验证 Windows 首次运行和静态资源。安卓包通过 v1、v2 签名及前版证书比对，已核对版本元数据、两种 ARM 架构、Python 模块和页面资源。没有安卓真机安装结果。
- 先前一次构建停在旧版签名校验，未更新手机端版本清单。minSdk 24 下默认校验未覆盖 JAR 签名，现在保留默认验证，额外用 `apksigner verify --min-sdk-version 23` 检查 v1 和 v2，应用最低系统版本仍为 24。
- 公开下载包的 SHA-256 如下。后续重新构建时应更新版本和摘要。

| 文件 | SHA-256 |
|---|---|
| Yidu-Windows.zip | `4de39f0536c46a3e0edb46bb408ac19adcc079f1a48eacb55e61c54726e747ad` |
| ZIP 内 EPUBReader.exe | `33c790d716bd13ea6b0693b9bd322035d329046d5164b52c1495be781dbffd21` |
| yidu-1.0.43.apk | `31015ebd5ac2830e80d26a106919ce7d270394312f52507b583d07de8f687427` |

## 先保护阅读数据

仓库根也是桌面应用的运行目录。改动前检查 `git status -sb`，先提交当前源码快照。涉及迁移时退出应用，单独备份下表中的本地文件。Git 无法恢复被忽略的数据。勿把真实配置、服务密钥、签名文件、书籍和模型提交到公开仓库。

| 路径 | 内容及约束 |
|---|---|
| `config.ini` | 本机 API、翻译、查词、图片服务及界面选项。桌面首次启动只在文件不存在时从内置模板创建。应用内保存采用临时文件和替换写入。 |
| `state/reader.db`、`state/webview/`、`state/cloud.json` | 书目、分段译文、笔记、阅读位置、偏好和登录状态。数据库和书籍目录成对保留，备份时包含 SQLite 辅助文件。 |
| `static/books/<hash>/` | 章节、标题、封面和图片。升级仅替换指定静态资源，切勿清空整个 static。 |
| `local-llm/` | 本机单引擎、权重和服务日志。发布包不分发这些文件。 |
| Android 应用私有目录 | 桌面与手机各有独立存储，跨设备记录依靠可选同步。云端书目没有本地文件时，需补导原书。 |

## 本次改了什么

1. 桌面服务直接绑定可用端口，减少探测竞争，模型并行预热。用户可以先看书架、原文和已缓存译文。未完成预热时首个真实请求仍需等待。
2. 拆出轻量章节读取，延迟加载解析、翻译、语音等模块。书架减少重复查询和并发封面请求，阅读页控制加载范围。SQLite 批量写入出错回滚，处理重复翻译、取消、章节和全书任务衔接。
3. 修复缺章补导、删除后的进度与时长、缓存命中后的词典历史、图片配置更新、错误输入和不完整 EPUB。保留图片对照、离线缓存、同步、试卷版式和桌面朗读。
4. 书架标题、统计和首列共用边界。恢复系统字体栈，浅深主题各有雾蓝、石墨、杏仁、藤紫、浅玫。字号预览和设置保留用户偏好。
5. 本机采用单份 CUDA 运行时。双引擎选择器已移除，旧 `local_backend` 字段不再用于选路径。系统设置里仍能选择本地模型或云端 API。新增可选空闲释放显存，默认常驻。
6. Android 把资源解包和 Python 初始化移到串行后台线程。Activity 重建复用已绑定服务，移除端口轮询，销毁时清理文件选择回调和 WebView。原生窗口跟随主题及配色，隐藏桌面托管模型控件。保留原包名、签名、更新通道和 ARM 双架构。
7. 合并旧项目说明和过时的本地模型笔记。旧的配置切换脚本会覆盖整个配置，现通过应用设置修改。保留测试、`tools/fix_exam_layout.py`、独立推理服务和旧快捷方式兼容入口。

## 桌面性能复核

同一台电脑、同一份 CUDA b13368 和 GGUF、同一套 48 本合成书库，使用 Python 源码和隐藏 WebView2 启动。新旧各预热一次，再交替各测三次，表中为中位数。此表不含单文件 EXE 自解压和手机启动时间。

| 项目 | 重构前 | 发布版 | 变化 |
|---|---:|---:|---:|
| 启动至书架出现 48 本书 | 7.139 s | 1.658 s | −76.8% |
| 启动至首句翻译完成 | 7.607 s | 3.850 s | −49.4% |
| 从书架出现至首译完成 | 0.486 s | 2.192 s | +350.6% |
| 含模型的进程树私有内存 | 5,341.9 MiB | 5,238.0 MiB | −1.9% |

并行加载使书架更早可用。刚看到书架就翻译时仍要等模型就绪。单项提速不能代表整机提速，进程内存和显卡显存是两个不同指标。

## 改哪里

| 需求 | 首先检查 |
|---|---|
| 桌面启动、WebView2、窗口色、退出 | `source/app.py`。保持文本可选和持久化目录。打包资源在 `_MEIPASS`，可写数据在 EXE 旁。 |
| 导入和阅读 | `source/epub_processor.py` 解析，`source/chapters.py` 读章节，`source/server.py` 组织接口。分段索引关联译文、划线和定位，迁移时不要重排已有段号。 |
| 存储和同步 | `source/state_manager.py` 管理 SQLite，`source/cloud.py` 处理同步。保留删除标记，先跑双设备模拟测试。云端权限配置见 [后端说明](docs/后端与云端说明.md)。 |
| 翻译、查词、图片、语音 | `source/translator.py`、`source/local_llm.py`、`source/config.py`、`source/tts_engine.py`。Hy‑MT 使用专用提示。查词可单独配置，图片默认继承查词凭据并需要视觉模型，图片路径限制在书内。 |
| 页面和主题 | `source/templates/index.html`、根目录 `static/app.js` 和 `static/style.css`。模板和 Python 改动必须重打 EXE。EXE 只补缺少的静态文件，已有文件需随 ZIP 更新。 |
| Android | `android/app/src/main/java/com/zihang/yidu/MainActivity.java`、`python_shims/yidu_android.py`、`python_shims/openai/`、`static/mobile.*`。`/?android=1` 启用触屏适配，保留沉浸式窗口和底栏。Gradle 生成目录不能作为源码修改。 |

## 引擎选择与复测

这里的 CUDA 和 Vulkan 是同一套 llama.cpp 的不同计算后端。当前实际使用 Hy‑MT3‑7B‑IQ2 GGUF。早期文档中的 Hy‑MT2 和 Ollama 不代表本次安装。仅保留一个 `local-llm/llama/llama-server.exe` 及其 DLL。安装方式见本文开头，对应 [上游稳定发布](https://github.com/ggml-org/llama.cpp/releases/tag/v1.2.0) 和 [b13368](https://github.com/ggml-org/llama.cpp/releases/tag/b13368)。

同一 RTX 4050 Laptop 6 GB、相同权重和提示、温度 0、种子 42，每种配置 3 次独立启动，预热后 4 条串行和 4 条并发。下表是同批次中位数，显存取整卡使用量相对启动前的差值。桌面后台负载会影响结果。

| b13368 | 单条 | 四条并发总时长 | 显存增量 |
|---|---:|---:|---:|
| Vulkan | 590 ms | 1,190 ms | 3,734 MiB |
| CUDA 12.4 | 516.5 ms | 828 ms | 4,383 MiB |

CUDA 并发耗时缩短 30.4%，多占约 649 MiB，适合这台 NVIDIA 电脑。Vulkan 支持更多显卡，显存紧张时值得复测。另一次不同时段的 Vulkan 复测明显变慢，不能把单批数字当作所有状态下的保证。没有对其他平台做同机排名。

- 桌面托管服务默认绑定 `127.0.0.1:8080`，配置用 `http://127.0.0.1:8080/v1` 和不带扩展名的模型文件名。程序只负责自行启动的进程。独立启动脚本用于外部调用，退出阅读器或修改休眠选项不会接管它。
- `[api] idle_minutes` 允许 0、1、5、15、30，默认 0。非零转换成 `--sleep-idle-seconds`。保存后完整退出再启动。状态通过 `/props` 读取，首个新翻译请求自动唤醒。保留模型、8192 上下文、Q8 KV 和提示设置。显存收益发生在空闲时。
- 本机构建 EXE 一次端到端验证中，整卡读数从 5,587 MiB 降至 63 秒后的 1,305 MiB，查询状态后 1,286 MiB。唤醒至首条译文 2.552 秒。另用 GitHub 下载的 EXE 重复测试，整卡从 5,577 MiB 降到 1,282 MiB，唤醒首译 2.496 秒。三次独立 CUDA 休眠测试在固定种子、温度 0 下各有 8/8 条译文与基准一致。固定输入只能验证样本，不能保证任意文本逐字相同。
- 排错先看 `local-llm/server.log`、端口占用、模型别名、DLL 和驱动。换版本前备份目录，完整替换一套兼容文件，避免混用不同版本的 DLL。不要把服务暴露到外网。

## 验证、打包与回退

根目录使用 Windows PowerShell，先执行 python -m venv .venv 并在该环境安装 source/requirements.txt 中的依赖。测试使用临时目录。`YIDU_HOME` 要在导入配置模块之前设置，桌面 EXE 隔离测试还需复制到单独的可写目录。

```powershell
.\.venv\Scripts\python -X utf8 -m unittest discover -s tests -v
node --check static/app.js
node --check static/mobile.js
.\.venv\Scripts\python -m pip install pyinstaller
Push-Location source
..\.venv\Scripts\python -m PyInstaller --noconfirm EPUBReader.spec
Pop-Location
```

- 输出为 `source/dist/EPUBReader.exe`。桌面发布前在 `source/version_info.txt` 同步文件与产品版本。升级时退出旧程序，备份 EXE 和静态资源，用同次构建替换它们。回退也要成套恢复。源码入口为 `source/app.py`。
- 本次本地通过 28 项自动化测试和 33 项 Chrome 检查。混合 HTTP 压测 12 个工作线程，预热 60 次，随后 3 组各 240 次全部成功。每轮静置后句柄数 193、线程数 5。短测无法排除长期泄漏。发布前另测真实模型、休眠、窗口退出与移动视口。移动视口和 Python 启动测试不能代替安卓真机安装。
- Android 使用 JDK 17、Gradle 8.5、Python 3.10、Chaquopy。开发用 `gradle -p android assembleDebug`。正式版由 [.github/workflows/build-apk.yml](.github/workflows/build-apk.yml) 执行 `assembleRelease`。保留 `com.zihang.yidu` 和工作流文件路径，版本号取同一工作流递增的 `GITHUB_RUN_NUMBER`。
- 正式签名由 GitHub Secrets 中的 `YIDU_KEYSTORE_BASE64`、`YIDU_KEYSTORE_PASSWORD`、`YIDU_KEY_ALIAS`、`YIDU_KEY_PASSWORD` 提供。不得提交密钥。发布前对比上一版证书、检查 v1/v2、前端资源和 `assets/chaquopy/app.imy`。先上传版本 APK 和旧客户端兼容别名，再更新 `android-latest/version.json`。兼容链接文件名中的 debug 仅为历史命名。
- 安卓回退使用修复后的源码重新构建更高版本号。避免直接卸载导致私有数据丢失。上线后用旧版检查更新，真机复查安装、导入、权限、返回键、切后台、重启、阅读位置、同步和翻译。Windows 发布包不含模型和个人数据。
