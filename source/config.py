# -*- coding: utf-8 -*-
"""
config.py —— 配置加载层
================================
职责：
    读取并校验 config.ini，把配置变成程序里可用的 Config 对象。

设计原则（方便其它 AI / 人修改）：
    1. 所有可调项集中在 config.ini，代码中不写死 Key / URL / 模型。
    2. 其它模块只依赖 Config 对象的字段，不直接解析 ini。
    3. 加载时做基本校验，错误信息用中文，方便零基础用户定位问题。
"""

from __future__ import annotations

import configparser
import os
import re
import sys
from dataclasses import dataclass

# ---- 基准目录 ----
# 普通 .py 运行时：与代码同目录
# 被打包成 exe 后（PyInstaller）：__file__ 会指向临时解压目录，数据写进去
# 会随退出丢失，所以改用 exe 所在目录，让书库 / 进度库跟 exe 放在一起。
# 安卓（Chaquopy）：代码打包在只读资源里，数据必须写到应用私有目录，
# 启动时通过环境变量 YIDU_HOME 把可写目录指进来。
_ENV_HOME = os.environ.get("YIDU_HOME")
if _ENV_HOME:
    _BASE_DIR = os.path.abspath(_ENV_HOME)
elif getattr(sys, "frozen", False):
    _BASE_DIR = os.path.dirname(os.path.abspath(sys.executable))
else:
    # 脚本模式：代码在 source/ 里，运行目录是它的上一级。
    # 这样和 exe 模式用的是同一份 config.ini / state / static，
    # 不会出现"源码跑一份数据、exe 跑另一份"的两套书库。
    _BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# config.ini 默认与基准目录同目录
DEFAULT_CONFIG_PATH = os.path.join(_BASE_DIR, "config.ini")

# 用户忘记修改配置时的占位符
_PLACEHOLDER_API_KEYS = {"", "sk-xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx"}


class ConfigError(Exception):
    """配置错误（缺项 / 类型非法 / 文件不存在）。"""


@dataclass
class Config:
    """程序运行时配置（字段与 config.ini 一一对应）。"""

    # ---- [api] ----
    api_key: str
    base_url: str
    model: str

    # ---- [translation] ----
    max_workers: int
    max_chars_per_req: int
    request_timeout: int
    max_retries: int
    retry_wait_base: float
    glossary_sample: int
    summary_window: int
    temperature: float

    # ---- [lookup] 查词（词典）引擎，与全文翻译解耦 ----
    # engine = "cloud" 时查词固定走 cloud 那套（有音标/词性/例句）；
    # engine = "same"  时跟随 [api]（本地翻译模型只有译文，没有词性）。
    lookup_engine: str
    lookup_api_key: str
    lookup_base_url: str
    lookup_model: str

    # ---- [vision] 图片翻译（视觉模型），凭据默认复用 [lookup] ----
    # 正文翻译走本地模型、查词走云端、图片翻译走云端视觉模型，三者解耦。
    # api_key / base_url 留空 = 复用查词那套云端配置，只换模型名。
    vision_model: str
    vision_api_key: str
    vision_base_url: str

    # ---- [server] ----
    host: str
    port: int
    auto_open_browser: bool

    # ---- [ui] ----
    default_font_size: int
    default_theme: str

    # ---- [cloud] ----
    supabase_url: str
    supabase_anon_key: str
    sync_enabled: bool

    # ---- 派生路径 ----
    state_dir: str         # 数据库目录
    books_dir: str         # 书库目录（存放导入的 epub 及其资源）
    config_path: str = ""  # config.ini 实际路径（设置面板回写用）

    @property
    def db_path(self) -> str:
        """SQLite 数据库文件路径。"""
        return os.path.join(self.state_dir, "reader.db")


