# -*- coding: utf-8 -*-
"""
translator.py —— AI 翻译层
===========================
职责：所有“和大模型打交道”的逻辑都在这里，包含四件事：
    1. 生成术语表（人名/地名/专有名词 → 统一中文译名）
    2. 批量翻译全书段落（拼批 + JSON 数组对齐 + 并发 + 重试 + 前文摘要）
    3. 点词/句的即时翻译（按需，带本地缓存）
    4. 生成“前文摘要”，让跨段落翻译保持连贯

异常设计（重要）：
    * FatalAPIError    —— 不可重试（Key 无效、余额不足、参数错误）。立刻停止并提示用户。
    * RetryableAPIError—— 可重试（超时、限流 429、服务器 5xx）。由 tenacity 自动退避重试。
    这样能把“用户需要处理的问题”和“等一下就好”的问题区分开。

调用的大模型接口是 OpenAI 兼容格式，因此换服务商只需改 config.ini。
"""

from __future__ import annotations

import base64
import json
import re
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Callable, Dict, List, Optional

import openai
from openai import OpenAI
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from state_manager import STATUS_DONE, STATUS_FAILED, hash_text


# ======================================================================
# 异常：把“能不能重试”这件事显式表达出来
# ======================================================================
class FatalAPIError(Exception):
    """不可重试的错误（需要用户介入，如 Key/余额/请求参数问题）。"""


class RetryableAPIError(Exception):
    """可重试的错误（网络抖动、限流、服务端临时故障）。"""


# ======================================================================
# 提示词（Prompt）集中放在这里，方便统一修改
# ======================================================================
# 本机回环地址一律不走系统代理。
# 开着 Clash / V2Ray 时 HTTP_PROXY 会把 127.0.0.1:8080 的请求也转出去，
# llama.cpp 收到被改写过的请求会间歇性回 404 File Not Found。
# 这里在进程级补上 NO_PROXY，比给每个 client 单独配 http_client 更稳。
import os as _os

_no_proxy = _os.environ.get("NO_PROXY", "")
for _host in ("127.0.0.1", "localhost", "::1"):
    if _host not in _no_proxy:
        _no_proxy = f"{_host},{_no_proxy}" if _no_proxy else _host
_os.environ["NO_PROXY"] = _no_proxy
_os.environ["no_proxy"] = _no_proxy

SYSTEM_TRANSLATE = (
    "你是一位资深文学翻译家，负责把一本英文书逐段翻译成流畅自然、符合中文阅读习惯的中文。\n"
    "你会收到一个 JSON 对象，包含三个字段：\n"
    "  - glossary：术语表（英文 -> 中文），你必须严格遵守；\n"
    "  - summary：前文摘要，帮助你理解上下文；\n"
    "  - segments：待翻译的英文文本数组，每一项是一小段（可能是句子或短语）。\n"
    "要求：\n"
    "  1. 严格按顺序逐项翻译，不得合并或拆分，返回数组长度必须与 segments 完全一致；\n"
    "  2. 严格遵守术语表中的译名，不得自行更改；\n"
    "  3. 结合 summary 与前后语义，保证译文连贯、自然、可读；\n"
    "  4. 不要输出任何解释性文字，只返回 JSON：{\"translations\": [\"...\", \"...\"]}。"
)

SYSTEM_ON_DEMAND = (
    "你是一位资深翻译。用户会给出一个英文单词或句子（可能附带上下文）。\n"
    "请给出准确、自然的中文翻译：\n"
    "  - 若是单词：给出最贴切的词义，可附极简释义（用中文分号分隔多个义项）；\n"
    "  - 若是句子：直接给出通顺的中文译文。\n"
    "只输出译文本身，不要任何解释、不要加引号。"
)

SYSTEM_GLOSSARY = (
    "你是图书翻译项目的术语管理员。请从给定的英文片段中找出主要的人名、地名、专有名词，"
    "以及反复出现的关键词，并给出统一、准确的中文译名。\n"
    "只输出 JSON，格式为：{\"terms\": [{\"en\": \"Harry\", \"zh\": \"哈利\"}, ...]}。\n"
    "不要输出任何解释性文字。"
)

SYSTEM_DICTIONARY = (
    "你是一部权威的英汉词典。用户会给你一个英文单词或短语，请给出词条解释。\n"
    "只输出 JSON，格式如下（不要输出任何解释性文字）：\n"
    "{\n"
    '  "word": "词条原形",\n'
    '  "phonetic": "音标（英式或美式，不知道就留空字符串）",\n'
    '  "entries": [{"pos": "词性，如 n. / v. / adj. / phr.", "meaning": "中文释义"}],\n'
    '  "example": "一个英文例句（可选，没有就留空字符串）",\n'
    '  "example_zh": "上面例句的中文翻译（可选）"\n'
    "}\n"
    "要求：\n"
    "  1. entries 给出 1~4 个最常用的义项，按常用程度排序；\n"
    "  2. 释义要精炼准确、符合中文词典的表达习惯（不要长篇解释）；\n"
    "  3. 如果是短语/固定搭配，pos 用 phr. 并给出整体意思。"
)

