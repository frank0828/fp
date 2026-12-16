# -*- coding: utf-8 -*-
"""自动选股 · 邮件通知（SMTP）。

每日更新最后一环（自动选股）完成后，由 daily_update.py 调用 send_report()
把结果发到配置的邮箱；也可以在「每日更新」页面配置 SMTP、发送测试邮件、
或手动发送最新一份选股结果。

配置只写仓库根 `.env`（页面不展示密码明文）：
    MAIL_ENABLED=0 / 1
    SMTP_HOST=smtp.qq.com
    SMTP_PORT=465
    SMTP_SECURITY=auto|ssl|starttls|none
    SMTP_USER=xxx@qq.com
    SMTP_PASSWORD=授权码（QQ/163 邮箱填授权码，不是登录密码）
    SMTP_FROM=发件人（留空默认同 SMTP_USER）
    SMTP_TO=收件人（多个用逗号分隔）
"""
import html
import json
import os
import re
import smtplib
import ssl
import time
from datetime import datetime
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from pathlib import Path

from dotenv import dotenv_values

from . import ai_llm

ENV_PATH = Path(__file__).resolve().parents[3] / ".env"
PLATFORM_DIR = Path(__file__).resolve().parents[2]
RESULTS_DIR = PLATFORM_DIR / "autosel_results"

STATUS_CN = {
    "ok": "正常出单",
    "no_candidate": "无符合条件标的（合法结果）",
    "degraded": "降级输出（只给观察池）",
    "aborted": "数据异常中止",
    "skipped": "非交易日跳过",
    "error": "执行失败",
}
CONF_CN = {"high": "高", "medium": "中", "low": "低"}
GRADE_CN = {"A": "A级", "B": "B级", "C": "C级", "O": "观察"}
SECURITY_CHOICES = ("auto", "ssl", "starttls", "none")
_ENV_KEYS = (
    "MAIL_ENABLED", "SMTP_HOST", "SMTP_PORT", "SMTP_SECURITY",
    "SMTP_USER", "SMTP_PASSWORD", "SMTP_FROM", "SMTP_TO",
)
_EMAIL_RE = re.compile(r"^[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+$")


# ---------- 配置读取 ----------

def _raw_env():
    try:
        return dotenv_values(str(ENV_PATH)) or {}
    except Exception:  # noqa: BLE001
        return {}


def _env_val(raw, key, default=""):
    """非空 .env 值优先；空占位回退进程环境变量，都没有则用默认值。"""
    v = raw.get(key)
    if v is not None and str(v).strip() != "":
        return str(v).strip()
    v2 = os.environ.get(key)
    if v2 is not None and str(v2).strip() != "":
        return str(v2).strip()
    return default


def _bool(v):
    if isinstance(v, bool):
        return v
    return str(v or "").strip().lower() in ("1", "true", "yes", "on")


def _mask(secret):
    s = str(secret or "")
    if not s:
        return ""
    if len(s) <= 8:
        return "***"
    return s[:2] + "..." + s[-2:]


def _parse_recipients(value, strict=False):
    if isinstance(value, (list, tuple)):
        raw = ",".join(str(x) for x in value)
    else:
        raw = str(value or "")
    items = [x.strip() for x in re.split(r"[,;\s]+", raw) if x.strip()]
    out, seen = [], set()
    for addr in items:
        if addr in seen:
            continue
        if strict and not _EMAIL_RE.match(addr):
            raise ValueError("邮箱地址格式不正确：%s" % addr)
        seen.add(addr)
        out.append(addr)
    return out