def save_theme(path: str, theme: str) -> None:
    """
    把用户选择的主题写回 config.ini 的 [ui] default_theme。

    为什么要写回文件：桌面版用的是 pywebview 的独立 WebView2 配置目录，
    如果只记 localStorage，重装 / 清理缓存 / 换配置目录后主题就丢了；
    写在 config.ini 里还能让页面首屏直接按深色渲染，不会先白一下再变黑。

    同样采用“按行替换”，保留文件里的中文注释。
    """
    theme = "dark" if str(theme).strip().lower() == "dark" else "light"

    with open(path, "r", encoding="utf-8-sig") as f:
        lines = f.readlines()

    pattern = re.compile(r"^([ \t]*default_theme[ \t]*=[ \t]*)(.*)$")
    ui_start = None
    ui_end = len(lines)
    found = False

    for i, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            if ui_start is not None and ui_end == len(lines):
                ui_end = i
            if stripped == "[ui]":
                ui_start = i
                ui_end = len(lines)
            continue
        if ui_start is not None and pattern.match(line):
            lines[i] = pattern.sub(lambda m: m.group(1) + theme, line)
            found = True
            break

    if not found:
        if ui_start is None:
            # 没有 [ui] 段：在文件末尾补一段
            if lines and not lines[-1].endswith("\n"):
                lines[-1] += "\n"
            lines.extend(["\n[ui]\n", f"default_theme = {theme}\n"])
        else:
            # 有 [ui] 段但没有这一项：插在该段末尾
            lines.insert(ui_end, f"default_theme = {theme}\n")

    with open(path, "w", encoding="utf-8") as f:
        f.writelines(lines)


def save_api_settings(path: str, api_key: str, base_url: str, model: str) -> None:
    """
    把 [api] 段落里的 api_key / base_url / model 写回 config.ini。

    为什么不用 configparser 写回：configparser 会把文件里的**中文注释全部丢掉**，
    而 config.ini 里的注释对用户（和下一个 AI）很重要。所以这里用"按行替换"的方式，
    只改这三行的值，其余内容（注释、其它段落）原样保留。

    :raises OSError: 文件不可写
    """
    with open(path, "r", encoding="utf-8-sig") as f:
        lines = f.readlines()

    def _replace_in_api_section(key: str, value: str) -> bool:
        """在 [api] 段落里把 `key = ...` 这一行的值换掉；成功返回 True。"""
        in_api = False
        pattern = re.compile(r"^([ \t]*" + re.escape(key) + r"[ \t]*=[ \t]*)(.*)$")
        for i, line in enumerate(lines):
            stripped = line.strip()
            if stripped.startswith("[") and stripped.endswith("]"):
                in_api = stripped == "[api]"
                continue
            if in_api and pattern.match(line):
                lines[i] = pattern.sub(lambda m: m.group(1) + value, line)
                return True
        return False

    found_any = False
    for key, value in (("api_key", api_key), ("base_url", base_url), ("model", model)):
        if _replace_in_api_section(key, value):
            found_any = True

    # 极端情况：config.ini 里没有 [api] 段或没有这些键 → 补一段到文件末尾
    if not found_any:
        lines.append("\n[api]\n")
        lines.append(f"api_key = {api_key}\n")
        lines.append(f"base_url = {base_url}\n")
        lines.append(f"model = {model}\n")

    with open(path, "w", encoding="utf-8") as f:
        f.writelines(lines)


def save_cloud_settings(path: str, url: str, anon_key: str) -> None:
    """
    把 [cloud] 段的 supabase_url / supabase_anon_key 写回 config.ini。

    为什么要这个：安卓版的 config.ini 在应用私有目录里，用户根本摸不到，
    只能在 App 里填。写法和 save_api_settings 一样用"按行替换"，
    保住文件里的中文注释，只改这两行。

    :raises OSError: 文件不可写
    """
    ensure_cloud_section(path)

    with open(path, "r", encoding="utf-8-sig") as f:
        lines = f.readlines()

    def _replace(key: str, value: str) -> bool:
        in_cloud = False
        pattern = re.compile(r"^([ \t]*" + re.escape(key) + r"[ \t]*=[ \t]*)(.*)$")
        for i, line in enumerate(lines):
            stripped = line.strip()
            if stripped.startswith("[") and stripped.endswith("]"):
                in_cloud = stripped == "[cloud]"
                continue
            if in_cloud and pattern.match(line):
                lines[i] = pattern.sub(lambda m: m.group(1) + value, line)
                return True
        return False

    changed = False
    for key, value in (("supabase_url", url), ("supabase_anon_key", anon_key)):
        if _replace(key, value):
            changed = True
    if not changed:
        lines.append("\n[cloud]\n")
        lines.append(f"supabase_url = {url}\n")
        lines.append(f"supabase_anon_key = {anon_key}\n")
        lines.append("sync_enabled = true\n")

    with open(path, "w", encoding="utf-8") as f:
        f.writelines(lines)


