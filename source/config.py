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
import tempfile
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


IDLE_MINUTES = (0, 1, 5, 15, 30)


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
    idle_minutes: int = 0

    @property
    def db_path(self) -> str:
        """SQLite 数据库文件路径。"""
        return os.path.join(self.state_dir, "reader.db")


def _write_atomic(path, text):
    """同目录临时文件提交。写失败时原配置保持可读。"""
    folder = os.path.dirname(os.path.abspath(path))
    tmp = tempfile.NamedTemporaryFile(dir=folder, mode="w", encoding="utf-8", delete=False)
    try:
        with tmp:
            tmp.write(text)
        os.replace(tmp.name, path)
    finally:
        if os.path.exists(tmp.name):
            os.unlink(tmp.name)


def _save_sections(path, sections):
    """补齐缺失项，同时保留未知段、注释和键的对齐。多个配置段一次提交。"""
    with open(path, encoding="utf-8-sig") as fh:
        lines = fh.read().splitlines()
    for section, changes in sections.items():
        pending = dict(changes)
        if any("\n" in v or "\r" in v or "\0" in v for v in pending.values()):
            raise ConfigError("配置值不能包含换行或空字符。")
        active = False
        pos = len(lines)
        for i, line in enumerate(lines):
            header = re.match(r"^\s*\[([^]]+)\]", line)
            if header:
                if active:
                    pos = i
                    break
                active = header[1] == section
            elif active:
                key = re.match(r"^\s*([^:=\s;#]+)\s*[:=]\s*", line)
                if key and key[1] in pending:
                    lines[i] = key[0] + pending.pop(key[1])
        if not active:
            lines.extend(["", f"[{section}]"])
            pos = len(lines)
        lines[pos:pos] = [f"{key} = {value}" for key, value in pending.items()]
    _write_atomic(path, "\n".join(lines) + "\n")


def save_theme(path: str, theme: str) -> None:
    _save_sections(path, {"ui": {"default_theme": "dark" if theme == "dark" else "light"}})


def save_api_settings(path, api_key, base_url, model, lookup=None, idle_minutes=None):
    sections = {"api": dict(api_key=api_key, base_url=base_url, model=model)}
    if idle_minutes is not None:
        sections["api"]["idle_minutes"] = str(idle_minutes)
    if lookup is not None:
        sections["lookup"] = lookup
    _save_sections(path, sections)


def save_cloud_settings(path: str, url: str, anon_key: str) -> None:
    _save_sections(path, {"cloud": dict(supabase_url=url, supabase_anon_key=anon_key)})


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


_VISION_SECTION_TEMPLATE = """
[vision]
; ---- 图片翻译（图表里的英文 → 中文小字）用哪个视觉模型 ----
; 凭据默认复用上面 [lookup] 查词那套云端配置，这里通常只填模型名。
; api_key / base_url 留空 = 复用 [lookup]；填了则以这里为准。
model      = deepseek-v4-flash-vision-exp
api_key    =
base_url   =
"""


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

    cp = configparser.ConfigParser(interpolation=None)
    cp.optionxform = str
    with open(path, encoding="utf-8-sig") as fh:
        text = fh.read()
    try:
        cp.read_string(text)
    except configparser.Error as exc:
        raise ConfigError("配置文件格式有误，请检查重复的段落或键。") from exc

    # 对老版本只读一次，缺少的扩展段一次性补齐；只读目录仍允许打开。
    extra = "".join(template for name, template in (
        ("cloud", _CLOUD_SECTION_TEMPLATE),
        ("lookup", _LOOKUP_SECTION_TEMPLATE),
        ("vision", _VISION_SECTION_TEMPLATE),
    ) if not cp.has_section(name))
    if extra:
        try:
            _write_atomic(path, text.rstrip("\n") + "\n" + extra)
            cp.read_string(extra)
        except OSError:
            pass

    if not cp.has_section("api"):
        raise ConfigError("config.ini 缺少 [api] 段落。")

    idle_setting = _get(cp, "api", "idle_minutes", "0")
    idle_minutes = next((n for n in IDLE_MINUTES if str(n) == idle_setting), 0)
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
        idle_minutes=idle_minutes,

        # [cloud] 云端账号 / 同步（不填就只做本地阅读，不影响任何现有功能）
        supabase_url=_get(cp, "cloud", "supabase_url", "").rstrip("/"),
        supabase_anon_key=_get(cp, "cloud", "supabase_anon_key", ""),
        sync_enabled=_get(cp, "cloud", "sync_enabled", True, bool),
        # 派生
        state_dir=state_dir,
        books_dir=books_dir,
        config_path=path,
    )