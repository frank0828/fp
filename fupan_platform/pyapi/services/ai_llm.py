# -*- coding: utf-8 -*-
"""多厂商 OpenAI 兼容大模型调用（DeepSeek / MiniMax / 任意兼容接口）。

配置全部来自项目根 `.env`（key 只留在服务端，绝不下发前端）：

    DEEPSEEK_API_KEY / DEEPSEEK_BASE_URL / DEEPSEEK_MODEL
    MINIMAX_API_KEY  / MINIMAX_BASE_URL  / MINIMAX_MODEL
    OPENAI_API_KEY   / OPENAI_BASE_URL   / OPENAI_MODEL     # 通用兜底 / 其他兼容厂商

扩展任意兼容厂商：在 .env 里写 `LLM_PROVIDERS`（JSON 数组）：

    LLM_PROVIDERS=[{"name":"qwen","label":"通义千问","base_url":"https://dashscope.aliyuncs.com/compatible-mode/v1","api_key_env":"QWEN_API_KEY","model":"qwen-plus"}]

然后用 `QWEN_API_KEY=` 配 key 即可。`base_url` 统一归一化成 `.../chat/completions`。

也可以在门户「运维 → AI 配置」页面直接配置：保存时回写本 .env 并即时生效（不用重启 pyapi），
页面上只显示脱敏后的 key，可一键测试连通性、增删自定义兼容供应商。
"""
import json
import os
import re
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
        "hint": ("在门户「运维 → AI 配置」页面填写供应商 API Key（DeepSeek / MiniMax / 任意 OpenAI 兼容接口），"
                 "保存后立即生效，无需重启 pyapi；也可以直接改 .env。"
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
    raise ValueError("未配置任何 AI 供应商：请到「运维 → AI 配置」页面配置 API Key（或 .env 里填写 DEEPSEEK_API_KEY / MINIMAX_API_KEY 等）")


_CJK_RE = re.compile(r'[\u4e00-\u9fff]')
_LATIN_WORD_RE = re.compile(r"[A-Za-z][A-Za-z'\-]{2,}")


def _strip_think(text):
    """去掉推理模型（MiniMax-M3 / DeepSeek-R1 / Qwen 等）输出的思考块，只保留正式回答。"""
    s = str(text or '')
    s = re.sub(r'(?is)<think(?:ing)?>.*?</think(?:ing)?>', '', s)
    s = re.sub(r'(?is)<think(?:ing)?>.*$', '', s)
    s = re.sub(r'(?is)^.*?</think(?:ing)?>', '', s)
    return s.strip()


def _looks_english(text):
    """粗略判断回答是不是「主要用英文写的」：中文字符极少且英文单词较多。"""
    s = str(text or '')
    cjk = len(_CJK_RE.findall(s))
    words = len(_LATIN_WORD_RE.findall(s))
    return cjk < 10 and words >= 8


def _provider_tuning(spec, model):
    """官方 MiniMax 推理模型兼容参数：M3 关闭思考直接作答；M4/M3.1 降低思考深度。"""
    host = str((spec or {}).get('base_url') or '').lower()
    m = str(model or '').strip().lower()
    if 'minimax' not in host or not m.startswith('minimax-'):
        return {}
    if m == 'minimax-m3':
        return {'thinking': {'type': 'disabled'}}
    if m.startswith('minimax-m4') or m.startswith('minimax-m3.1'):
        return {'reasoning_effort': 'low'}
    return {}


def chat(messages, provider=None, model=None, temperature=0.3, max_tokens=900, timeout=60,
         require_chinese=False):
    """调用 OpenAI 兼容 chat/completions。失败返回 {ok: False, error}，不抛异常。

    require_chinese=True 时：若模型只回英文，会追加中文指令重试一次。
    """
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
    payload.update(_provider_tuning(spec, use_model))
    headers = {
        "Authorization": "Bearer %s" % spec["key"],
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    t0 = time.time()
    tokens = int(max_tokens)
    think_retried = False
    zh_retried = False
    while True:
        payload["max_tokens"] = tokens
        try:
            resp = requests.post(url, json=payload, headers=headers, timeout=timeout)
        except requests.RequestException as e:
            return {"ok": False, "provider": spec["name"],
                    "error": "请求 %s 失败：%s" % (spec["label"], e)}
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
        raw_content = str(msg.get("content") or "")
        reasoning = str(msg.get("reasoning_content") or "")
        text = _strip_think(raw_content)
        if not text:
            # 推理模型把 max_tokens 全花在思考上（content 非空但只有 <think>），或 content 为空只有 reasoning_content；
            # 加大预算重试一次，再不行就明确报错，不把英文思考过程当正式回答返回。
            think_only = (raw_content.strip() != "") or (reasoning.strip() != "")
            if not think_retried and think_only:
                think_retried = True
                # 官方 MiniMax-M3：直接改为关闭 thinking 重试（比堆 max_tokens 更快更省）
                if str(use_model).strip().lower() == 'minimax-m3' and 'thinking' not in payload:
                    payload['thinking'] = {'type': 'disabled'}
                    continue
                if tokens < 8192:
                    tokens = min(max(tokens * 3, 2048), 8192)
                    continue
            if think_only:
                return {"ok": False, "provider": spec["name"],
                        "error": "模型只返回了思考过程，未给出正式回答（请重试；或到「运维 → AI 配置」改用非推理模型）"}
            return {"ok": False, "provider": spec["name"], "error": "模型返回空内容"}
        if require_chinese and _looks_english(text):
            if not zh_retried:
                # 模型忽略了中文要求：把中文指令追到对话末尾再要一次（部分模型对靠后的指令更敏感）。
                zh_retried = True
                payload["messages"] = list(messages) + [{
                    "role": "user",
                    "content": "注意：上一次回答使用了英文。请重新回答，全部内容必须使用简体中文（仅股票代码、数字、英文专有名词可例外），"
                               "禁止输出英文段落，禁止输出 <think> 思考过程或草稿。",
                }]
                continue
            return {"ok": False, "provider": spec["name"],
                    "error": "模型未按要求使用中文回答（连续输出英文），请重试；或在「运维 → AI 配置」换用其他模型"}
        elapsed = round(time.time() - t0, 2)
        return {
            "ok": True,
            "provider": spec["name"],
            "provider_label": spec["label"],
            "model": data.get("model") or use_model,
            "text": text,
            "elapsed": elapsed,
            "usage": data.get("usage") or {},
        }


# ---------- 配置读写（「AI 配置」页面：读脱敏清单 / 回写 .env / 连通性测试） ----------

_ENV_LINE_RE = re.compile(r'^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=(.*)$')


def _builtin_spec(name):
    for nm, label, prefix, default_base, default_model in BUILTIN:
        if nm == name:
            return {'name': nm, 'label': label, 'prefix': prefix,
                    'default_base': default_base, 'default_model': default_model}
    return None


def _env_quote(val):
    """把值转成 .env 里安全的一行写法（普通值原样，必要时加引号防止被解析）。"""
    s = str(val if val is not None else '')
    if s == '':
        return ''
    if not re.search(r"[\s#\'\"`$\\]", s):
        return s
    if "'" not in s:
        return "'" + s + "'"
    if '"' not in s:
        return '"' + s + '"'
    return '"' + s.replace('\\', '\\\\').replace('"', '\\"') + '"'


def _set_env_file(updates=None, remove=None):
    """回写仓库根 .env：保留注释与其它行，已存在则原位替换，不存在追加；remove 里的键整行删除。"""
    updates = updates or {}
    pending_remove = set(remove or ())
    for k in updates:
        pending_remove.discard(k)
    try:
        raw = ENV_PATH.read_text(encoding='utf-8-sig')
    except OSError:
        raw = ''
    eol = '\r\n' if '\r\n' in raw else '\n'
    lines = raw.splitlines()
    out = []
    done = set()
    for line in lines:
        m = _ENV_LINE_RE.match(line)
        k = m.group(1) if m else None
        if k is not None and k in pending_remove:
            continue
        if k is not None and k in updates:
            if k in done:
                continue          # 重复定义只保留最后一次
            out.append('%s=%s' % (k, _env_quote(updates[k])))
            done.add(k)
            continue
        out.append(line)
    missing = [k for k in updates if k not in done]
    if missing:
        if out and out[-1].strip() != '':
            out.append('')
        for k in missing:
            out.append('%s=%s' % (k, _env_quote(updates[k])))
    text = (eol.join(out) + eol) if out else ''
    tmp = ENV_PATH.with_name(ENV_PATH.name + '.tmp')
    try:
        tmp.write_text(text, encoding='utf-8', newline='')
        os.replace(str(tmp), str(ENV_PATH))
    except OSError as e:
        raise ValueError('写入 .env 失败：%s' % e)


def _apply_env(updates=None, remove=None):
    """即时更新当前进程环境变量并强制重读 .env（保存后不用重启 pyapi）。"""
    for k in (remove or ()):
        os.environ.pop(k, None)
    for k, v in (updates or {}).items():
        if str(v).strip():
            os.environ[k] = str(v)
        else:
            os.environ.pop(k, None)
    reload_env(force=True)


def _extra_env_item(it):
    d = {'name': it['name'], 'label': it.get('label') or it['name'],
         'base_url': it.get('base_url') or '', 'model': it.get('model') or '',
         'api_key_env': it.get('key_env') or ''}
    if it.get('key_inline'):
        d['api_key'] = it['key_inline']
    return d


def config():
    """给「AI 配置」页面用的完整供应商清单（只给脱敏 key，绝不返回明文）。"""
    reload_env()
    with _LOCK:
        specs = _specs()
    items = []
    for s in specs:
        b = _builtin_spec(s['name'])
        items.append({
            'name': s['name'],
            'label': s['label'],
            'builtin': b is not None,
            'key_env': s['key_env'],
            'base_url': _normalize_base(s['base_url']),
            'model': s['model'],
            'default_base_url': b['default_base'] if b else '',
            'default_model': b['default_model'] if b else '',
            'configured': bool(s['key']),
            'key_masked': _mask(s['key']) if s['key'] else '',
        })
    return {
        'ok': True,
        'env_path': str(ENV_PATH),
        'env_exists': ENV_PATH.exists(),
        'providers': items,
        'hint': '保存后立即生效（无需重启 pyapi）。API Key 只写入服务器 .env，页面仅显示脱敏值；API Key 输入框留空表示不修改原值。',
    }


def save_config(payload):
    """保存单个供应商配置（action=save）、新增自定义兼容供应商（action=add）或删除（action=delete）。

    返回最新 config()。api_key 留空表示保持原值不变；clear_key=True 清空已保存的 Key。
    """
    p = payload if isinstance(payload, dict) else {}
    action = str(p.get('action') or 'save').strip().lower()
    name = str(p.get('name') or '').strip()
    if not name:
        raise ValueError('缺少供应商标识 name')
    reload_env()

    if action == 'delete':
        extras = _extra_specs()
        target = None
        remain = []
        for it in extras:
            if it['name'] == name and target is None:
                target = it
            else:
                remain.append(it)
        if target is None:
            raise ValueError('只能删除自定义供应商，或供应商标识不存在：%s' % name)
        used = {it['key_env'] for it in remain if it.get('key_env')}
        remove = []
        if target.get('key_env') and target['key_env'] not in used:
            remove.append(target['key_env'])
        updates = {
            'LLM_PROVIDERS': (json.dumps([_extra_env_item(it) for it in remain], ensure_ascii=False)
                              if remain else ''),
        }
        _set_env_file(updates, remove=remove)
        _apply_env(updates, remove=remove)
        return config()

    base_url = str(p.get('base_url') or '').strip()
    model = str(p.get('model') or '').strip()
    label = str(p.get('label') or '').strip()
    api_key_raw = p.get('api_key')
    api_key = '' if api_key_raw is None else str(api_key_raw).strip()
    clear_key = bool(p.get('clear_key'))

    b = _builtin_spec(name)
    if b is not None:
        prefix = b['prefix']
        key_env = '%s_API_KEY' % prefix
        updates = {
            '%s_BASE_URL' % prefix: base_url,
            '%s_MODEL' % prefix: model,
        }
        if clear_key:
            updates[key_env] = ''
        elif api_key:
            updates[key_env] = api_key
        _set_env_file(updates)
        _apply_env(updates)
        return config()

    extras = _extra_specs()
    existing = None
    for it in extras:
        if it['name'] == name:
            existing = it
            break

    if existing is None:
        if action != 'add':
            raise ValueError('未知供应商：%s（新增自定义供应商请用「新增供应商」）' % name)
        if not re.match(r'^[A-Za-z][A-Za-z0-9_-]{0,31}$', name):
            raise ValueError('供应商标识只能由字母、数字、下划线、短横线组成（字母开头，≤32 字符）')
        if any(s['name'] == name for s in _specs()):
            raise ValueError('供应商标识与已有（内置）供应商冲突：%s' % name)
        if not base_url:
            raise ValueError('自定义供应商必须填写 Base URL（如 https://xxx/v1）')
        if not model:
            raise ValueError('自定义供应商必须填写 Model')
        key_env = str(p.get('key_env') or '').strip()
        if not key_env:
            key_env = re.sub(r'[^A-Za-z0-9]+', '_', name).upper() + '_API_KEY'
        if not re.match(r'^[A-Za-z_][A-Za-z0-9_]*$', key_env):
            raise ValueError('Key 环境变量名不合法：%s' % key_env)
        new_item = {
            'name': name, 'label': label or name, 'base_url': base_url,
            'model': model, 'api_key_env': key_env,
        }
        updates = {
            'LLM_PROVIDERS': json.dumps([_extra_env_item(it) for it in extras] + [new_item],
                                        ensure_ascii=False),
        }
        if api_key:
            updates[key_env] = api_key
        _set_env_file(updates)
        _apply_env(updates)
        return config()

    # 更新已有自定义供应商
    new_item = {
        'name': name,
        'label': label or existing.get('label') or name,
        'base_url': base_url or existing.get('base_url') or '',
        'model': model or existing.get('model') or '',
        'api_key_env': existing.get('key_env') or '',
    }
    updates = {
        'LLM_PROVIDERS': json.dumps([new_item if it['name'] == name else _extra_env_item(it)
                                     for it in extras], ensure_ascii=False),
    }
    key_env = existing.get('key_env') or ''
    if key_env:
        if clear_key:
            updates[key_env] = ''
        elif api_key:
            updates[key_env] = api_key
    _set_env_file(updates)
    _apply_env(updates)
    return config()


def test_provider(payload=None):
    """用表单当前值（或已保存配置）发一次极短对话验证连通性。"""
    p = payload if isinstance(payload, dict) else {}
    name = str(p.get('name') or '').strip()
    if not name:
        raise ValueError('缺少供应商标识 name')
    reload_env()
    with _LOCK:
        specs = _specs()
    spec = None
    for s in specs:
        if s['name'] == name:
            spec = dict(s)
            break
    api_key = str(p.get('api_key') or '').strip()
    if spec is None:
        if not api_key:
            raise ValueError('未知供应商：%s' % name)
        spec = {'name': name, 'label': name, 'base_url': '', 'model': '',
                'key_env': '', 'key_inline': '', 'key': ''}
    key = api_key or spec.get('key') or ''
    if not key:
        raise ValueError('供应商 %s 还没有填写 API Key' % (spec.get('label') or name))
    spec['key'] = key
    base_url = str(p.get('base_url') or '').strip() or spec.get('base_url') or ''
    model = str(p.get('model') or '').strip() or spec.get('model') or ''
    url = endpoint(base_url)
    if not url:
        raise ValueError('供应商 %s 缺少 Base URL' % (spec.get('label') or name))
    if not model:
        raise ValueError('供应商 %s 缺少 Model' % (spec.get('label') or name))
    body = {
        'model': model,
        'messages': [
            {'role': 'system', 'content': '你是连通性测试助手，只回答用户要求的字。'},
            {'role': 'user', 'content': '请只回复两个字：正常'},
        ],
        'temperature': 0,
        'max_tokens': 16,
        'stream': False,
    }
    body.update(_provider_tuning({'base_url': base_url}, model))
    headers = {
        'Authorization': 'Bearer %s' % key,
        'Content-Type': 'application/json',
        'Accept': 'application/json',
    }

    def _scrub(s):
        s = str(s or '')
        return s.replace(key, '***') if key else s

    t0 = time.time()
    try:
        resp = requests.post(url, json=body, headers=headers, timeout=25)
    except requests.RequestException as e:
        return {'ok': False, 'provider': name, 'endpoint': url,
                'elapsed': round(time.time() - t0, 2), 'error': '请求失败：%s' % e}
    elapsed = round(time.time() - t0, 2)
    if resp.status_code >= 400:
        return {'ok': False, 'provider': name, 'endpoint': url, 'elapsed': elapsed,
                'error': 'HTTP %d：%s' % (resp.status_code, _scrub(resp.text)[:300])}
    try:
        data = resp.json()
    except ValueError:
        return {'ok': False, 'provider': name, 'endpoint': url, 'elapsed': elapsed,
                'error': '返回不是 JSON：%s' % _scrub(resp.text)[:200]}
    choices = data.get('choices') or []
    if not choices:
        err = data.get('error') or data.get('base_resp') or data
        return {'ok': False, 'provider': name, 'endpoint': url, 'elapsed': elapsed,
                'error': '模型未返回 choices：%s' % _scrub(str(err))[:300]}
    msg = choices[0].get('message') or {}
    text = _strip_think(msg.get('content'))
    if not text:
        text = _strip_think(msg.get('reasoning_content'))
    return {
        'ok': True,
        'provider': name,
        'label': spec.get('label') or name,
        'model': data.get('model') or model,
        'endpoint': url,
        'elapsed': elapsed,
        'text': text[:60],
        'usage': data.get('usage') or {},
    }