# ----------------------------------------------------------------------
# 小工具：按类型读配置项 —— 缺段 / 缺项用默认值，类型不对给中文提示
# ----------------------------------------------------------------------
# kind → (ConfigParser 里对应的读取方法名, 出错提示里对该类型的叫法)
_KINDS = {
    str: ("get", "文本"),
    int: ("getint", "整数"),
    float: ("getfloat", "数字"),
    bool: ("getboolean", "true/false"),
}


def _get(cp: configparser.ConfigParser, section: str, option: str, default, kind=str):
    """读一个配置项：缺段 / 缺项返回 default，类型非法抛中文 ConfigError。"""
    method, name = _KINDS[kind]
    try:
        value = getattr(cp, method)(section, option)
    except (configparser.NoSectionError, configparser.NoOptionError):
        return default
    except ValueError as exc:
        raise ConfigError(f"配置项 [{section}] {option} 必须是{name}：{exc}") from exc
    return value.strip() if kind is str else value


_LOOKUP_SECTION_TEMPLATE = """
[lookup]
; ---- 查词（词典）用哪个引擎 ----
; cloud = 固定走云端（有音标、词性、例句，推荐）
; same  = 和上面的翻译引擎一样（本地翻译模型只会给译文，没有词性）
engine     = cloud
api_key    =
base_url   = https://api.deepseek.com/v1
model      = deepseek-chat
"""


def ensure_lookup_section(path: str) -> None:
    """老 config.ini 没有 [lookup] 段时补一段（缺了只会退回“跟随翻译引擎”，不影响启动）。"""
    try:
        with open(path, "r", encoding="utf-8-sig") as fh:
            text = fh.read()
        if "[lookup]" in text:
            return
        with open(path, "a", encoding="utf-8") as fh:
            if not text.endswith("\n"):
                fh.write("\n")
            fh.write(_LOOKUP_SECTION_TEMPLATE)
    except OSError:
        pass


def save_lookup_settings(path: str, engine: str, api_key: str,
                         base_url: str, model: str) -> None:
    """
    把查词引擎写回 config.ini 的 [lookup] 段（按行替换，保留中文注释）。

    和 save_api_settings 一个套路：configparser 写回会丢掉全部注释，
    所以只改这几行的值。缺段时补一段新的。
    """
    ensure_lookup_section(path)

    with open(path, "r", encoding="utf-8-sig") as f:
        lines = f.readlines()

    def _replace(key: str, value: str) -> bool:
        in_sec = False
        pattern = re.compile(r"^([ \t]*" + re.escape(key) + r"[ \t]*=[ \t]*)(.*)$")
        for i, line in enumerate(lines):
            stripped = line.strip()
            if stripped.startswith("[") and stripped.endswith("]"):
                in_sec = stripped == "[lookup]"
                continue
            if in_sec and pattern.match(line):
                lines[i] = pattern.sub(lambda m: m.group(1) + value, line)
                return True
        return False

    pairs = (("engine", engine), ("api_key", api_key),
             ("base_url", base_url), ("model", model))
    # 注意：不能用 any(...) —— any 会在第一个 True 处短路，
    # 结果只有第一行（engine）被写进去，后面的 key/url/model 全丢。
    changed = False
    for k, v in pairs:
        if _replace(k, v):
            changed = True
    if not changed:
        # [lookup] 段存在但一个键都没有 —— 补在段尾
        insert_at = len(lines)
        in_sec = False
        for i, line in enumerate(lines):
            stripped = line.strip()
            if stripped.startswith("[") and stripped.endswith("]"):
                if in_sec:
                    insert_at = i
                    break
                in_sec = stripped == "[lookup]"
        lines[insert_at:insert_at] = [f"{k} = {v}\n" for k, v in pairs]

    with open(path, "w", encoding="utf-8") as f:
        f.writelines(lines)