def _settings(raw=None):
    raw = _raw_env() if raw is None else raw
    port_txt = _env_val(raw, "SMTP_PORT", "465")
    try:
        port = int(port_txt)
    except (TypeError, ValueError):
        port = 465
    if not 1 <= port <= 65535:
        port = 465
    security = _env_val(raw, "SMTP_SECURITY", "auto").lower()
    if security not in SECURITY_CHOICES:
        security = "auto"
    username = _env_val(raw, "SMTP_USER", "")
    password = _env_val(raw, "SMTP_PASSWORD", "")
    from_raw = _env_val(raw, "SMTP_FROM", "")
    to = _parse_recipients(_env_val(raw, "SMTP_TO", ""))
    return {
        "enabled": _bool(_env_val(raw, "MAIL_ENABLED", "0")),
        "host": _env_val(raw, "SMTP_HOST", ""),
        "port": port,
        "security": security,
        "username": username,
        "password": password,
        "mail_from": from_raw,
        "from_addr": from_raw or username,
        "to": to,
    }


def _effective_settings(payload=None):
    """表单当前值覆盖已保存配置；密码留空沿用已保存值。"""
    s = _settings()
    p = payload if isinstance(payload, dict) else {}
    if "host" in p:
        s["host"] = str(p.get("host") or "").strip()
    if "port" in p and str(p.get("port") or "").strip() != "":
        try:
            port = int(str(p.get("port")).strip())
        except (TypeError, ValueError):
            raise ValueError("SMTP 端口必须是整数")
        if not 1 <= port <= 65535:
            raise ValueError("SMTP 端口必须在 1~65535 之间")
        s["port"] = port
    if "security" in p:
        sec = str(p.get("security") or "auto").strip().lower()
        if sec not in SECURITY_CHOICES:
            raise ValueError("加密方式只支持 auto / ssl / starttls / none")
        s["security"] = sec
    if "username" in p:
        s["username"] = str(p.get("username") or "").strip()
    if "from" in p:
        s["mail_from"] = str(p.get("from") or "").strip()
    if "to" in p:
        s["to"] = _parse_recipients(p.get("to"), strict=True)
    if p.get("clear_password"):
        s["password"] = ""
    elif str(p.get("password") or "").strip():
        s["password"] = str(p.get("password")).strip()
    s["from_addr"] = s["mail_from"] or s["username"]
    return s


def _validate_ready(s):
    if not s.get("host"):
        raise ValueError("请填写 SMTP 服务器地址（如 smtp.qq.com）")
    host = str(s["host"])
    if re.search(r"\s", host) or "://" in host:
        raise ValueError("SMTP 服务器地址只填主机名（如 smtp.qq.com），不要带空格或协议前缀")
    port = s.get("port")
    if not isinstance(port, int) or not 1 <= port <= 65535:
        raise ValueError("SMTP 端口必须在 1~65535 之间")
    recipients = s.get("to") or []
    if not recipients:
        raise ValueError("请填写收件人邮箱（多个用逗号分隔）")
    for addr in recipients:
        if not _EMAIL_RE.match(addr):
            raise ValueError("收件人邮箱格式不正确：%s" % addr)
    from_addr = s.get("from_addr") or ""
    if not from_addr:
        raise ValueError("请填写发件人邮箱（或 SMTP 用户名）")
    if not _EMAIL_RE.match(from_addr):
        raise ValueError("发件人邮箱格式不正确：%s" % from_addr)
    if s.get("username") and not s.get("password"):
        raise ValueError("已填写 SMTP 用户名，请填写密码/授权码（QQ/163 邮箱用授权码）")
    if s.get("password") and not s.get("username"):
        raise ValueError("已填写 SMTP 密码/授权码，请同时填写 SMTP 用户名")


def config():
    """「每日更新」页面邮件配置（密码只返回脱敏值，绝不返回明文）。"""
    s = _settings()
    ready = True
    ready_error = ""
    try:
        _validate_ready(s)
    except ValueError as exc:
        ready = False
        ready_error = str(exc)
    return {
        "ok": True,
        "enabled": s["enabled"],
        "host": s["host"],
        "port": s["port"],
        "security": s["security"],
        "username": s["username"],
        "password_set": bool(s["password"]),
        "password_masked": _mask(s["password"]),
        "from": s["from_addr"],
        "to": ", ".join(s["to"]),
        "configured": ready,
        "ready_error": ready_error,
        "env_path": str(ENV_PATH),
        "hint": "密码只写入服务器 .env，页面仅显示脱敏值；密码输入框留空表示不修改原值。"
                "保存后立即生效，下一次每日更新完成会自动发送；可先点「测试发送」验证 SMTP 配置。",
    }