SYSTEM_SUMMARY = (
    "请用一小段中文概括以下英文内容的情节要点，突出人物、地点、事件与关系，"
    "用于后续翻译时保持上下文连贯。只输出概括本身，不要解释。"
)


# ======================================================================
# 辅助函数
# ======================================================================
def _classify_error(exc: Exception) -> Exception:
    """把底层异常翻译成“可重试 / 不可重试”，并给出中文原因。"""
    # 鉴权 / 权限：Key 错了或没权限
    if isinstance(exc, openai.AuthenticationError):
        return FatalAPIError("API Key 无效或已失效，请检查 config.ini 的 api_key。")
    if isinstance(exc, openai.PermissionDeniedError):
        return FatalAPIError("该 API Key 没有调用该模型的权限，请检查账号或模型名称。")

    # 状态码类错误
    if isinstance(exc, openai.RateLimitError):
        return RetryableAPIError("触发服务限流（429），稍等将自动重试。")
    if isinstance(exc, openai.APIStatusError):
        code = getattr(exc, "status_code", None)
        if code == 402:
            return FatalAPIError("API 账户余额不足，请充值后再试。")
        if code == 401:
            return FatalAPIError("API Key 无效（401），请检查 config.ini。")
        if code == 403:
            return FatalAPIError("访问被拒绝（403），请检查账号权限或模型名称。")
        if code == 400:
            return FatalAPIError(f"请求被拒绝（400）：{exc}")
        if code is not None and 500 <= code < 600:
            return RetryableAPIError(f"服务端错误（{code}），将自动重试。")
        return FatalAPIError(f"API 返回错误（{code}）：{exc}")

    # 网络类错误
    if isinstance(exc, (openai.APITimeoutError, openai.APIConnectionError)):
        return RetryableAPIError("网络超时或连接失败，将自动重试。")

    # 其它未知错误：保守地当作可重试
    return RetryableAPIError(f"调用失败：{exc}")


def test_connection(api_key: str, base_url: str, model: str, timeout: int = 30) -> str:
    """
    用给定的配置发一次**最小请求**，验证 Key / 接口地址 / 模型名能不能用。

    供「设置」面板里的「测试连接」按钮调用。成功返回一句提示文字；
    失败则抛出 FatalAPIError / RetryableAPIError（错误信息已是中文，可直接提示用户）。
    """
    client = OpenAI(api_key=api_key, base_url=base_url, timeout=timeout)
    try:
        client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": "请只回复两个字：成功"}],
        )
    except Exception as exc:  # 交给统一的错误分类器翻译成中文
        raise _classify_error(exc)
    return "连接成功"


def _extract_json(text: str) -> dict:
    """
    从模型回复中稳妥地解析出 JSON 对象。
    兼容 ```json 代码块包裹、前后有多余文字等情况。
    """
    text = (text or "").strip()
    # 去掉 ```json ... ``` 围栏
    text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    try:
        return json.loads(text)
    except Exception:
        pass
    # 兜底：截取第一个 { 到最后一个 }
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        return json.loads(text[start:end + 1])
    raise ValueError("无法从模型回复中解析出 JSON。")


def _make_batches(segments: List[dict], max_chars: int) -> List[List[dict]]:
    """
    把段落按顺序拼成一批一批的（贪心装箱）：每批源文字符数不超过 max_chars。
    这样能在“省请求”和“不超长”之间取得平衡。
    """
    batches: List[List[dict]] = []
    cur: List[dict] = []
    cur_len = 0
    for seg in segments:
        length = len(seg["source"])
        if cur and cur_len + length > max_chars:
            batches.append(cur)
            cur, cur_len = [], 0
        cur.append(seg)
        cur_len += length
    if cur:
        batches.append(cur)
    return batches