_VISION_SECTION_TEMPLATE = """
[vision]
; ---- 图片翻译（图表里的英文 → 中文小字）用哪个视觉模型 ----
; 凭据默认复用上面 [lookup] 查词那套云端配置，这里通常只填模型名。
; api_key / base_url 留空 = 复用 [lookup]；填了则以这里为准。
model      = deepseek-v4-flash-vision-exp
api_key    =
base_url   =
"""


def ensure_vision_section(path: str) -> None:
    """老 config.ini 没有 [vision] 段时补一段（缺了只会用默认值，不影响启动）。"""
    try:
        with open(path, "r", encoding="utf-8-sig") as fh:
            text = fh.read()
        if "[vision]" in text:
            return
        with open(path, "a", encoding="utf-8") as fh:
            if not text.endswith("\n"):
                fh.write("\n")
            fh.write(_VISION_SECTION_TEMPLATE)
    except OSError:
        pass


_CLOUD_SECTION_TEMPLATE = """
[cloud]
; ---- 账号与云端同步（留空也能正常读书，只是不能跨设备同步）----
; 去 Supabase 后台 → Project Settings → API 复制这两个值填进来；
; 只填 anon / public key，**不要**填 service_role key（那个会绕过所有权限）。
; 建表：把 docs/supabase_schema.sql 全文粘到 SQL Editor 执行一次。
supabase_url      =
supabase_anon_key =
sync_enabled      = true
"""


def ensure_cloud_section(path: str) -> None:
    """
    老版本的 config.ini 里没有 [cloud] 段 —— 直接补一段空白的上去。

    为什么要动文件：不然用户想开同步，打开配置却找不到可以填的地方，
    只能靠文档描述"请手动加一段"，零基础用户会卡在这一步。
    只在缺段时追加，已有内容一行不动；文件不可写就安静跳过。
    """
    try:
        with open(path, "r", encoding="utf-8-sig") as fh:
            text = fh.read()
        if "[cloud]" in text:
            return
        with open(path, "a", encoding="utf-8") as fh:
            if not text.endswith("\n"):
                fh.write("\n")
            fh.write(_CLOUD_SECTION_TEMPLATE)
    except OSError:
        pass