def save_config(payload):
    p = payload if isinstance(payload, dict) else {}
    cur = _settings()
    if "enabled" in p:
        enabled = _bool(p.get("enabled"))
    else:
        enabled = cur["enabled"]
    host = str(p.get("host", cur["host"]) or "").strip()
    if host and (re.search(r"\s", host) or "://" in host):
        raise ValueError("SMTP 服务器地址只填主机名（如 smtp.qq.com），不要带空格或协议前缀")
    port_raw = p.get("port", cur["port"])
    try:
        port = int(str(port_raw).strip())
    except (TypeError, ValueError):
        raise ValueError("SMTP 端口必须是整数")
    if not 1 <= port <= 65535:
        raise ValueError("SMTP 端口必须在 1~65535 之间")
    security = str(p.get("security", cur["security"]) or "auto").strip().lower()
    if security not in SECURITY_CHOICES:
        raise ValueError("加密方式只支持 auto / ssl / starttls / none")
    username = str(p.get("username", cur["username"]) or "").strip()
    from_raw = str(p.get("from", cur["mail_from"]) or "").strip()
    if from_raw and not _EMAIL_RE.match(from_raw):
        raise ValueError("发件人邮箱格式不正确：%s" % from_raw)
    to_value = p.get("to", p.get("to_raw", ", ".join(cur["to"])))
    recipients = _parse_recipients(to_value, strict=True)
    password = cur["password"]
    if p.get("clear_password"):
        password = ""
    elif str(p.get("password") or "").strip():
        password = str(p.get("password")).strip()
    if enabled:
        if not host:
            raise ValueError("启用邮件通知前必须填写 SMTP 服务器地址")
        if not recipients:
            raise ValueError("启用邮件通知前必须填写收件人邮箱")
        if not (from_raw or username):
            raise ValueError("启用邮件通知前必须填写发件人邮箱（或 SMTP 用户名）")
        if username and not password:
            raise ValueError("启用邮件通知前必须填写 SMTP 密码/授权码")
    updates = {
        "MAIL_ENABLED": "1" if enabled else "0",
        "SMTP_HOST": host,
        "SMTP_PORT": str(port),
        "SMTP_SECURITY": security,
        "SMTP_USER": username,
        "SMTP_PASSWORD": password,
        "SMTP_FROM": from_raw,
        "SMTP_TO": ", ".join(recipients),
    }
    ai_llm._set_env_file(updates)
    ai_llm._apply_env(updates)
    return config()


# ---------- 邮件内容 ----------

def _fmt_num(v, digits=2):
    if v is None:
        return "—"
    try:
        return ("%." + str(digits) + "f") % float(v)
    except (TypeError, ValueError):
        return str(v)


def _fmt_pct(v):
    if v is None:
        return "—"
    try:
        x = float(v)
    except (TypeError, ValueError):
        return str(v)
    return ("+" if x > 0 else "") + ("%.2f%%" % x)


def _preset_label(item):
    names = [str(x) for x in (item.get("preset_hits") or [])]
    has_main = any("主信号" in x for x in names)
    has_five = any("五项共振" in x for x in names)
    if has_main and has_five:
        return "双公式"
    if has_main:
        return "主信号"
    if has_five:
        return "五项共振"
    return "—"


def _confidence_cn(value):
    return CONF_CN.get(str(value or "").lower(), str(value or "—"))