# ======================================================================
# 翻译器
# ======================================================================
class Translator:
    """封装大模型调用；构造后即可用于全文翻译与点词翻译。"""

    def __init__(self, cfg, store):
        self.cfg = cfg
        self.store = store
        # 本地模型（127.0.0.1）必须绕开系统代理：
        # 开着 Clash 之类的代理时，HTTP_PROXY 会把 localhost 的请求也转走，
        # llama.cpp 收到的是被改写过的请求，直接回 404 File Not Found。
        client_kwargs = {}
        if self.is_mt_model:
            try:
                import httpx
                client_kwargs["http_client"] = httpx.Client(
                    trust_env=False, timeout=cfg.request_timeout)
            except Exception:
                pass
        self.client = OpenAI(
            api_key=cfg.api_key or "local",
            base_url=cfg.base_url,
            timeout=cfg.request_timeout,
            **client_kwargs,
        )
        # 动态构建“带退避重试”的聊天函数（重试次数来自配置）
        self._chat = retry(
            stop=stop_after_attempt(cfg.max_retries),
            wait=wait_exponential(multiplier=cfg.retry_wait_base,
                                  min=cfg.retry_wait_base, max=60),
            retry=retry_if_exception_type(RetryableAPIError),
            reraise=True,
        )(self._raw_chat)

        # ---- 查词（词典）专用的第二个客户端 ----
        # 全文翻译可以用本地小模型（快、免费），但本地翻译模型只会给一句译文，
        # 没有音标/词性/例句。所以查词单独配一套云端引擎：翻译走本地、查词走云端。
        self.dict_client = None
        self.dict_model = ""
        self.dict_is_mt = False
        self._init_lookup_client(cfg)

        # ---- 图片翻译专用的视觉客户端 ----
        # 凭据复用查词那套云端配置（config 里 [vision] 已做好回退），
        # 只是模型名换成能看图的视觉模型；正文翻译的本地模型完全不受影响。
        self.vision_client = None
        self.vision_model = (getattr(cfg, "vision_model", "")
                             or "deepseek-v4-flash-vision-exp")
        self._init_vision_client(cfg)
        self._vision_chat = retry(
            stop=stop_after_attempt(cfg.max_retries),
            wait=wait_exponential(multiplier=cfg.retry_wait_base,
                                  min=cfg.retry_wait_base, max=60),
            retry=retry_if_exception_type(RetryableAPIError),
            reraise=True,
        )(self._raw_vision_chat)
        self._dict_chat = retry(
            stop=stop_after_attempt(cfg.max_retries),
            wait=wait_exponential(multiplier=cfg.retry_wait_base,
                                  min=cfg.retry_wait_base, max=60),
            retry=retry_if_exception_type(RetryableAPIError),
            reraise=True,
        )(self._raw_dict_chat)

    # ------------------------------------------------------------------
    # 查词引擎：独立于翻译引擎
    # ------------------------------------------------------------------
    def _init_lookup_client(self, cfg) -> None:
        """按 [lookup] 配置建词典客户端；配置不全就保持 None（退回跟随翻译引擎）。"""
        engine = (getattr(cfg, "lookup_engine", "same") or "same").lower()
        if engine != "cloud":
            return
        key = (getattr(cfg, "lookup_api_key", "") or "").strip()
        base = (getattr(cfg, "lookup_base_url", "") or "").strip().rstrip("/")
        model = (getattr(cfg, "lookup_model", "") or "").strip()
        if not (key and base and model):
            return
        # 和翻译引擎是同一套（地址+模型都相同）→ 不必再造一个客户端
        if base == (cfg.base_url or "").rstrip("/") and model == cfg.model:
            return

        kwargs = {}
        is_local = "127.0.0.1" in base or "localhost" in base
        if is_local:
            try:
                import httpx
                kwargs["http_client"] = httpx.Client(
                    trust_env=False, timeout=cfg.request_timeout)
            except Exception:
                pass
        try:
            self.dict_client = OpenAI(
                api_key=key, base_url=base, timeout=cfg.request_timeout, **kwargs)
        except Exception:
            self.dict_client = None
            return
        self.dict_model = model
        self.dict_is_mt = (
            is_local
            or "hy-mt" in model.lower()
            or "hunyuan-mt" in model.lower()
        )

    def _init_vision_client(self, cfg) -> None:
        """按 [vision] 配置建视觉客户端；配置不全就保持 None（图片翻译静默跳过）。"""
        key = (getattr(cfg, "vision_api_key", "") or "").strip()
        base = (getattr(cfg, "vision_base_url", "") or "").strip().rstrip("/")
        if not (key and base and self.vision_model):
            return
        # 本地翻译模型（llama.cpp）看不了图：地址是本机就别建，免得白发请求。
        if "127.0.0.1" in base or "localhost" in base:
            return
        # 和查词是同一套地址 → 复用词典客户端，只在调用时换模型名。
        if self.dict_client is not None and base == (
                getattr(cfg, "lookup_base_url", "") or "").rstrip("/"):
            self.vision_client = self.dict_client
            return
        try:
            self.vision_client = OpenAI(
                api_key=key, base_url=base, timeout=cfg.request_timeout)
        except Exception:
            self.vision_client = None

    def _raw_vision_chat(self, messages: List[dict]) -> str:
        """图片翻译专用：走视觉客户端 + 视觉模型名。"""
        return self._raw_chat(messages, json_mode=True, temperature=0.1,
                              client=self.vision_client,
                              model=self.vision_model)

    # ------------------------------------------------------------------
    # 图片翻译：图表里的英文 → 中文（带位置坐标）
    # ------------------------------------------------------------------
    def translate_image(self, image_bytes: bytes, mime: str) -> List[dict]:
        """
        把一张图片发给云端视觉模型，返回图中英文「文字块」的清单：
        [{"en": 原文, "zh": 中文, "x": 左, "y": 上, "w": 宽, "h": 高}, ...]
        坐标是图片宽/高的百分比（0~100），x/y 为整块英文左上角。

        ⚠️ 按「文字块」而不是按「行」返回（2026-12-21 晚改）：
        像 "Including social / transfers in kind" 这种被宽度折成两行的词组，
        必须合成一条并整块翻译；逐行翻出来的是「包括实物」+「社会转移」这样的
        半句话，既拼不成一句，也没地方在每行下面各塞一行中文（会盖住下一行英文）。
        前端在整块最后一行英文下面只放一条完整中文，整齐也不挡字。

        无文字（纯照片）返回空列表。失败抛 Fatal/RetryableAPIError。
        """
        if self.vision_client is None:
            raise FatalAPIError(
                "图片翻译未配置：请检查 config.ini 的 [lookup] 云端配置"
                "与 [vision] model。")
        data_uri = "data:{};base64,{}".format(
            mime, base64.b64encode(image_bytes).decode("ascii"))
        prompt = (
            "你是图表双语排版助手。看这张图片，把其中所有需要翻译的英文文字块"
            "（标题、副标题、图例、标注、脚注、数据来源等）翻译成简体中文。\n"
            "要求：\n"
            "1. 只输出一个 JSON 对象，格式："
            '{"items":[{"en":"英文原文","zh":"中文译文","x":0,"y":0,"w":0,"h":0}]}\n'
            "2. 同一个完整意思的英文如果因为宽度折成了多行（比如图中的图例标注分成两行），"
            "必须合并成一条：en 用空格连接各行原文，zh 给出整个词组的完整中文，"
            "不要拆成两条分别翻译。\n"
            "3. x、y 是整块英文左上角在图片中的位置，w、h 是整块英文（包含所有折行）"
            "的宽和高，全部用图片宽/高的百分比表示（0~100，可以带小数）。"
            "框要贴合实际文字：y+h 是最后一行英文的底边，不要多留空白，也不要切掉文字。\n"
            "4. 跳过纯数字、年份、坐标轴刻度、页码这类不需要翻译的内容。\n"
            "5. 不要遗漏小字脚注，也不要编造原文里没有的英文。\n"
            "6. 图片里没有英文文字（纯照片）时输出 {\"items\":[]}。\n"
            "7. 不要输出 JSON 以外的任何文字。"
        )
        # 图片只能放在 user 消息里（放 system/assistant 会被服务端拒绝）。
        reply = self._vision_chat([{
            "role": "user",
            "content": [
                {"type": "text", "text": prompt},
                {"type": "image_url",
                 "image_url": {"url": data_uri, "detail": "high"}},
            ],
        }])
        try:
            data = _extract_json(reply)
            items = data.get("items") if isinstance(data, dict) else None
        except Exception:
            items = None
        if not isinstance(items, list):
            # 兜底：模型直接返回了 JSON 数组
            try:
                parsed = json.loads(reply)
                items = parsed if isinstance(parsed, list) else []
            except Exception:
                raise FatalAPIError("图片翻译结果解析失败，模型返回的不是 JSON。")
        out = []
        for it in items[:60]:
            if not isinstance(it, dict):
                continue
            en = str(it.get("en") or "").strip()
            zh = str(it.get("zh") or "").strip()
            if not en or not zh:
                continue
            if re.fullmatch(r"[0-9\s.,%+\-–—/()]+", en):
                continue  # 纯数字/刻度不译
            try:
                x = float(it.get("x")); y = float(it.get("y"))
                w = float(it.get("w")); h = float(it.get("h"))
            except (TypeError, ValueError):
                continue
            # 坐标钳制到合法范围，模型偶尔会给出略超界的数
            x = min(max(x, 0.0), 99.0); y = min(max(y, 0.0), 99.0)
            w = min(max(w, 1.0), 100.0 - x); h = min(max(h, 0.5), 100.0 - y)
            out.append({"en": en, "zh": zh,
                        "x": round(x, 2), "y": round(y, 2),
                        "w": round(w, 2), "h": round(h, 2)})
        return out

    @property
    def lookup_engine_name(self) -> str:
        """给设置面板显示用：现在查词到底走哪套。"""
        if self.dict_client is not None:
            return f"cloud:{self.dict_model}"
        return f"same:{self.cfg.model}"

    # ------------------------------------------------------------------
    # 底层：一次聊天调用
    # ------------------------------------------------------------------
    # ------------------------------------------------------------------
    # 纯翻译模型（Hy-MT2 这类）适配
    # ------------------------------------------------------------------
    # 这类模型只会"翻译"，不会按 JSON 输出：让它返回 {"translations":[...]}
    # 时它会把模板原样抄回来，或者直接给 {}。所以本地模型走"逐段纯文本"，
    # 不碰 json_mode，也不做术语表/摘要那套结构化提示。
    @property
    def is_mt_model(self) -> bool:
        base = (self.cfg.base_url or "").lower()
        model = (self.cfg.model or "").lower()
        return ("127.0.0.1" in base or "localhost" in base
                or "hy-mt" in model or "hunyuan-mt" in model)

    def _mt_translate(self, text: str, glossary: Optional[dict] = None) -> str:
        """用官方推荐的一句话模板翻译一段；术语表以"参考译法"的形式塞进提示。

        指令必须用英文：Hy-MT2-7B 对这版中文模板会直接把原文原样回显
        （2026-11-22 实测，「翻译为简体中文」「翻译为中文」两种写法都是 echo，
        英文模板在 1.8B / 7B 上都正常）。
        """
        text = (text or "").strip()
        if not text:
            return ""
        prompt = ""
        if glossary:
            pairs = [f"{k} translates to {v}" for k, v in list(glossary.items())[:30]]
            prompt += "Reference the following translations:\n" + "\n".join(pairs) + "\n\n"
        prompt += ("Translate the following segment into Chinese, without additional "
                   f"explanation.\n\n{text}")
        return self._raw_chat([{"role": "user", "content": prompt}]).strip()

    def _raw_chat(self, messages: List[dict], json_mode: bool = False,
                  temperature: Optional[float] = None,
                  client=None, model: Optional[str] = None) -> str:
        """真正发起一次 API 请求；异常已分类为 Fatal/Retryable。

        client / model 可覆盖：查词用的词典引擎是另一个客户端，
        共用这一套错误分类与重试逻辑。
        """
        cli = client or self.client
        kwargs = {
            "model": model or self.cfg.model,
            "messages": messages,
            "temperature": self.cfg.temperature if temperature is None else temperature,
        }
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}

        try:
            resp = cli.chat.completions.create(**kwargs)
        except openai.BadRequestError:
            # 有些服务商不支持 response_format，去掉后重试一次
            if json_mode:
                kwargs.pop("response_format", None)
                try:
                    resp = cli.chat.completions.create(**kwargs)
                except Exception as exc2:
                    raise _classify_error(exc2)
            else:
                raise
        except Exception as exc:
            raise _classify_error(exc)

        return (resp.choices[0].message.content or "").strip()

    def _raw_dict_chat(self, messages: List[dict], json_mode: bool = False,
                       temperature: Optional[float] = None) -> str:
        """查词专用：走词典客户端。"""
        return self._raw_chat(messages, json_mode=json_mode,
                              temperature=temperature,
                              client=self.dict_client, model=self.dict_model)

    # ------------------------------------------------------------------
    # 1) 生成术语表
    # ------------------------------------------------------------------
    def generate_glossary(self, segments: List[dict]) -> Dict[str, str]:
        """
        从全书抽样，让模型总结人名/地名/专名对照表。

        :return: {"Harry": "哈利", ...}；失败时返回空字典（不阻断翻译）
        """
        texts = [s["source"].strip() for s in segments if s["source"].strip()]
        if not texts:
            return {}
        if self.is_mt_model:
            return {}   # 纯翻译模型不做术语抽取（要求 JSON 会得到空结果）

        # 等距抽样，控制 token 成本
        n = self.cfg.glossary_sample
        if len(texts) > n:
            step = len(texts) / n
            sample = [texts[int(i * step)] for i in range(n)]
        else:
            sample = texts

        joined = "\n".join(sample)[:15000]
        try:
            reply = self._chat(
                [
                    {"role": "system", "content": SYSTEM_GLOSSARY},
                    {"role": "user", "content": joined},
                ],
                json_mode=True,
            )
            data = _extract_json(reply)
            terms = data.get("terms", [])
            glossary = {}
            for item in terms:
                en, zh = item.get("en"), item.get("zh")
                if en and zh:
                    glossary[str(en).strip()] = str(zh).strip()
            return glossary
        except FatalAPIError:
            raise  # 鉴权/余额问题必须让用户知道
        except Exception:
            return {}  # 其它情况不阻断，只是没有术语表

    # ------------------------------------------------------------------
    # 2) 批量翻译
    # ------------------------------------------------------------------
    def translate_batch(self, texts: List[str], glossary: dict, summary: str) -> List[str]:
        """
        一次翻译多段文本，要求返回等长的译文数组。
        返回数量不一致时会重试，最多 3 次，仍不一致则抛异常（由上层降级处理）。
        """
        if self.is_mt_model:
            out: List[str] = []
            for t in texts:
                out.append(self._mt_translate(t, glossary))
            return out

        payload = {
            "glossary": glossary or {},
            "summary": summary or "",
            "segments": texts,
        }
        user_content = json.dumps(payload, ensure_ascii=False)

        for _ in range(3):
            reply = self._chat(
                [
                    {"role": "system", "content": SYSTEM_TRANSLATE},
                    {"role": "user", "content": user_content},
                ],
                json_mode=True,
            )
            data = _extract_json(reply)
            translations = data.get("translations")
            if isinstance(translations, list) and len(translations) == len(texts):
                return [str(t) for t in translations]
        raise RetryableAPIError("模型返回的段落数量与请求不一致，已放弃该批次。")

    def _translate_batch_safe(self, batch: List[dict], glossary: dict, summary: str) -> List[dict]:
        """
        翻译一批，并保证一定返回结果（永不抛异常）。
        批次整体失败时，降级为“逐段单独翻译”，尽量多救回一些段落。
        """
        texts = [seg["source"] for seg in batch]
        try:
            translations = self.translate_batch(texts, glossary, summary)
            return [
                {"index": seg["seg_index"], "translated": t, "status": STATUS_DONE}
                for seg, t in zip(batch, translations)
            ]
        except FatalAPIError:
            raise  # 鉴权/余额问题直接向上抛，终止整个任务
        except Exception:
            # 降级：逐段翻译
            results = []
            for seg in batch:
                try:
                    t = self.translate_phrase(seg["source"], context=summary, use_cache=False)
                    results.append({"index": seg["seg_index"], "translated": t, "status": STATUS_DONE})
                except FatalAPIError:
                    raise
                except Exception:
                    results.append({"index": seg["seg_index"], "translated": "", "status": STATUS_FAILED})
            return results

    # ------------------------------------------------------------------
    # 3) 点词/句翻译（按需 + 缓存）
    # ------------------------------------------------------------------
    def translate_phrase(self, text: str, context: str = "", use_cache: bool = True) -> str:
        """
        翻译用户选中的单词或句子。

        :param use_cache: 是否使用/写入本地缓存（全文翻译的降级路径可关掉）
        """
        text = (text or "").strip()
        if not text:
            return ""

        cache_key = hash_text(text)
        if use_cache:
            cached = self.store.get_phrase(cache_key)
            if cached is not None:
                return cached

        user_content = text
        if context:
            user_content = f"【上下文】{context[:500]}\n\n【待翻译】{text}"

        result = self._chat(
            [
                {"role": "system", "content": SYSTEM_ON_DEMAND},
                {"role": "user", "content": user_content},
            ],
            json_mode=False,
        ).strip()

        if use_cache and result:
            self.store.set_phrase(cache_key, text, result)
        return result

    # ------------------------------------------------------------------
    # 词典：查一个单词 / 短语的英汉释义（带本地缓存）
    # ------------------------------------------------------------------
    def lookup_word(self, text: str) -> dict:
        """
        查词典：返回结构化词条 {"word", "phonetic", "entries":[{pos, meaning}], "example", "example_zh"}。

        走哪个引擎由 [lookup] 决定，与「全文翻译」用的引擎解耦：
          * 配了云端词典（默认 DeepSeek）→ 永远走云端，拿得到音标/词性/例句；
          * 没配 → 跟随翻译引擎；若翻译引擎是本地纯翻译模型，只能给一句译文。

        结果缓存在 phrase_cache 表里（键里带引擎标记，切换引擎不会串味），
        所以同一个词查第二次不再花钱。
        """
        text = (text or "").strip()
        if not text:
            return {}

        # ① 有独立词典引擎：默认云端，结构化输出
        if self.dict_client is not None:
            if self.dict_is_mt:
                return self._lookup_plain(text, self._mt_translate_via_dict, "mt2")
            return self._lookup_structured(text, self._dict_chat, "cloud")

        # ② 没有独立词典引擎：跟随翻译引擎（老行为）
        if self.is_mt_model:
            return self._lookup_plain(text, self._mt_translate, "mt")
        return self._lookup_structured(text, self._chat, "main")

    def _mt_translate_via_dict(self, text: str) -> str:
        """把词典客户端当成纯翻译模型用（[lookup] 被指到本地模型时才会走到）。"""
        prompt = ("Translate the following segment into Chinese, without additional "
                  f"explanation.\n\n{text}")
        return self._dict_chat([{"role": "user", "content": prompt}]).strip()

    def _lookup_plain(self, text: str, translate_fn, tag: str) -> dict:
        """纯翻译模型只能给译文：词性、音标留空。"""
        cache_key = hash_text(f"dict|{tag}|{text.lower()}")
        cached = self.store.get_phrase(cache_key)
        if cached:
            try:
                return json.loads(cached)
            except json.JSONDecodeError:
                pass
        try:
            zh = translate_fn(text)
        except FatalAPIError:
            raise
        except Exception:
            zh = ""
        entry = {"word": text, "phonetic": "",
                 "entries": [{"pos": "", "meaning": zh}] if zh else [],
                 "example": "", "example_zh": ""}
        if zh:
            self.store.set_phrase(cache_key, text, json.dumps(entry, ensure_ascii=False))
        return entry

    def _lookup_structured(self, text: str, chat_fn, tag: str) -> dict:
        """通用大模型当词典：要求返回 JSON 词条（音标/词性/释义/例句）。"""
        cache_key = hash_text(f"dict|{tag}|{text.lower()}")
        cached = self.store.get_phrase(cache_key)
        if cached:
            try:
                return json.loads(cached)
            except json.JSONDecodeError:
                pass  # 缓存坏了就重新查

        reply = chat_fn(
            [
                {"role": "system", "content": SYSTEM_DICTIONARY},
                {"role": "user", "content": text},
            ],
            json_mode=True,
        )
        data = _extract_json(reply)

        # 规范化成前端好渲染的结构（模型偶尔会缺字段）
        entries = []
        for item in data.get("entries") or []:
            if isinstance(item, dict):
                meaning = str(item.get("meaning") or "").strip()
                if meaning:
                    entries.append({
                        "pos": str(item.get("pos") or "").strip(),
                        "meaning": meaning,
                    })
        entry = {
            "word": str(data.get("word") or text).strip(),
            "phonetic": str(data.get("phonetic") or "").strip(),
            "entries": entries,
            "example": str(data.get("example") or "").strip(),
            "example_zh": str(data.get("example_zh") or "").strip(),
        }

        self.store.set_phrase(cache_key, text, json.dumps(entry, ensure_ascii=False))
        return entry

    # ------------------------------------------------------------------
    # 4) 前文摘要
    # ------------------------------------------------------------------
    def _summarize(self, prev_summary: str, new_text: str) -> str:
        """把“已有摘要 + 新增内容”压缩成一份新的中文摘要。"""
        user_content = (
            f"【已有摘要】\n{prev_summary or '（暂无）'}\n\n"
            f"【新增内容】\n{new_text[:6000]}"
        )
        return self._chat(
            [
                {"role": "system", "content": SYSTEM_SUMMARY},
                {"role": "user", "content": user_content},
            ]
        ).strip()

    # ------------------------------------------------------------------
    # 内部：确保术语表存在（没有则按全书抽样生成一次并写入 meta）
    # ------------------------------------------------------------------
    def _ensure_glossary(self, book_hash: str, all_segments: List[dict]) -> dict:
        """
        取本书术语表；不存在时生成一次并落库，保证“全文翻译”与“按章翻译”口径一致。

        术语表一旦生成就永久复用 —— 这也是为什么前面用户已经翻过一部分的书，
        切到「对照」按章补翻时不会换一套译名。
        """
        glossary = self.store.get_glossary(book_hash)
        if glossary is None:
            glossary = self.generate_glossary(all_segments)
            self.store.set_glossary(book_hash, glossary)
        return glossary

    # ------------------------------------------------------------------
    # 内部：核心翻译循环（全文翻译 / 按章翻译共用）
    # ------------------------------------------------------------------
    def _translate_segments(
        self,
        book_hash: str,
        pending: List[dict],
        glossary: dict,
        summary: str,
        cancel_event: Optional[threading.Event],
        progress_cb: Optional[Callable[[int, int, int], None]],
        done_count: int,
        total: int,
        update_summary: bool,
    ):
        """
        翻译给定的一批“待译段落”：分批 + 线程池并发 + 每批立刻落库。

        抽出来是为了让「全文翻译」和「按章翻译」共用同一套分批 / 并发 / 重试 / 降级逻辑，
        避免两处实现漂移（改了一处忘另一处）。

        :param done_count: 计数起点（已完成段数），便于进度回调显示整体进度
        :param total: 进度回调里用的“总数”
        :param update_summary: 是否滚动更新前文摘要（整本书顺序翻译需要；按章补翻不需要）
        :return: (done_count, failed_count, cancelled)
        """
        batches = _make_batches(pending, self.cfg.max_chars_per_req)
        failed_count = 0
        cancelled = False

        # 每个“轮次”并发处理 max_workers 个批次；轮次之间更新摘要，保证顺序感
        with ThreadPoolExecutor(max_workers=self.cfg.max_workers) as pool:
            batches_since_summary = 0
            for i in range(0, len(batches), self.cfg.max_workers):
                if cancel_event is not None and cancel_event.is_set():
                    cancelled = True
                    break
                chunk = batches[i:i + self.cfg.max_workers]
                futures = [
                    pool.submit(self._translate_batch_safe, b, glossary, summary)
                    for b in chunk
                ]

                for fut in as_completed(futures):
                    results = fut.result()  # FatalAPIError 会在此抛出并终止
                    self.store.save_results_bulk(book_hash, results)  # 每批立刻落库
                    for r in results:
                        if r["status"] == STATUS_DONE:
                            done_count += 1
                        else:
                            failed_count += 1
                if progress_cb is not None:
                    progress_cb(done_count, failed_count, total)

                # ---- 每隔若干批更新一次前文摘要（仅整本书顺序翻译需要）----
                if update_summary:
                    batches_since_summary += len(chunk)
                    if batches_since_summary >= self.cfg.summary_window:
                        try:
                            src_text = " ".join(seg["source"] for b in chunk for seg in b)
                            summary = self._summarize(summary, src_text)
                            self.store.set_summary(book_hash, summary)
                        except Exception:
                            pass  # 摘要失败不影响主流程
                        batches_since_summary = 0

        return done_count, failed_count, cancelled

    # ------------------------------------------------------------------
    # 全文翻译总调度
    # ------------------------------------------------------------------
    def translate_book(
        self,
        book_hash: str,
        cancel_event: threading.Event,
        progress_cb: Callable[[int, int, int], None],
    ) -> dict:
        """
        翻译整本书。支持断点续传：已完成的段落会自动跳过。

        :param cancel_event: 置位后会在当前批次结束后停止
        :param progress_cb: progress_cb(已完成数, 失败数, 总需翻译数)
        :return: {"total", "done", "failed", "cancelled"}
        """
        segments = self.store.get_segments(book_hash)
        done_map = self.store.get_done_map(book_hash)

        # 待翻译 = 有内容 且 尚未完成
        translatable = [s for s in segments if s["source"].strip()]
        pending = [s for s in translatable if s["seg_index"] not in done_map]
        total = len(translatable)
        done_count = total - len(pending)

        if not pending:
            progress_cb(done_count, 0, total)
            return {"total": total, "done": done_count, "failed": 0, "cancelled": False}

        # ---- 术语表（已有就不重复生成）；前文摘要 ----
        glossary = self._ensure_glossary(book_hash, segments)
        summary = self.store.get_summary(book_hash)

        done_count, failed_count, cancelled = self._translate_segments(
            book_hash, pending, glossary, summary, cancel_event, progress_cb,
            done_count, total, update_summary=True,
        )
        return {
            "total": total,
            "done": done_count,
            "failed": failed_count,
            "cancelled": cancelled,
        }

    # ------------------------------------------------------------------
    # 按章翻译（阅读器「对照」模式按需补齐译文）
    # ------------------------------------------------------------------
    def translate_chapter(
        self,
        book_hash: str,
        chapter_index: int,
        cancel_event: Optional[threading.Event] = None,
        progress_cb: Optional[Callable[[int, int, int], None]] = None,
    ) -> dict:
        """
        只翻译某一章里“尚未完成”的段落，供阅读器「对照」模式按需补齐。

        与全文翻译共用术语表 / 分批 / 并发 / 重试逻辑，区别：
          * 只处理这一章（用户在读哪章就翻哪章，省 token）；
          * 不更新前文摘要（摘要服务的是整本书的顺序翻译）；
          * 已完成的段落直接跳过，不重复花钱。

        :return: {"total", "done", "failed", "cancelled"}
        """
        segments = self.store.get_segments(book_hash)
        chapter_segments = [
            s for s in segments
            if s["chapter_index"] == chapter_index and s["source"].strip()
        ]
        total = len(chapter_segments)
        if not chapter_segments:
            return {"total": 0, "done": 0, "failed": 0, "cancelled": False}

        done_map = self.store.get_done_map(book_hash)
        pending = [s for s in chapter_segments if s["seg_index"] not in done_map]
        if not pending:
            return {"total": total, "done": 0, "failed": 0, "cancelled": False}

        glossary = self._ensure_glossary(book_hash, segments)
        summary = self.store.get_summary(book_hash)

        done_count, failed_count, cancelled = self._translate_segments(
            book_hash, pending, glossary, summary, cancel_event, progress_cb,
            0, len(pending), update_summary=False,
        )
        return {
            "total": total,
            "done": done_count,
            "failed": failed_count,
            "cancelled": cancelled,
        }