# ----------------------------------------------------------------------
# 主入口
# ----------------------------------------------------------------------
def load_config(path: str | None = None) -> Config:
    """
    加载 config.ini 并返回 Config。

    :param path: 配置文件路径，默认使用代码同目录的 config.ini
    :raises ConfigError: 文件不存在或关键项缺失
    """
    path = path or DEFAULT_CONFIG_PATH
    if not os.path.isfile(path):
        raise ConfigError(f"未找到配置文件：{path}\n请先填写 config.ini。")

    ensure_cloud_section(path)   # 老配置自动补 [cloud] 段（缺了就用默认值，不影响启动）
    ensure_lookup_section(path)  # 老配置自动补 [lookup] 段（查词引擎）
    ensure_vision_section(path)  # 老配置自动补 [vision] 段（图片翻译）

    cp = configparser.ConfigParser()
    cp.optionxform = str  # 保留键名原始大小写
    cp.read(path, encoding="utf-8-sig")

    if not cp.has_section("api"):
        raise ConfigError("config.ini 缺少 [api] 段落。")

    api_key = _get(cp, "api", "api_key", "")
    base_url = _get(cp, "api", "base_url", "")
    model = _get(cp, "api", "model", "")

    # ---- 必填校验（给出可操作的中文提示）----
    if api_key in _PLACEHOLDER_API_KEYS:
        raise ConfigError("请在 config.ini 的 [api] api_key 中填写你的 API Key。")
    if not base_url:
        raise ConfigError("请在 config.ini 的 [api] base_url 中填写 Base URL（以 /v1 结尾）。")
    if not base_url.startswith(("http://", "https://")):
        raise ConfigError("base_url 必须是以 http:// 或 https:// 开头的完整地址。")
    if not model:
        raise ConfigError("请在 config.ini 的 [api] model 中填写模型名称。")

    # ---- 派生路径 ----
    base_dir = _BASE_DIR
    state_dir = os.path.join(base_dir, "state")
    books_dir = os.path.join(base_dir, "static", "books")
    os.makedirs(state_dir, exist_ok=True)
    os.makedirs(books_dir, exist_ok=True)

    theme = _get(cp, "ui", "default_theme", "light").lower()
    if theme not in ("light", "dark"):
        theme = "light"

    # ---- 查词引擎 ----
    # cloud：固定用 [lookup] 里的云端配置查词（有音标/词性）
    # same ：跟随 [api]（把本地翻译模型当词典用，只能拿到一句译文）
    lookup_engine = (_get(cp, "lookup", "engine", "same") or "same").lower()
    if lookup_engine not in ("cloud", "same"):
        lookup_engine = "same"
    lookup_api_key = _get(cp, "lookup", "api_key", "")
    lookup_base_url = _get(cp, "lookup", "base_url", "")
    lookup_model = _get(cp, "lookup", "model", "")

    # ---- 图片翻译（视觉模型）：凭据默认复用查词那套云端配置 ----
    vision_model = (_get(cp, "vision", "model", "")
                    or "deepseek-v4-flash-vision-exp")
    vision_api_key = (_get(cp, "vision", "api_key", "")
                      or lookup_api_key or api_key)
    vision_base_url = (_get(cp, "vision", "base_url", "")
                       or lookup_base_url or base_url)

    return Config(
        # [api]
        api_key=api_key,
        base_url=base_url.rstrip("/"),
        model=model,
        # [translation]
        max_workers=max(1, _get(cp, "translation", "max_workers", 5, int)),
        max_chars_per_req=max(200, _get(cp, "translation", "max_chars_per_req", 1800, int)),
        request_timeout=max(10, _get(cp, "translation", "request_timeout", 120, int)),
        max_retries=max(1, _get(cp, "translation", "max_retries", 6, int)),
        retry_wait_base=max(0.5, _get(cp, "translation", "retry_wait_base", 2, float)),
        glossary_sample=max(10, _get(cp, "translation", "glossary_sample", 120, int)),
        summary_window=max(1, _get(cp, "translation", "summary_window", 8, int)),
        temperature=_get(cp, "translation", "temperature", 0.3, float),
        # [lookup] 查词走哪套引擎（默认云端：本地模型只有译文，没有词性）
        lookup_engine=lookup_engine,
        lookup_api_key=lookup_api_key or api_key,
        lookup_base_url=(lookup_base_url or base_url).rstrip("/"),
        lookup_model=lookup_model or model,
        # [vision] 图片翻译：只换模型名，凭据复用 [lookup]（见上）
        vision_model=vision_model,
        vision_api_key=vision_api_key,
        vision_base_url=vision_base_url.rstrip("/"),
        # [server]
        host=_get(cp, "server", "host", "127.0.0.1") or "127.0.0.1",
        port=_get(cp, "server", "port", 5000, int),
        auto_open_browser=_get(cp, "server", "auto_open_browser", True, bool),
        # [ui]
        default_font_size=_get(cp, "ui", "default_font_size", 19, int),
        default_theme=theme,
        # [cloud] 云端账号 / 同步（不填就只做本地阅读，不影响任何现有功能）
        supabase_url=_get(cp, "cloud", "supabase_url", "").rstrip("/"),
        supabase_anon_key=_get(cp, "cloud", "supabase_anon_key", ""),
        sync_enabled=_get(cp, "cloud", "sync_enabled", True, bool),
        # 派生
        state_dir=state_dir,
        books_dir=books_dir,
        config_path=path,
    )