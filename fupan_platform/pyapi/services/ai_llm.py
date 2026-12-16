# -*- coding: utf-8 -*-
"""多厂商 OpenAI 兼容大模型调用（DeepSeek / MiniMax / 任意兼容接口）。

配置全部来自项目根 `.env`（key 只留在服务端，绝不下发前端）：

    DEEPSEEK_API_KEY / DEEPSEEK_BASE_URL / DEEPSEEK_MODEL
    MINIMAX_API_KEY  / MINIMAX_BASE_URL  / MINIMAX_MODEL
    OPENAI_API_KEY   / OPENAI_BASE_URL   / OPENAI_MODEL     # 通用兜底 / 其他兼容厂商

扩展任意兼容厂商：在 .env 里写 `LLM_PROVIDERS`（JSON 数组）：

    LLM_PROVIDERS=[{"name":"qwen","label":"通义千问","base_url":"https://dashscope.aliyuncs.com/compatible-mode/v1","api_key_env":"QWEN_API_KEY","model":"qwen-plus"}]

然后用 `QWEN_API_KEY=` 配 key 即可。`base_url` 统一归一化成 `.../chat/completions`。
"""
import json
import os
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import requests

# services -> pyapi -> fupan_platform -> 仓库根（.env 在仓库根）
ENV_PATH = Path(__file__).resolve().parents[3] / ".env"

# (name, label, 环境变量前缀, 默认 base_url, 默认 model)
BUILTIN = [
    ("deepseek", "DeepSeek", "DEEPSEEK", "https://api.deepseek.com/v1", "deepseek-chat"),
    ("minimax", "MiniMax", "MINIMAX", "https://api.minimaxi.com/v1", "MiniMax-Text-01"),
    ("openai", "OpenAI 兼容", "OPENAI", "", ""),
]

_ENV_SIG = None
_LOCK = threading.Lock()


def _env_mtime():
    try:
        st = os.stat(ENV_PATH)
        return (int(st.st_mtime), st.st_size)
    except OSError:
        return None


def reload_env(force=False):
    """.env 变了就重读（改了 key 不用重启 pyapi）。

    非空值以 .env 为准（方便热改 key）；空占位不覆盖外部进程环境变量
    （例如部署时用系统环境变量注入的 key 不会被 .env 里的空行清掉）。
    """
    global _ENV_SIG
    sig = _env_mtime()
    if not force and sig == _ENV_SIG:
        return
    _ENV_SIG = sig
    if not ENV_PATH.exists():
        return
    try:
        from dotenv import dotenv_values
        vals = dotenv_values(str(ENV_PATH))
    except Exception:
        return
    for k, v in vals.items():
        if v is None:
            continue
        v = str(v)
        if v.strip():
            os.environ[k] = v
        elif k not in os.environ:
            os.environ[k] = ""


def _mask(key):
    k = str(key or "")
    if len(k) <= 8:
        return "***"
    return k[:4] + "..." + k[-4:]


def _normalize_base(base_url):
    """把各家 base_url 归一化成不带 /chat/completions 的根地址。"""
    u = str(base_url or "").strip().rstrip("/")
    if not u:
        return ""
    if u.endswith("/chat/completions"):
        u = u[: -len("/chat/completions")]
    return u


def endpoint(base_url):
    """拼出 chat/completions 终点地址。

    没有路径部分（只有域名）时补 /v1（DeepSeek/MiniMax/多数兼容网关都认）；
    已经有路径（/v1、/compatible-mode/v1 等）就原样用。
    """
    base = _normalize_base(base_url)
    if not base:
        return ""
    parts = urlsplit(base)
    path = (parts.path or "").rstrip("/")
    if not path:
        path = "/v1"
    if not path.endswith("/chat/completions"):
        path = path + "/chat/completions"
    return urlunsplit((parts.scheme, parts.netloc, path, "", ""))


def _extra_specs():
    """解析 .env 里 LLM_PROVIDERS（JSON 数组）。"""
    raw = os.environ.get("LLM_PROVIDERS", "").strip()
    if not raw:
        return []
    try:
        arr = json.loads(raw)
    except Exception:
        return []
    if not isinstance(arr, list):
        return []
    out = []
    for it in arr:
        if not isinstance(it, dict):
            continue
        name = str(it.get("name") or "").strip()
        base = str(it.get("base_url") or "").strip()
        model = str(it.get("model") or "").strip()
        key_env = str(it.get("api_key_env") or "").strip()
        if not (name and base):
            continue
        out.append({
            "name": name,
            "label": str(it.get("label") or name).strip(),
            "base_url": base,
            "model": model,
            "key_env": key_env,
            "key_inline": str(it.get("api_key") or "").strip(),
        })
    return out