def _subject_for(result):
    date_str = str(result.get("trade_date") or "未知交易日")
    status = str(result.get("status") or "error")
    status_cn = result.get("status_text") or STATUS_CN.get(status, status)
    picks = result.get("picks") or []
    watch = result.get("watch") or []
    if status == "ok":
        return "【复盘平台】自动选股 %s · %s · 推荐 %d 只" % (date_str, status_cn, len(picks))
    if status in ("error", "aborted"):
        return "【复盘平台】自动选股 %s · %s" % (date_str, status_cn)
    return "【复盘平台】自动选股 %s · %s · 推荐 %d 只 / 观察 %d 只" % (
        date_str, status_cn, len(picks), len(watch))


def _plain_text(result):
    date_str = str(result.get("trade_date") or "未知交易日")
    status = str(result.get("status") or "error")
    status_cn = result.get("status_text") or STATUS_CN.get(status, status)
    state = result.get("state") or {}
    picks = result.get("picks") or []
    watch = result.get("watch") or []
    reason = result.get("reason") or result.get("error") or ""
    lines = [
        "复盘平台 · 自动选股结果",
        "交易日：%s" % date_str,
        "输出状态：%s" % status_cn,
        "情绪温度：%s 分（%s · 置信度 %s）" % (
            _fmt_num(state.get("score"), 1), state.get("state_cn") or "—",
            _confidence_cn(state.get("confidence"))),
        "推荐 / 观察：%d 只 / %d 只" % (len(picks), len(watch)),
    ]
    if reason:
        lines.append("原因：%s" % reason)
    lines.append("")
    if picks:
        lines.append("【推荐名单】")
        for i, item in enumerate(picks, 1):
            lines.append("%d. %s %s %s 总分%s 收盘%s 涨跌%s 主板块%s 公式%s 预设%s" % (
                i, item.get("code") or "", item.get("name") or "",
                GRADE_CN.get(item.get("grade"), item.get("grade") or ""),
                _fmt_num(item.get("score"), 1), _fmt_num(item.get("close")),
                _fmt_pct(item.get("pct_chg")), item.get("sector") or "—",
                "/".join(item.get("formulas") or []) or "—", _preset_label(item)))
            if item.get("invalidate_if"):
                lines.append("   失效条件：%s" % item.get("invalidate_if"))
    else:
        lines.append("【推荐名单】今日不输出可交易名单")
    if watch:
        lines.append("")
        lines.append("【观察池】（%d 只）" % len(watch))
        for i, item in enumerate(watch, 1):
            lines.append("%d. %s %s 总分%s 收盘%s 涨跌%s 主板块%s" % (
                i, item.get("code") or "", item.get("name") or "",
                _fmt_num(item.get("score"), 1), _fmt_num(item.get("close")),
                _fmt_pct(item.get("pct_chg")), item.get("sector") or "—"))
    lines.append("")
    lines.append("完整 HTML 报告与 CSV 名单见附件（由复盘平台每日更新自动发送）。")
    return "\n".join(lines)


