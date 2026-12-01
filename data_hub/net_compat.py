# -*- coding: utf-8 -*-
"""
网络兼容层：进程级修掉「IPv6 优先解析 + 系统代理」导致的东财接口失败。

实测故障（2026-10-22，本机）：
  · *.push2.eastmoney.com 的 AAAA 记录排在 A 记录前面；TCP 能连上 IPv6，但
    TLS/HTTP 阶段被对端直接关闭（RemoteDisconnected），urllib3 首个地址 TCP 成功
    后不再回退 IPv4，于是请求必失败；
  · 本机 Windows 注册表开着系统代理 127.0.0.1:20809（ProxyEnable=1），requests
    默认 trust_env=True 会走该代理，上游失败被包装成 ProxyError，真正原因被掩盖。
  实测对照：强制 IPv4 + 直连 → 同一接口 HTTP 200（可稳定复现）；百度、同花顺、
  东财 datacenter-web 在代理/直连下均正常，故故障只锁定在这个组合上。

对策（只影响当前进程，不改系统设置、不动 hosts、不改系统代理）：
  1. socket.getaddrinfo 只解析 IPv4，域名无 A 记录时回落原始实现；
  2. requests.Session 不再读取系统/环境代理（requests 语义：None 值即剔除该协议代理）。

开关（环境变量，按需回退原行为）：
  DATA_HUB_FORCE_IPV4=0         关闭 IPv4 强制（默认开启）
  DATA_HUB_USE_SYSTEM_PROXY=1   保留系统代理（默认关闭）

用法：由 data_hub/__init__.py 在包导入时自动 install()，也可显式调用 install(verbose=True)。
"""
from __future__ import annotations

import os
import socket
from typing import Any, Dict

_INSTALLED = False
_ORIG_GETADDRINFO = None
_ORIG_REQUEST = None


def _env_flag(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() not in ("0", "false", "no", "off")


def _ipv4_only(host, port, family=0, type=0, proto=0, flags=0):
    """优先只解析 IPv4；无 A 记录或调用方显式要 IPv6 时回落到原始实现"""
    if family not in (0, socket.AF_UNSPEC, socket.AF_INET):
        return _ORIG_GETADDRINFO(host, port, family, type, proto, flags)
    try:
        infos = _ORIG_GETADDRINFO(host, port, socket.AF_INET, type, proto, flags)
        if infos:
            return infos
    except socket.gaierror:
        pass
    return _ORIG_GETADDRINFO(host, port, family, type, proto, flags)


def install(verbose: bool = False) -> Dict[str, Any]:
    """幂等安装网络补丁；返回当前生效状态"""
    global _INSTALLED, _ORIG_GETADDRINFO, _ORIG_REQUEST
    if _INSTALLED:
        return status()

    force_ipv4 = _env_flag("DATA_HUB_FORCE_IPV4", True)
    keep_proxy = _env_flag("DATA_HUB_USE_SYSTEM_PROXY", False)

    if force_ipv4:
        _ORIG_GETADDRINFO = socket.getaddrinfo
        socket.getaddrinfo = _ipv4_only

    if not keep_proxy:
        try:
            import requests
            _ORIG_REQUEST = requests.sessions.Session.request

            def _request_no_env_proxy(self, method, url, **kwargs):
                # 只改这一处：不信任系统/环境代理，其余参数原样透传
                self.trust_env = False
                return _ORIG_REQUEST(self, method, url, **kwargs)

            requests.sessions.Session.request = _request_no_env_proxy
        except Exception:
            _ORIG_REQUEST = None

    _INSTALLED = True
    st = status()
    if verbose:
        print(f"[net_compat] ipv4_only={st['ipv4_only']} "
              f"system_proxy={'保留' if st['trust_env'] is None or st['trust_env'] else '已跳过'}")
    return st


def status() -> Dict[str, Any]:
    """当前补丁状态（不触发安装）"""
    try:
        import requests
        trust_env = requests.sessions.Session.trust_env
        request_patched = requests.sessions.Session.request is _ORIG_REQUEST and _ORIG_REQUEST is not None
    except Exception:
        trust_env = None
        request_patched = False
    return {
        "ipv4_only": socket.getaddrinfo is _ipv4_only,
        "request_patched": request_patched,
        "trust_env": trust_env,
    }
