# <img src="static/brand.png" width="42" alt=""> Yidu

在 Windows 和 Android 上读英文 EPUB。遇到生词可以点选查词，读长句可以切到逐段对照，读完全章再回到原文。书籍、译文、笔记和进度保存在设备上。

[下载 Windows 版](https://github.com/zihangchu301-source/Yidu/releases/download/windows-v1.3.1/Yidu-Windows.zip) · [下载 Android 版](https://github.com/zihangchu301-source/Yidu/releases/tag/android-latest) · [维护与交接](HANDOFF.md)

![Yidu 书架，支持搜索、排序和查看阅读进度](docs/screenshots/shelf.png)

本次更新统一了 Yidu 名称和图标，修复 Android 书架无法上下滑动的问题。升级时沿用原有书库。

## 开始阅读

1. **Windows** 下载安装包，解压到可写目录，打开 `EPUBReader.exe`。首次启动会创建配置。升级前退出阅读器，用压缩包中的 EXE 和三个静态文件覆盖对应文件，保留 `config.ini`、`state`、`static/books` 和 `local-llm`。
2. **Android** 在发布页下载版本号最大的 `yidu-1.0.N.apk`，支持 Android 7.0 及以上的 ARM 设备。已有版本可从应用内检查更新。升级前建议先备份重要笔记。
3. 选择「导入 EPUB」。原文和已缓存译文可离线读取。生成新译文需要配置模型。手机阅读时轻点正文可显示或隐藏工具栏。

## 对照阅读

原文、对照和中文三种视图共用阅读位置。选中文字可翻译、划线和写笔记。支持按章或整本翻译、词典历史和搜索。Windows 还支持系统朗读。

![段落对照与划线](docs/screenshots/reader.png)

<table>
<tr><th>手机书架</th><th>阅读偏好</th></tr>
<tr><td valign="top"><img src="docs/screenshots/mobile.png" width="300" alt="移动端书架和底部操作栏"></td><td valign="top"><img src="docs/screenshots/appearance.png" width="400" alt="字号预览、主题和五套配色"><p>雾蓝、石墨、杏仁、藤紫和浅玫均可搭配浅色或深色主题。设置会记住选择。</p></td></tr>
</table>

截图使用演示书库。手机图来自安卓适配页面的移动视口预览。

## 选择翻译方式

- **云端或自建服务**　在「设置 → 翻译」填写 OpenAI 兼容地址、模型名和密钥。Android 使用可从手机访问的服务。提交的文本会发送到所选服务，费用和数据处理方式由服务商决定。
- **Windows 本地翻译**　此版验证了 NVIDIA CUDA 和 [Hy‑MT3](https://github.com/Tencent-Hunyuan/Hy-MT3) 的 GGUF 模型。程序包不含推理引擎、模型或密钥。按下方说明安装后，在「设置 → 翻译 → 本地模型」保存并重启阅读器。正文翻译可离线运行。
- **查词和图片**　可为查词单独配置 DeepSeek 等服务。对照或中文模式下，支持在图表英文下方显示中文译文。需要支持图片输入的模型，默认复用查词服务的凭据，详见 [配置模板](config.example.ini)。使用外部服务时，相应词句或图片会发送给该服务。
- **同步**　可选登录同步阅读记录。自部署前请阅读 [同步说明](docs/cloud-sync.md)。请勿公开个人配置、账号、书籍或本地数据库。

### Windows 本地模型安装

在 [llama.cpp b13368 发布页](https://github.com/ggml-org/llama.cpp/releases/tag/b13368) 选择 Windows x64 CUDA 12.4 运行包和配套 CUDA 运行库，解压到同一个 `local-llm/llama/` 目录。使用兼容的 NVIDIA 驱动。模型请按发布方许可自行获取。目录与 EXE 同级，布局如下。

```text
EPUBReader.exe
local-llm/
  llama/llama-server.exe
  llama/ggml-cuda.dll
  llama/...              其余配套 DLL
  models/Hy-MT3-7B-IQ2.gguf
```

默认保持模型常驻。希望在阅读时让出显存，可在本地模型设置里选择空闲 1、5、15 或 30 分钟后释放。保存并重启后生效，休眠后首次翻译需重新载入模型。

## 从源码运行

在仓库根目录使用 Windows PowerShell 和 Python 3.13。

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -r source/requirements.txt
.\.venv\Scripts\python source/app.py
.\.venv\Scripts\python -X utf8 -m unittest discover -s tests -v
```

打包、安卓端适配、测试范围与故障排查见 [HANDOFF.md](HANDOFF.md)。发布记录见 [Releases](https://github.com/zihangchu301-source/Yidu/releases)。

MIT