def _html_table(items, with_invalidate=False):
    if not items:
        return ""
    th = ("padding:6px 8px;border-bottom:2px solid #d9d9d9;text-align:left;"
          "font-weight:600;color:#555;font-size:12px;white-space:nowrap")
    td = ("padding:5px 8px;border-bottom:1px solid #eee;font-size:12px;"
          "vertical-align:top")
    cols = ["级别", "代码", "名称", "总分", "收盘", "涨跌", "主板块", "命中公式", "预设"]
    if with_invalidate:
        cols.append("失效条件")
    parts = ['<table style="width:100%;border-collapse:collapse;font-family:inherit">',
             "<tr>"]
    for c in cols:
        parts.append('<th style="%s">%s</th>' % (th, html.escape(c)))
    parts.append("</tr>")
    grade_color = {"A": "#1a7f37", "B": "#0969da", "C": "#57606a", "O": "#9a6700"}
    for item in items:
        grade = str(item.get("grade") or "")
        pct = item.get("pct_chg")
        try:
            pct_color = "#d1242f" if float(pct) >= 0 else "#1a7f37"
        except (TypeError, ValueError):
            pct_color = "#333"
        cells = [
            '<span style="color:%s;font-weight:600">%s</span>' % (
                grade_color.get(grade, "#333"), html.escape(GRADE_CN.get(grade, grade))),
            html.escape(str(item.get("code") or "")),
            html.escape(str(item.get("name") or "")),
            html.escape(_fmt_num(item.get("score"), 1)),
            html.escape(_fmt_num(item.get("close"))),
            '<span style="color:%s">%s</span>' % (pct_color, html.escape(_fmt_pct(pct))),
            html.escape(str(item.get("sector") or "—")),
            html.escape("/".join(str(x) for x in (item.get("formulas") or [])) or "—"),
            html.escape(_preset_label(item)),
        ]
        if with_invalidate:
            cells.append(html.escape(str(item.get("invalidate_if") or "—")))
        parts.append("<tr>")
        for cell in cells:
            parts.append('<td style="%s">%s</td>' % (td, cell))
        parts.append("</tr>")
    parts.append("</table>")
    return "".join(parts)


def _html_body(result):
    date_str = str(result.get("trade_date") or "未知交易日")
    status = str(result.get("status") or "error")
    status_cn = result.get("status_text") or STATUS_CN.get(status, status)
    state = result.get("state") or {}
    picks = result.get("picks") or []
    watch = result.get("watch") or []
    reason = result.get("reason") or result.get("error") or ""
    resonance = result.get("preset_resonance") or {}
    conf = _confidence_cn(state.get("confidence"))
    status_color = {"ok": "#1a7f37", "no_candidate": "#57606a",
                    "degraded": "#9a6700", "aborted": "#d1242f",
                    "skipped": "#57606a", "error": "#d1242f"}.get(status, "#333")
    kvs = [
        ("交易日", date_str),
        ("输出状态", '<span style="color:%s;font-weight:600">%s</span>' % (
            status_color, html.escape(str(status_cn)))),
        ("情绪温度", "%s 分（%s · 置信度 %s）" % (
            html.escape(_fmt_num(state.get("score"), 1)),
            html.escape(str(state.get("state_cn") or "—")), html.escape(conf))),
        ("推荐 / 观察", "%d 只 / %d 只" % (len(picks), len(watch))),
    ]
    if resonance:
        kvs.append(("公式共振", "双公式 %s 只 · 仅主信号 %s 只 · 仅五项共振 %s 只" % (
            resonance.get("both", 0), resonance.get("main", 0), resonance.get("five", 0))))
    if reason:
        kvs.append(("原因", html.escape(str(reason))))
    parts = [
        '<div style="max-width:940px;margin:0 auto;font-family:-apple-system,'
        "'Segoe UI','Microsoft YaHei',Arial,sans-serif;font-size:14px;color:#222;line-height:1.6\">",
        '<h2 style="margin:0 0 4px;font-size:19px;color:#111">复盘平台 · 自动选股结果</h2>',
        '<div style="color:#777;font-size:12px;margin-bottom:14px">交易日 %s · 生成时间 %s</div>'
        % (html.escape(date_str), html.escape(str(result.get("generated_at") or "—"))),
    ]
    parts.append('<table style="width:100%;border-collapse:collapse;margin-bottom:16px;'
                 'background:#f7f8fa;border:1px solid #e5e7eb;border-radius:8px">')
    for k, v in kvs:
        parts.append('<tr><td style="width:110px;padding:7px 12px;color:#666;font-size:12px;'
                     'border-bottom:1px solid #eceef1;white-space:nowrap">%s</td>'
                     '<td style="padding:7px 12px;border-bottom:1px solid #eceef1">%s</td></tr>'
                     % (html.escape(k), v))
    parts.append("</table>")
    parts.append('<h3 style="margin:16px 0 8px;font-size:15px;color:#111">推荐名单（%d 只）</h3>' % len(picks))
    if picks:
        parts.append(_html_table(picks, with_invalidate=True))
    else:
        parts.append('<div style="padding:10px 12px;background:#fff7e6;border:1px solid #ffd591;'
                     'border-radius:6px;color:#8c5a00;font-size:13px">今日不输出可交易名单'
                     '%s</div>' % (("；原因：%s" % html.escape(str(reason))) if reason else ""))
    if watch:
        parts.append('<h3 style="margin:18px 0 8px;font-size:15px;color:#111">观察池（%d 只）</h3>' % len(watch))
        parts.append(_html_table(watch, with_invalidate=False))
    parts.append('<div style="margin-top:18px;color:#888;font-size:11px;line-height:1.7">'
                 '完整 HTML 报告与 CSV 名单见附件。本邮件由复盘平台每日更新自动发送，请勿回复。</div>')
    parts.append("</div>")
    return "".join(parts)