def _specs():
    """全部已声明供应商（含未配 key 的）。"""
    specs = []
    seen = set()
    for name, label, prefix, default_base, default_model in BUILTIN:
        key_env = "%s_API_KEY" % prefix
        base = os.environ.get("%s_BASE_URL" % prefix, "").strip() or default_base
        model = os.environ.get("%s_MODEL" % prefix, "").strip() or default_model
        key = os.environ.get(key_env, "").strip()
        specs.append({
            "name": name, "label": label, "base_url": base, "model": model,
            "key_env": key_env, "key_inline": "", "key": key,
        })
        seen.add(name)
    for it in _extra_specs():
        if it["name"] in seen:
            continue
        key = it["key_inline"] or os.environ.get(it["key_env"], "").strip()
        specs.append({
            "name": it["name"], "label": it["label"], "base_url": it["base_url"],
            "model": it["model"], "key_env": it["key_env"], "key_inline": it["key_inline"],
            "key": key,
        })
        seen.add(it["name"])
    return specs


def providers():
    """已配置（有 key）与未配置的供应商清单；不返回 key 明文。"""
    reload_env()
    with _LOCK:
        specs = _specs()
    configured, missing = [], []
    for s in specs:
        item = {
            "name": s["name"],
            "label": s["label"],
            "model": s["model"],
            "base_url": _normalize_base(s["base_url"]),
        }
        if s["key"]:
            item["key_masked"] = _mask(s["key"])
            configured.append(item)
        else:
            missing.append({
                "name": s["name"],
                "label": s["label"],
                "key_env": s["key_env"],
                "model": s["model"],
            })
    return {
        "ok": True,
        "configured": configured,
        "missing": missing,
        "env_path": str(ENV_PATH),
        "hint": ("在 .env 里填写供应商 API Key（如 DEEPSEEK_API_KEY、MINIMAX_API_KEY），"
                 "或用 LLM_PROVIDERS 增加其他 OpenAI 兼容接口；填好后无需重启即可生效。"
                 if not configured else ""),
    }


def _pick(specs, name=None):
    if name:
        for s in specs:
            if s["name"] == name:
                if not s["key"]:
                    raise ValueError("供应商 %s 未配置 API Key（%s）" % (s["label"], s["key_env"]))
                return s
        raise ValueError("未知供应商：%s" % name)
    for s in specs:
        if s["key"]:
            return s
    raise ValueError("未配置任何 AI 供应商：请在 .env 里填写 DEEPSEEK_API_KEY / MINIMAX_API_KEY 等")


def chat(messages, provider=None, model=None, temperature=0.3, max_tokens=900, timeout=60):
    """调用 OpenAI 兼容 chat/completions。失败返回 {ok: False, error}，不抛异常。"""
    if not messages or not isinstance(messages, list):
        return {"ok": False, "error": "messages 不能为空"}
    reload_env()
    try:
        spec = _pick(_specs(), provider)
    except ValueError as e:
        return {"ok": False, "error": str(e), "need_config": True}
    url = endpoint(spec["base_url"])
    if not url:
        return {"ok": False, "error": "供应商 %s 缺少 base_url" % spec["label"]}
    use_model = str(model or spec["model"] or "").strip()
    if not use_model:
        return {"ok": False, "error": "供应商 %s 缺少 model（在 .env 配 %s_MODEL）"
                                      % (spec["label"], spec["name"].upper())}
    payload = {
        "model": use_model,
        "messages": messages,
        "temperature": float(temperature),
        "max_tokens": int(max_tokens),
        "stream": False,
    }
    headers = {
        "Authorization": "Bearer %s" % spec["key"],
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    t0 = time.time()
    try:
        resp = requests.post(url, json=payload, headers=headers, timeout=timeout)
    except requests.RequestException as e:
        return {"ok": False, "provider": spec["name"],
                "error": "请求 %s 失败：%s" % (spec["label"], e)}
    elapsed = round(time.time() - t0, 2)
    if resp.status_code >= 400:
        body = (resp.text or "")[:300].replace(spec["key"], "***")
        return {"ok": False, "provider": spec["name"],
                "error": "%s 返回 HTTP %d：%s" % (spec["label"], resp.status_code, body)}
    try:
        data = resp.json()
    except ValueError:
        return {"ok": False, "provider": spec["name"], "error": "返回不是 JSON"}
    choices = data.get("choices") or []
    if not choices:
        err = (data.get("error") or data.get("base_resp") or data)
        return {"ok": False, "provider": spec["name"],
                "error": "模型未返回 choices：%s" % str(err)[:300]}
    msg = choices[0].get("message") or {}
    text = (msg.get("content") or "").strip()
    if not text:
        text = (msg.get("reasoning_content") or "").strip()
    if not text:
        return {"ok": False, "provider": spec["name"], "error": "模型返回空内容"}
    return {
        "ok": True,
        "provider": spec["name"],
        "provider_label": spec["label"],
        "model": data.get("model") or use_model,
        "text": text,
        "elapsed": elapsed,
        "usage": data.get("usage") or {},
    }