def _attachments_for(result):
    """读取落盘报告与 CSV 作为附件；不存在就跳过。"""
    paths = result.get("paths") if isinstance(result.get("paths"), dict) else {}
    date_str = str(result.get("trade_date") or datetime.now().strftime("%Y-%m-%d"))
    safe_date = re.sub(r"[^0-9A-Za-z_-]", "", date_str) or "result"
    cands = []
    html_path = paths.get("latest_html") or paths.get("day_html") or str(RESULTS_DIR / "latest.html")
    csv_path = paths.get("day_csv") or str(RESULTS_DIR / "history" / ("%s.csv" % date_str))
    if html_path and os.path.exists(html_path):
        cands.append((html_path, "autosel_%s.html" % safe_date, "text", "html"))
    if csv_path and os.path.exists(csv_path):
        cands.append((csv_path, "autosel_%s.csv" % safe_date, "text", "csv"))
    out = []
    for path, filename, maintype, subtype in cands:
        try:
            if os.path.getsize(path) > 5 * 1024 * 1024:
                continue
            with open(path, "rb") as f:
                out.append((filename, maintype, subtype, f.read()))
        except OSError:
            continue
    return out


def _build_message(settings, subject, text, html_body, attachments=None):
    msg = EmailMessage()
    msg["From"] = settings["from_addr"]
    msg["To"] = ", ".join(settings["to"])
    msg["Subject"] = subject
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid()
    msg.set_content(text, subtype="plain", charset="utf-8")
    msg.add_alternative(html_body, subtype="html", charset="utf-8")
    for filename, maintype, subtype, data in attachments or []:
        msg.add_attachment(data, maintype=maintype, subtype=subtype, filename=filename)
    return msg


def _security_mode(settings):
    sec = str(settings.get("security") or "auto").lower()
    if sec == "auto":
        if int(settings.get("port") or 465) == 465:
            return "ssl"
        if int(settings.get("port") or 465) == 587:
            return "starttls"
        return "none"
    return sec


def _smtp_send(settings, msg):
    host = settings["host"]
    port = int(settings["port"])
    mode = _security_mode(settings)
    password = settings.get("password") or ""
    ctx = ssl.create_default_context()
    server = None
    try:
        if mode == "ssl":
            server = smtplib.SMTP_SSL(host, port, timeout=25, context=ctx)
            server.ehlo()
        else:
            server = smtplib.SMTP(host, port, timeout=25)
            server.ehlo()
            if mode == "starttls":
                server.starttls(context=ctx)
                server.ehlo()
        if settings.get("username"):
            server.login(settings["username"], password)
        server.send_message(msg, from_addr=settings["from_addr"], to_addrs=list(settings["to"]))
    finally:
        if server is not None:
            try:
                server.quit()
            except Exception:  # noqa: BLE001
                try:
                    server.close()
                except Exception:  # noqa: BLE001
                    pass


def _scrub(text, password):
    s = str(text or "")
    if password:
        s = s.replace(password, "***")
    return s


def _deliver(settings, subject, text, html_body, attachments=None):
    t0 = time.time()
    msg = _build_message(settings, subject, text, html_body, attachments=attachments)
    password = settings.get("password") or ""
    try:
        _smtp_send(settings, msg)
    except smtplib.SMTPAuthenticationError as exc:
        return {
            "ok": False,
            "to": list(settings["to"]),
            "subject": subject,
            "elapsed": round(time.time() - t0, 2),
            "error": "SMTP 登录失败（用户名或密码/授权码不正确；QQ/163 邮箱需填授权码而非登录密码）：%s"
                     % _scrub(exc, password),
        }
    except (smtplib.SMTPException, OSError, ssl.SSLError) as exc:
        return {
            "ok": False,
            "to": list(settings["to"]),
            "subject": subject,
            "elapsed": round(time.time() - t0, 2),
            "error": "邮件发送失败：%s" % _scrub(exc, password),
        }
    return {
        "ok": True,
        "to": list(settings["to"]),
        "subject": subject,
        "elapsed": round(time.time() - t0, 2),
        "message": "邮件已发送至：%s" % ", ".join(settings["to"]),
    }


# ---------- 对外入口 ----------

def send_report(result, force=False, settings_override=None):
    """发送一份自动选股结果。每日更新调用（force=False 时遵守 MAIL_ENABLED）。"""
    s = _settings() if settings_override is None else settings_override
    if not force and not s.get("enabled"):
        return {"ok": False, "skipped": True, "reason": "邮件通知未启用（MAIL_ENABLED=0）"}
    try:
        _validate_ready(s)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    if not isinstance(result, dict):
        return {"ok": False, "error": "没有可发送的自动选股结果"}
    subject = _subject_for(result)
    text = _plain_text(result)
    html_body = _html_body(result)
    attachments = _attachments_for(result)
    return _deliver(s, subject, text, html_body, attachments=attachments)


def _load_latest():
    path = RESULTS_DIR / "latest.json"
    if not path.exists():
        raise FileNotFoundError("还没有自动选股结果：跑一次每日更新，或 python -m autosel")
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as exc:
        raise ValueError("读取最新自动选股结果失败：%s" % exc)
    return data


def send_test(payload=None):
    """用表单当前值（或已保存配置）发一封测试邮件。"""
    s = _effective_settings(payload)
    _validate_ready(s)
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    subject = "【复盘平台】SMTP 邮件测试"
    text = (
        "这是一封来自复盘平台的测试邮件。\n"
        "如果你收到本邮件，说明 SMTP 配置可用，每日更新完成后会自动收到自动选股结果。\n"
        "发送时间：%s\nSMTP 服务器：%s:%s（%s）\n" % (now, s["host"], s["port"], s["security"])
    )
    html_body = (
        '<div style="font-family:-apple-system,\'Segoe UI\',\'Microsoft YaHei\',Arial,sans-serif;'
        'font-size:14px;color:#222;line-height:1.8">'
        '<h2 style="margin:0 0 10px;font-size:17px">复盘平台 · SMTP 邮件测试</h2>'
        '<p>如果你收到本邮件，说明 SMTP 配置可用，每日更新完成后会自动收到自动选股结果。</p>'
        '<p style="color:#666;font-size:12px">发送时间：%s<br>SMTP 服务器：%s:%s（%s）</p>'
        "</div>" % (html.escape(now), html.escape(str(s["host"])),
                    html.escape(str(s["port"])), html.escape(str(s["security"])))
    )
    return _deliver(s, subject, text, html_body)


def send_latest():
    """手动发送最新一份自动选股结果（忽略 MAIL_ENABLED 开关）。"""
    result = _load_latest()
    s = _settings()
    _validate_ready(s)
    out = send_report(result, force=True, settings_override=s)
    out["trade_date"] = result.get("trade_date")
    return out
