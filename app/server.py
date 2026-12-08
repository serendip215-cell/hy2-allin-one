#!/usr/bin/env python3
from __future__ import annotations

import base64
import csv
import hashlib
import hmac
import ipaddress
import json
import math
import os
import re
import secrets
import shutil
import socket
import struct
import subprocess
import sys
import tarfile
import threading
import time
import uuid
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import tempfile
from typing import Any, Optional

for _cand in (
    str(Path(__file__).resolve().parent) if "__file__" in globals() else "",
    "/usr/local/lib/hy2-aio",
    str(Path.cwd() / "app"),
):
    if _cand and _cand not in sys.path and (Path(_cand) / "common.py").is_file():
        sys.path.insert(0, _cand)

from common import (
    atomic_bytes,
    atomic_json,
    client_insecure,
    counter_delta,
    country_code_to_flag,
    format_host_port,
    normalize_ip,
    obfs_enabled,
    port_hop_enabled,
    port_hop_interval,
    port_hop_ports,
    public_base_url,
    read_env_file,
    reality_dest,
    reality_server_name,
    secondary_ipv6,
    server_public_ips,
    subscription_sni,
    user_is_disabled,
    xray_port,
)

try:
    import fcntl
except ImportError:  # pragma: no cover - production is Linux; keeps local Windows checks usable.
    fcntl = None

ENV_FILE = Path("/etc/hy2-aio/config.env")
USERS_FILE = Path("/etc/hy2-aio/users.json")
USER_MUTATION_LOCK = Path("/etc/hy2-aio/.users.lock")
RELAYS_FILE = Path("/etc/hy2-aio/relays.json")
MODE_FILE = Path("/etc/hy2-aio/client-mode.json")
HYSTERIA_CONFIG = Path("/etc/hysteria/config.yaml")
STATE_DIR = Path("/var/lib/hy2-aio")
STATE_FILE = STATE_DIR / "state.json"
SUB_CLIENTS_FILE = STATE_DIR / "sub-clients.json"
NOTIFY_FILE = STATE_DIR / "notify.json"
APPLY_ERROR_FILE = STATE_DIR / "apply-error.txt"
BACKUP_DIR = STATE_DIR / "backups"
# Single-file installer assets are stored outside the code directory so they
# survive panel upgrades. /var/lib/hy2-aio is writable by hy2-aio.service.
RELAY_ASSETS_DIR = Path(os.environ.get("RELAY_ASSETS_DIR", str(STATE_DIR / "relay")))
RELAY_ASSET_FILES = {
    "windows": "home-relay-windows-amd64.exe",
    "linux": "home-relay-linux-amd64",
    "linux-arm64": "home-relay-linux-arm64",
}
RELAY_EMBED_HEADER = b"HOMERELAY-CFG-V1"
RELAY_EMBED_FOOTER = b"EOF-HOMERELAY-CFG"
RELAY_DOWNLOAD_TTL = 15 * 60
BACKUP_ROOT = Path("/")
BACKUP_REQUIRED_MEMBERS = (
    "etc/hy2-aio/config.env",
    "etc/hy2-aio/users.json",
    "etc/hy2-aio/client-mode.json",
    "etc/hy2-aio/xray.json",
    "etc/hysteria/config.yaml",
    "etc/hysteria/server.crt",
    "etc/hysteria/server.key",
    "etc/caddy/Caddyfile",
    "usr/local/lib/hy2-aio/server.py",
    "usr/local/lib/hy2-aio/rebuild_config.py",
    "usr/local/lib/hy2-aio/rebuild_xray.py",
)
BACKUP_OPTIONAL = (
    "etc/caddy/hy2-aio.caddy",
    "etc/hy2-aio/hy2.off",
    "etc/hy2-aio/xray.off",
    "etc/systemd/system/hysteria-server.service.d/hy2-switch.conf",
    "usr/local/lib/hy2-aio/activity.py",
    "usr/local/lib/hy2-aio/backup_ops.py",
    "usr/local/lib/hy2-aio/common.py",
    "usr/local/lib/hy2-aio/subscription.py",
    "usr/local/lib/hy2-aio/hysteria-control.sh",
    "usr/local/lib/hy2-aio/xray-control.sh",
    "usr/local/lib/hy2-aio/xray-prestart.sh",
    "var/lib/hy2-aio/state.json",
    "var/www/hy2-aio/history.csv",
    "var/www/hy2-aio/users.csv",
)
REBUILD_FILE = Path("/usr/local/lib/hy2-aio/rebuild_config.py")
XRAY_REBUILD_FILE = Path("/usr/local/lib/hy2-aio/rebuild_xray.py")
XRAY_CONFIG = Path("/etc/hy2-aio/xray.json")
HY2_OFF_FILE = Path("/etc/hy2-aio/hy2.off")
XRAY_OFF_FILE = Path("/etc/hy2-aio/xray.off")
HYSTERIA_CMD_FILE = Path("/run/hy2-aio/hysteria-cmd")
HYSTERIA_RELOAD_FLAG = Path("/run/hy2-aio/reload-hysteria")
PORT_RESULT_FILE = Path("/run/hy2-aio/port-result")
XRAY_CMD_FILE = Path("/run/hy2-aio/xray-cmd")
XRAY_RELOAD_FLAG = Path("/run/hy2-aio/reload-xray")
WEB_DIR = Path("/var/www/hy2-aio")
DOWNLOAD_DIR = WEB_DIR / "downloads"
RULES_DIR = WEB_DIR / "rules"
DATA_FILE = WEB_DIR / "data.json"
USERS_CSV = WEB_DIR / "users.csv"
HISTORY_CSV = WEB_DIR / "history.csv"
BACKEND_HOST = "127.0.0.1"
BACKEND_PORT = 18081
LISTEN = (BACKEND_HOST, BACKEND_PORT)
LOCK = threading.RLock()
BACKUP_LOCK = threading.Lock()
RULES_LOCK = threading.Lock()
RULES_REFRESH_INTERVAL = 86400.0
LAST_RULES_SYNC = 0.0
BACKUP_VALIDATED: dict[Path, tuple[int, int]] = {}
LAST_BACKUP_ERROR: Optional[str] = None
BACKUP_RETRY_AFTER = 0.0


def load_env() -> dict[str, str]:
    return read_env_file(ENV_FILE)


def load_users() -> dict[str, dict[str, str]]:
    data = json.loads(USERS_FILE.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise RuntimeError("users.json 格式错误")
    return data


def has_enabled_users(users: Optional[dict[str, Any]] = None) -> bool:
    if users is None:
        users = load_users()
    for info in users.values():
        if isinstance(info, dict) and not user_is_disabled(info):
            return True
    return False


def hy2_is_off() -> bool:
    return HY2_OFF_FILE.exists()


def set_hy2_off() -> None:
    HY2_OFF_FILE.write_text("1\n", encoding="utf-8")
    try:
        os.chmod(HY2_OFF_FILE, 0o640)
    except OSError:
        pass


def set_hy2_on() -> None:
    try:
        HY2_OFF_FILE.unlink()
    except FileNotFoundError:
        pass
    except OSError:
        pass


def xray_is_off() -> bool:
    return XRAY_OFF_FILE.exists()


def set_xray_off() -> None:
    XRAY_OFF_FILE.write_text("1\n", encoding="utf-8")
    try:
        os.chmod(XRAY_OFF_FILE, 0o640)
    except OSError:
        pass


def set_xray_on() -> None:
    try:
        XRAY_OFF_FILE.unlink()
    except FileNotFoundError:
        pass
    except OSError:
        pass


def normalize_mode(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        return {"mode": "bbr", "up_mbps": 0.0, "down_mbps": 0.0}
    mode = str(value.get("mode", "bbr")).lower()
    if mode != "brutal":
        return {"mode": "bbr", "up_mbps": 0.0, "down_mbps": 0.0}
    try:
        up = float(value.get("up_mbps", 0))
        down = float(value.get("down_mbps", 0))
    except (TypeError, ValueError):
        return {"mode": "bbr", "up_mbps": 0.0, "down_mbps": 0.0}
    if not math.isfinite(up) or not math.isfinite(down) or up <= 0 or down <= 0:
        return {"mode": "bbr", "up_mbps": 0.0, "down_mbps": 0.0}
    if up > 2000 or down > 2000:
        return {"mode": "bbr", "up_mbps": 0.0, "down_mbps": 0.0}
    return {"mode": "brutal", "up_mbps": up, "down_mbps": down}


def load_modes() -> dict[str, Any]:
    data = read_json(MODE_FILE, {})
    if isinstance(data, dict) and "mode" in data:
        return {"default": normalize_mode(data), "users": {}}
    if not isinstance(data, dict):
        data = {}
    overrides = data.get("users", {})
    return {
        "default": normalize_mode(data.get("default", {})),
        "users": overrides if isinstance(overrides, dict) else {},
    }


def mode_for_user(username: str, modes: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    modes = modes or load_modes()
    overrides = modes.get("users", {})
    if isinstance(overrides, dict) and username in overrides:
        return normalize_mode(overrides[username])
    return normalize_mode(modes.get("default", {}))


def mode_label(mode: dict[str, Any]) -> str:
    if mode.get("mode") != "brutal":
        return "BBR 自动估速"
    up = float(mode.get("up_mbps", 0))
    down = float(mode.get("down_mbps", 0))
    return f"Brutal ↑{up:g} / ↓{down:g} Mbps"


def get_client_mode(username: str = "") -> dict[str, Any]:
    modes = load_modes()
    default_cfg = normalize_mode(modes.get("default", {}))
    name = str(username or "").strip()
    if name:
        if not USERNAME_PATTERN.fullmatch(name):
            raise ValueError("用户名格式错误")
        if name not in load_users():
            raise ValueError("用户不存在")
        overrides = modes.get("users", {})
        overridden = isinstance(overrides, dict) and name in overrides
        effective = mode_for_user(name, modes)
        return {
            "scope": "user",
            "username": name,
            "default": default_cfg,
            "default_label": mode_label(default_cfg),
            "overridden": overridden,
            "user_mode": normalize_mode(overrides[name]) if overridden else None,
            "effective": effective,
            "effective_label": mode_label(effective),
        }
    return {
        "scope": "default",
        "username": "",
        "default": default_cfg,
        "default_label": mode_label(default_cfg),
        "overridden": False,
        "effective": default_cfg,
        "effective_label": mode_label(default_cfg),
    }


def save_client_mode(payload: dict[str, Any]) -> dict[str, Any]:
    scope = str(payload.get("scope") or "default").strip().lower()
    if scope not in ("default", "user"):
        raise ValueError("无效的作用域")
    username = str(payload.get("username") or "").strip()
    if scope == "user" and not USERNAME_PATTERN.fullmatch(username):
        raise ValueError("用户名格式错误")
    mode_kind = str(payload.get("mode") or "").strip().lower()
    if scope == "user" and mode_kind == "inherit":
        new_cfg: Optional[dict[str, Any]] = None
    elif mode_kind == "bbr":
        new_cfg = {"mode": "bbr", "up_mbps": 0.0, "down_mbps": 0.0}
    elif mode_kind == "brutal":
        try:
            up = float(payload.get("up_mbps"))
            down = float(payload.get("down_mbps"))
        except (TypeError, ValueError):
            raise ValueError("Brutal 上下行带宽需在 1–2000 Mbps 之间")
        if not math.isfinite(up) or not math.isfinite(down) or up <= 0 or down <= 0 or up > 2000 or down > 2000:
            raise ValueError("Brutal 上下行带宽需在 1–2000 Mbps 之间")
        new_cfg = {"mode": "brutal", "up_mbps": round(up, 2), "down_mbps": round(down, 2)}
    else:
        raise ValueError("无效的速率模式")

    with user_mutation_lock():
        with LOCK:
            users = load_users()
            if scope == "user" and username not in users:
                raise ValueError("用户不存在")
            modes = load_modes()
            overrides = modes.get("users")
            if not isinstance(overrides, dict):
                overrides = {}
            cleaned_users: dict[str, Any] = {}
            for name, raw_cfg in overrides.items():
                if name in users:
                    cleaned_users[name] = normalize_mode(raw_cfg)
            modes = {
                "default": normalize_mode(modes.get("default", {})),
                "users": cleaned_users,
            }
            if scope == "default":
                modes["default"] = new_cfg  # type: ignore[assignment]
            else:
                if new_cfg is None:
                    modes["users"].pop(username, None)
                else:
                    modes["users"][username] = new_cfg
            atomic_json(MODE_FILE, modes)
            try:
                os.chmod(MODE_FILE, 0o640)
            except OSError:
                pass
            publish_users_to_panel(users, iso_now())
            effective = mode_for_user(username, modes) if scope == "user" else modes["default"]
            return {
                "scope": scope,
                "username": username,
                "default": modes["default"],
                "default_label": mode_label(modes["default"]),
                "overridden": (username in modes["users"]) if scope == "user" else False,
                "effective": effective,
                "effective_label": mode_label(effective),
            }


@contextmanager
def user_mutation_lock():
    """Coordinate panel mutations with root CLI processes."""
    USER_MUTATION_LOCK.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(USER_MUTATION_LOCK, os.O_CREAT | os.O_RDWR, 0o660)
    try:
        os.chmod(USER_MUTATION_LOCK, 0o660)
        if fcntl is not None:
            fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        if fcntl is not None:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)


def assert_writable_dir(path: Path, label: str) -> None:
    path.mkdir(parents=True, exist_ok=True)
    probe = path / f".hy2-write-probe-{os.getpid()}"
    try:
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except OSError as error:
        hint = ""
        if path == Path("/etc/hy2-aio"):
            hint = "；请执行：chown root:hy2-aio /etc/hy2-aio && chmod 0770 /etc/hy2-aio"
        elif path == Path("/etc/hysteria"):
            hint = "；请执行：chown hysteria:hysteria /etc/hysteria && chmod 2770 /etc/hysteria && chmod 0660 /etc/hysteria/config.yaml"
        raise PermissionError(f"{label} 不可写：{path} ({error}){hint}") from error


def check_runtime_permissions() -> None:
    """Fail fast with a clear log if panel mutations cannot write required dirs."""
    assert_writable_dir(STATE_DIR, "状态目录")
    assert_writable_dir(BACKUP_DIR, "备份目录")
    assert_writable_dir(WEB_DIR, "面板目录")
    assert_writable_dir(DOWNLOAD_DIR, "下载目录")
    assert_writable_dir(Path("/run/hy2-aio"), "运行时目录")
    assert_writable_dir(USERS_FILE.parent, "配置目录")
    assert_writable_dir(Path("/etc/hysteria"), "Hysteria 配置目录")
    print("[hy2-aio] runtime write paths OK", flush=True)


def read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def current_month() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m")


def iso_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


RELAY_ONLINE_WINDOW = 90.0


def parse_iso_time(raw: str) -> Optional[datetime]:
    text = str(raw or "").strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def load_relays() -> list[dict[str, Any]]:
    data = read_json(RELAYS_FILE, {})
    relays = data.get("relays") if isinstance(data, dict) else data
    if not isinstance(relays, list):
        return []
    return [item for item in relays if isinstance(item, dict)]


def save_relays(relays: list[dict[str, Any]]) -> None:
    atomic_json(RELAYS_FILE, {"relays": relays})
    try:
        os.chmod(RELAYS_FILE, 0o640)
    except OSError:
        pass


def relay_is_online(relay: dict[str, Any]) -> bool:
    seen = parse_iso_time(str(relay.get("last_seen") or ""))
    if seen is None:
        return False
    if seen.tzinfo is None:
        seen = seen.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - seen).total_seconds() <= RELAY_ONLINE_WINDOW


def relay_status(relay: dict[str, Any]) -> str:
    """pending = never reported yet, online = heartbeat within window."""
    if not str(relay.get("last_seen") or "").strip():
        return "pending"
    return "online" if relay_is_online(relay) else "offline"


def relay_node_name(relay: dict[str, Any]) -> str:
    name = str(relay.get("name") or "HomeRelay").strip() or "HomeRelay"
    return "🏠 " + name


def relay_users(relay: dict[str, Any]) -> list[str]:
    raw = relay.get("users")
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for item in raw:
        name = str(item).strip()
        if name and name not in out:
            out.append(name)
    return out


def relay_applies_to_user(relay: dict[str, Any], username: str) -> bool:
    users = relay_users(relay)
    return not users or str(username) in users


def normalize_relay_users(value: Any, known_users: set[str]) -> list[str]:
    if not isinstance(value, list):
        return []
    out: list[str] = []
    for item in value:
        name = str(item).strip()
        if name and name in known_users and name not in out:
            out.append(name)
    return out


def normalize_relay_target_ip_version(value: Any) -> str:
    """Validate optional target IP version for dual-stack VPSes: auto, ipv4, or ipv6."""
    raw = str(value or "").strip().lower()
    if not raw or raw == "auto":
        return "auto"
    if raw in ("ipv4", "ipv6"):
        return raw
    raise ValueError("中转目标协议只能是 auto、ipv4 或 ipv6")


def _relay_target_ip_version_safe(relay: dict[str, Any]) -> str:
    try:
        return normalize_relay_target_ip_version(relay.get("target_ip_version"))
    except ValueError:
        return "auto"


def relay_public(relay: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": relay.get("id"),
        "name": relay.get("name"),
        "online": relay_is_online(relay),
        "status": relay_status(relay),
        "ipv6": relay.get("ipv6") or "",
        "listen_port": relay.get("listen_port") or 0,
        "target": relay.get("target") or "",
        "last_seen": relay.get("last_seen") or "",
        "version": relay.get("version") or "",
        "connections": relay.get("connections") or 0,
        "node_name": relay_node_name(relay),
        "users": relay_users(relay),
        "public_ipv6": str(relay.get("public_ipv6") or ""),
        "target_ip_version": _relay_target_ip_version_safe(relay),
    }


def relay_node_params(
    relay: dict[str, Any], env: dict[str, str], info: Optional[dict[str, Any]]
) -> Optional[dict[str, Any]]:
    """Validate a relay and return the VLESS+Reality parameters for its node.

    Shared by the Clash YAML block and the v2ray URI link so both formats can
    never drift apart. Callers check online state and user assignment.
    """
    payload = info if isinstance(info, dict) else {}
    vless_id = str(payload.get("vless_id") or "").strip()
    public_key = str(env.get("REALITY_PUBLIC_KEY") or "").strip()
    short_id = str(env.get("REALITY_SHORT_ID") or "").strip()
    server = str(relay.get("ipv6") or "").strip()
    if not (vless_id and public_key and short_id and server):
        return None
    try:
        ip = ipaddress.ip_address(server)
    except ValueError:
        return None
    if ip.version != 6 or ip.is_link_local or ip.is_loopback or ip.is_unspecified:
        return None
    try:
        port = int(relay.get("listen_port") or 0)
    except (TypeError, ValueError):
        return None
    if port <= 0 or port > 65535:
        return None
    return {
        "vless_id": vless_id,
        "public_key": public_key,
        "short_id": short_id,
        "server": server,
        "port": port,
        "servername": reality_server_name(env),
    }


def relay_node_yaml(relay: dict[str, Any], env: dict[str, str], info: Optional[dict[str, Any]]) -> str:
    params = relay_node_params(relay, env, info)
    if params is None:
        return ""

    def q(value: Any) -> str:
        return json.dumps(str(value), ensure_ascii=False)

    return (
        f"  - name: {q(relay_node_name(relay))}\n"
        "    type: vless\n"
        f"    server: {q(params['server'])}\n"
        f"    port: {params['port']}\n"
        f"    uuid: {q(params['vless_id'])}\n"
        "    network: tcp\n"
        "    tls: true\n"
        "    udp: true\n"
        "    flow: xtls-rprx-vision\n"
        f"    servername: {q(params['servername'])}\n"
        "    client-fingerprint: chrome\n"
        "    reality-opts:\n"
        f"      public-key: {q(params['public_key'])}\n"
        f"      short-id: {q(params['short_id'])}\n"
    )


def relay_vless_link(relay: dict[str, Any], env: dict[str, str], info: Optional[dict[str, Any]]) -> str:
    """The same relay node as a vless:// URI, for v2ray-family clients.

    Shadowrocket / v2rayN / NekoBox consume the base64 URI list, which has no
    YAML groups; appending this link is the only way they see the relay.
    """
    params = relay_node_params(relay, env, info)
    if params is None:
        return ""
    query = urllib.parse.urlencode(
        {
            "encryption": "none",
            "flow": "xtls-rprx-vision",
            "security": "reality",
            "sni": params["servername"],
            "fp": "chrome",
            "pbk": params["public_key"],
            "sid": params["short_id"],
            "type": "tcp",
        }
    )
    host = params["server"]
    if ":" in host:
        host = f"[{host}]"
    name = urllib.parse.quote(relay_node_name(relay), safe="")
    return f"vless://{params['vless_id']}@{host}:{params['port']}?{query}#{name}"


def inject_relay_nodes(
    body: bytes,
    env: dict[str, str],
    info: Optional[dict[str, Any]],
    username: str,
) -> bytes:
    """Add one VLESS node per online relay to a Clash subscription.

    A relay with an empty users list applies to everyone; otherwise only the
    listed usernames get the extra node. The relay is a transparent TCP
    forwarder, so the node keeps the VPS credential and only changes
    server/port. This is a text-level insertion (not a full YAML re-serializer)
    so the rest of the generated profile stays byte-for-byte untouched.
    """
    relays = [
        relay
        for relay in load_relays()
        if relay_is_online(relay) and relay_applies_to_user(relay, username)
    ]
    if not relays:
        return body
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError:
        return body

    blocks: list[str] = []
    names: list[str] = []
    for relay in relays:
        block = relay_node_yaml(relay, env, info)
        if not block:
            continue
        blocks.append(block)
        names.append(relay_node_name(relay))
    if not blocks:
        return body

    marker = "\nproxies:\n"
    index = text.find(marker)
    if index < 0:
        return body
    index += len(marker)
    text = text[:index] + "".join(blocks) + text[index:]

    group_marker = "\n    proxies:\n"
    index = text.find(group_marker)
    if index < 0:
        return body
    index += len(group_marker)
    entries = "".join(
        f"      - {json.dumps(name, ensure_ascii=False)}\n" for name in names
    )
    text = text[:index] + entries + text[index:]
    return text.encode("utf-8")


def inject_relay_links(
    body: bytes,
    env: dict[str, str],
    info: Optional[dict[str, Any]],
    username: str,
) -> bytes:
    """Append one vless:// link per online relay to a v2ray subscription.

    The v2ray format is a base64-encoded list of URIs, so there is no YAML to
    edit. The relay keeps the VPS credential and only changes server/port,
    exactly like the Clash node.
    """
    links: list[str] = []
    for relay in load_relays():
        if not (relay_is_online(relay) and relay_applies_to_user(relay, username)):
            continue
        link = relay_vless_link(relay, env, info)
        if link:
            links.append(link)
    if not links:
        return body
    try:
        text = base64.b64decode(body, validate=True).decode("utf-8")
    except Exception:
        return body
    text = text.rstrip("\n") + "\n" + "\n".join(links) + "\n"
    return base64.b64encode(text.encode("utf-8"))


def relay_by_token(token: str) -> tuple[list[dict[str, Any]], Optional[dict[str, Any]]]:
    token = str(token or "").strip()
    relays = load_relays()
    if not token:
        return relays, None
    for relay in relays:
        if hmac.compare_digest(str(relay.get("token") or ""), token):
            return relays, relay
    return relays, None


def normalize_relay_public_ipv6(value: Any) -> str:
    """Validate the optional pinned relay IPv6. Empty means auto-detect."""
    raw = str(value or "").strip()
    if not raw:
        return ""
    try:
        ip = ipaddress.ip_address(raw)
    except ValueError as error:
        raise ValueError("固定 IPv6 地址无效") from error
    if ip.version != 6 or ip.is_loopback or ip.is_unspecified or ip.is_link_local:
        raise ValueError("固定 IPv6 必须是可用的全局 IPv6 地址")
    return str(ip)


def relay_agent_config(env: dict[str, str], relay: dict[str, Any]) -> dict[str, str]:
    return {
        "panel_url": public_base_url(env),
        "relay_token": str(relay.get("token") or ""),
        "relay_name": str(relay.get("name") or ""),
    }


def relay_safe_name(relay: dict[str, Any]) -> str:
    """Filename-safe relay name, used for the download and service name."""
    raw = str(relay.get("name") or "home")
    safe = re.sub(r"[^A-Za-z0-9_-]+", "-", raw).strip("-")
    return safe or "home"


def relay_installer_config(env: dict[str, str], relay: dict[str, Any]) -> dict[str, Any]:
    """The full config baked into a single-file installer.

    Everything the relay needs is decided here, on the panel, so the relay
    machine receives exactly one file and no editable config.
    """
    port = xray_port(env)
    mode = _relay_target_ip_version_safe(relay)
    sec_v6 = secondary_ipv6(env)
    target_host = sec_v6 if (mode == "ipv6" and sec_v6) else str(env.get("PUBLIC_IP") or "").strip()
    target = format_host_port(target_host, port)
    return {
        "listen": ":443",
        "target": target,
        "allow_cidrs": [],
        "log_level": "info",
        "log_file": "",
        "dial_timeout": "10s",
        "idle_timeout": "0s",
        "max_connections": 0,
        "panel_url": public_base_url(env),
        "relay_token": str(relay.get("token") or ""),
        "relay_name": str(relay.get("name") or "home"),
        "public_ipv6": str(relay.get("public_ipv6") or ""),
        "report_interval": "30s",
    }


def build_relay_installer(os_name: str, config: dict[str, Any]) -> bytes:
    """Append the embedded config block to a clean agent binary.

    Layout: [base][HEADER][JSON][uint32 LE length][FOOTER]
    Must stay in sync with the Go agent's embedded.go.
    """
    filename = RELAY_ASSET_FILES.get(os_name)
    if not filename:
        raise ValueError("不支持的系统")
    base_path = RELAY_ASSETS_DIR / filename
    if not base_path.is_file():
        raise FileNotFoundError(f"服务器缺少安装文件 {filename}")
    base = base_path.read_bytes()
    if base.endswith(RELAY_EMBED_FOOTER):
        raise ValueError("安装文件异常：基础文件已包含内置配置")
    payload = json.dumps(config, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if not payload or len(payload) > 65535:
        raise ValueError("配置内容无效")
    return base + RELAY_EMBED_HEADER + payload + struct.pack("<I", len(payload)) + RELAY_EMBED_FOOTER


def relay_download_signature(env: dict[str, str], relay_id: str, os_name: str, expires: int) -> str:
    key = str(env.get("API_SECRET") or "hy2-aio-relay-download").encode("utf-8")
    message = f"relay-download|{relay_id}|{os_name}|{expires}".encode("utf-8")
    return hmac.new(key, message, hashlib.sha256).hexdigest()


def relay_download_url(env: dict[str, str], relay: dict[str, Any], os_name: str) -> str:
    relay_id = str(relay.get("id") or "")
    expires = int(time.time()) + RELAY_DOWNLOAD_TTL
    signature = relay_download_signature(env, relay_id, os_name, expires)
    query = urllib.parse.urlencode({"os": os_name, "exp": expires, "sig": signature})
    return f"{public_base_url(env)}/s/relay/download/{urllib.parse.quote(relay_id, safe='')}?{query}"


MAX_WINDOWS_INSTALL_DIR = 240


def normalize_windows_install_dir(value: Any) -> str:
    """Validate the optional Windows install directory for the generated command.

    The value is placed inside PowerShell single quotes, so only characters that
    cannot appear in a Windows path (or would break the quoting) are rejected.
    Empty means auto-detect / default location.
    """
    raw = str(value or "").strip()
    if not raw:
        return ""
    if len(raw) > MAX_WINDOWS_INSTALL_DIR:
        raise ValueError("安装目录太长（最多 240 个字符）")
    if any(ch in raw for ch in ("\x00", "\r", "\n", "'")):
        raise ValueError("安装目录包含不支持的字符")
    raw = raw.replace("/", "\\")
    if not (re.match(r"^[A-Za-z]:\\", raw) or raw.startswith("\\\\")):
        raise ValueError("安装目录必须是绝对路径，例如 D:\\home-relay")
    if any(ch in raw for ch in '<>"|?*'):
        raise ValueError("安装目录包含 Windows 不允许的字符")
    if raw.startswith("\\\\"):
        raw = raw.rstrip("\\")
        parts = [part for part in raw.split("\\") if part]
        if len(parts) < 2:
            raise ValueError("网络路径至少要包含服务器和共享名")
        if ":" in raw:
            raise ValueError("网络路径不能包含冒号")
    else:
        if ":" in raw[2:]:
            raise ValueError("安装目录包含 Windows 不允许的字符")
        # A trailing separator makes PowerShell 5.1 re-quote the native argument
        # as "D:\dir\", where the backslash escapes the closing quote.
        raw = raw.rstrip("\\")
        if len(raw) <= 2:
            raise ValueError("请选择具体安装目录，例如 D:\\home-relay")
    return raw


def powershell_single_quote(value: str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def relay_update_commands(
    env: dict[str, str], relay: dict[str, Any], install_dir: str = ""
) -> dict[str, str]:
    """Stable one-line install/update commands for a relay.

    They download the configured installer to a temporary directory, then run
    its `install` subcommand. On Windows install finds the running relay and
    replaces it (one UAC prompt if the old one ran elevated); on Linux install
    replaces the systemd binary and restarts the service. On OpenWrt/ARM64 the
    install writes a procd init script and a LuCI page under 服务 → HomeRelay.
    The same command therefore covers first install and later updates.

    install_dir optionally pins the Windows program location, e.g. D:\\home-relay.
    It only changes the final install location; the temporary download stays in
    %TEMP% so the installer can never try to replace itself.

    The relay token is embedded on purpose: the download endpoint authenticates
    with it. Treat the command as a secret.
    """
    base = public_base_url(env)
    token = str(relay.get("token") or "")
    install_arg = " " + powershell_single_quote(install_dir) if install_dir else ""
    windows = (
        f"irm '{base}/s/relay/self-update?os=windows' "
        f"-Headers @{{Authorization='Bearer {token}'}} "
        '-OutFile "$env:TEMP\\home-relay-install.exe" -ErrorAction Stop; '
        f'if ($?) {{ & "$env:TEMP\\home-relay-install.exe" install{install_arg} }}'
    )
    linux = (
        f"curl -fsSL -H 'Authorization: Bearer {token}' "
        f"'{base}/s/relay/self-update?os=linux' -o /tmp/home-relay "
        "&& chmod +x /tmp/home-relay && sudo /tmp/home-relay install"
    )
    linux_arm64 = (
        f"curl -fsSL -H 'Authorization: Bearer {token}' "
        f"'{base}/s/relay/self-update?os=linux-arm64' -o /tmp/home-relay "
        "&& chmod +x /tmp/home-relay && /tmp/home-relay install"
    )
    return {"windows": windows, "linux": linux, "linux_arm64": linux_arm64}


def net_counters(iface: str) -> tuple[int, int]:
    base = Path("/sys/class/net") / iface / "statistics"
    rx = int((base / "rx_bytes").read_text(encoding="utf-8").strip())
    tx = int((base / "tx_bytes").read_text(encoding="utf-8").strip())
    return rx, tx



def hysteria_instance_marker() -> str:
    """Hysteria 进程的启动标识，用来判断它是否重启过。

    读 /proc/<pid>/stat 的第 22 列（starttime，开机以来的 jiffies）。
    配合 PID 一起用：只有 PID 和 starttime 都一样才算同一个进程
    （PID 会被复用，单看 PID 不可靠）。取不到就返回空串，调用方退化处理。
    """
    try:
        pid = subprocess.run(
            ["systemctl", "show", "hysteria-server.service", "-p", "MainPID", "--value"],
            capture_output=True, text=True, timeout=3, check=False,
        ).stdout.strip()
        if not pid.isdigit() or int(pid) <= 0:
            return ""
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
        # comm 字段可能含空格，从最后一个 ')' 之后开始切
        fields = stat[stat.rindex(")") + 2 :].split()
        starttime = fields[19]  # 相对 split 后的索引，对应第 22 列
        return f"{pid}@{starttime}"
    except Exception:
        return ""


def accumulate_user_traffic(user_state: dict[str, Any], raw: dict[str, Any]) -> tuple[int, int]:
    raw_tx = int(raw.get("tx", 0) or 0)
    raw_rx = int(raw.get("rx", 0) or 0)
    tx = counter_delta(raw_tx, int(user_state.get("last_tx", 0) or 0))
    rx = counter_delta(raw_rx, int(user_state.get("last_rx", 0) or 0))
    user_state["last_tx"] = raw_tx
    user_state["last_rx"] = raw_rx
    user_state["month_tx"] = int(user_state.get("month_tx", 0)) + tx
    user_state["month_rx"] = int(user_state.get("month_rx", 0)) + rx
    user_state["lifetime_tx"] = int(user_state.get("lifetime_tx", 0)) + tx
    user_state["lifetime_rx"] = int(user_state.get("lifetime_rx", 0)) + rx
    return tx, rx


def is_transient_hysteria_error(error: BaseException) -> bool:
    if isinstance(error, (ConnectionRefusedError, ConnectionResetError, TimeoutError)):
        return True
    if isinstance(error, OSError) and getattr(error, "errno", None) in {111, 61, 104, 110}:
        return True
    reason = getattr(error, "reason", None)
    if reason is not None and reason is not error:
        return is_transient_hysteria_error(reason)
    text = str(error).lower()
    return "connection refused" in text or "timed out" in text or "temporarily unavailable" in text


def hysteria_api(
    path: str,
    secret: str,
    *,
    attempts: int = 10,
    delay: float = 0.3,
    method: str = "GET",
    body: Any = None,
) -> Any:
    """调用 Hysteria 流量统计 API。

    Hysteria 用 Authorization 头做鉴权（不是 Bearer）。POST /kick 是唯一的
    写接口，body 直接是一个用户名字符串的 JSON 数组。
    """
    stats_port = load_env().get("STATS_PORT", "9999")
    url = f"http://127.0.0.1:{stats_port}" + path
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
    last_error: Optional[BaseException] = None
    for attempt in range(max(attempts, 1)):
        headers = {"Authorization": secret, "Accept": "application/json"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                payload = response.read()
                if not payload.strip():
                    return {}
                return json.loads(payload)
        except Exception as error:
            last_error = error
            if attempt + 1 >= attempts or not is_transient_hysteria_error(error):
                raise
            time.sleep(delay)
    raise last_error or RuntimeError(f"Hysteria API 失败：{path}")


def kick_user_safely(username: str) -> int:
    """尽力踢掉一个用户，返回实际踢掉的人数（0 表示没踢）。

    这是「加分项」而不是主流程：Hysteria 没在跑、API secret 不对、
    或者功能已关闭，都不该让禁用/删除操作失败。所以这里吞掉所有异常，
    只打日志。
    """
    try:
        if hy2_is_off():
            return 0
        env = load_env()
        secret = str(env.get("API_SECRET") or "").strip()
        if not secret:
            return 0
        return kick_users([username], secret)
    except Exception as error:
        print(f"[hy2-aio] kick {username} failed: {error}", flush=True)
        return 0


def kick_users(usernames: list[str], secret: str) -> int:
    """把用户踢下线，返回实际提交的人数。

    注意两点：
    1. Hysteria 2 读取 userpass 时会把用户名转成小写，而 POST /kick 区分大小写；
       发送踢人列表时自动附带小写形式（如 Liu -> ["Liu", "liu"]），避免大写用户名踢不中。
    2. 客户端自带重连逻辑，踢掉之后会立刻重连；若需彻底禁用须先落盘 disabled 再踢。
    """
    raw_names: list[str] = []
    payload_names: list[str] = []
    seen_raw: set[str] = set()
    seen_payload: set[str] = set()
    for item in usernames:
        name = str(item or "").strip()
        if not name or name in seen_raw:
            continue
        seen_raw.add(name)
        raw_names.append(name)
        for cand in (name, name.lower()):
            if cand and cand not in seen_payload:
                seen_payload.add(cand)
                payload_names.append(cand)
    if not raw_names:
        return 0
    hysteria_api("/kick", secret, method="POST", body=payload_names, attempts=3, delay=0.2)
    return len(raw_names)


def service_status(name: str) -> str:
    result = subprocess.run(
        ["systemctl", "is-active", name],
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    return result.stdout.strip() or "unknown"


def read_cpu_counters() -> tuple[int, int]:
    """返回 (累计 jiffies, 累计 idle jiffies)。

    idle 取 idle 列 + iowait 列：iowait 期间 CPU 并没有真在算，
    算进 idle 才是「忙不忙」的正确口径（与 top 一致）。
    """
    parts = Path("/proc/stat").read_text(encoding="utf-8").splitlines()[0].split()[1:]
    values = [int(item) for item in parts]
    total = sum(values)
    idle = values[3] + (values[4] if len(values) > 4 else 0)
    return total, idle


# 上一次采样点。用模块级变量而不是每次 sleep，是为了让「两次采样间隔」
# 至少等于采集周期（60s），而不是一个 120ms 的窄窗口——
# 100Hz 内核上 120ms 只有 12 jiffies/核，1% 的负载折算下来才 0.12 jiffies，
# 四舍五入永远是 0.0%，小机器上常驻进程的 1~2% 完全测不出来。
_cpu_samples: dict[str, Any] = {}
_CPU_MIN_WINDOW = 1.0  # 增量窗口短于这个值时，沿用上次读数而不是硬报一个数


def cpu_percent(window_seconds: float = 0.0) -> float:
    """CPU 使用率（%）。

    Args:
        window_seconds: >0 时在函数内阻塞采样这么长的窗口（用于一次性调用），
            0 表示用「距上次调用的增量」计算（用于周期采集）。
    """
    total, idle = read_cpu_counters()
    now = time.monotonic()
    previous = _cpu_samples.get("last")
    if window_seconds > 0:
        time.sleep(window_seconds)
        total2, idle2 = read_cpu_counters()
        delta_total = total2 - total
        delta_idle = idle2 - idle
        _cpu_samples["last"] = (total2, idle2, time.monotonic())
    elif previous is None:
        # 进程刚起来，还没有可比的基线。立刻补一次短窗口，总比返回 0 好。
        return cpu_percent(window_seconds=0.3)
    else:
        # 用户每点一次按钮都会触发一次 collect，间隔可能只有一两秒。
        # 窗口太窄时分母（jiffies 增量）小得离谱，算出来全是 0 或 100。
        # 这种情况沿用上次读数，而不是硬编一个假数字。
        if now - previous[2] < _CPU_MIN_WINDOW:
            return float(_cpu_samples.get("last_percent", 0.0))
        delta_total = total - previous[0]
        delta_idle = idle - previous[1]
        _cpu_samples["last"] = (total, idle, now)

    # 增量太小说明两次采样挤在同一个 jiffy 里，这时给不出有意义的百分比。
    # 返回 0 会让人误以为「CPU 空闲」，所以宁可保留上一次的读数。
    if delta_total <= 0:
        return float(_cpu_samples.get("last_percent", 0.0))
    percent = (1 - delta_idle / delta_total) * 100
    percent = max(0.0, min(100.0, round(percent, 1)))
    _cpu_samples["last_percent"] = percent
    return percent


def memory_info() -> dict[str, Any]:
    values: dict[str, int] = {}
    for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
        key, value = line.split(":", 1)
        values[key] = int(value.split()[0]) * 1024
    total = values["MemTotal"]
    used = total - values["MemAvailable"]
    swap_total = values.get("SwapTotal", 0)
    swap_used = swap_total - values.get("SwapFree", 0)
    return {
        "total": total,
        "used": used,
        "percent": round(used / total * 100, 1),
        "swap_total": swap_total,
        "swap_used": swap_used,
        "swap_percent": round(swap_used / swap_total * 100, 1) if swap_total else 0,
    }


from subscription import (
    GEO_FAILURE_RETRY,
    RULESET_FILES,
    VLESS_NODE_NAME,
    _GEO_CACHE,
    _http_get_json,
    direct_link,
    direct_links,
    flag_prefix,
    new_vless_id,
    normalize_subscription_format,
    parse_singbox_version,
    ruleset_upstream_urls,
    server_country_code,
    subscription_base64,
    subscription_body as _subscription_body,
    subscription_format_from_ua,
    subscription_singbox as _subscription_singbox,
    subscription_yaml as _subscription_yaml,
    vless_link,
)


def fetch_ruleset_bytes(filename: str) -> Optional[bytes]:
    """按多源回退列表拉取规则集二进制内容，拦截空包或 HTML 错误页。"""
    urls = ruleset_upstream_urls(filename)
    for url in urls:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "hy2-aio-rules-sync"})
            with urllib.request.urlopen(req, timeout=12) as resp:
                data = resp.read()
            if len(data) >= 32 and not data[:16].lstrip().startswith(b"<"):
                return data
        except Exception:
            continue
    return None


def sync_rulesets(force: bool = False, only: Optional[str] = None) -> int:
    """将 MetaCubeX .mrs/.srs 规则集缓存到 WEB_DIR/rules 供 Caddy 同源直出。"""
    targets = [only] if only else list(RULESET_FILES.keys())
    updated = 0
    now = time.time()
    with RULES_LOCK:
        try:
            RULES_DIR.mkdir(parents=True, exist_ok=True)
            os.chmod(RULES_DIR, 0o2750)
            try:
                shutil.chown(RULES_DIR, user="hy2-aio", group="caddy")
            except Exception:
                pass
        except OSError:
            pass
        for name in targets:
            if name not in RULESET_FILES:
                continue
            dest = RULES_DIR / name
            if not force and dest.is_file():
                try:
                    st = dest.stat()
                    if st.st_size >= 32 and (now - st.st_mtime) < RULES_REFRESH_INTERVAL:
                        continue
                except OSError:
                    pass
            data = fetch_ruleset_bytes(name)
            if data is None:
                continue
            atomic_bytes(dest, data, mode=0o640)
            try:
                shutil.chown(dest, user="hy2-aio", group="caddy")
            except Exception:
                pass
            updated += 1
    return updated


def subscription_singbox(
    env: dict[str, str],
    username: str,
    password: str,
    info: Optional[dict[str, Any]] = None,
    *,
    sb_version: Optional[tuple[int, int]] = None,
    user_agent: str = "",
    sbver: str = "",
    hy2_enabled: Optional[bool] = None,
    vless_enabled: Optional[bool] = None,
) -> bytes:
    return _subscription_singbox(
        env,
        username,
        password,
        info,
        mode=mode_for_user(username),
        sb_version=sb_version,
        user_agent=user_agent,
        sbver=sbver,
        hy2_enabled=(not hy2_is_off()) if hy2_enabled is None else hy2_enabled,
        vless_enabled=(not xray_is_off()) if vless_enabled is None else vless_enabled,
    )


def subscription_yaml(
    env: dict[str, str],
    username: str,
    password: str,
    info: Optional[dict[str, Any]] = None,
    *,
    hy2_enabled: Optional[bool] = None,
    vless_enabled: Optional[bool] = None,
) -> bytes:
    return _subscription_yaml(
        env,
        username,
        password,
        info,
        mode=mode_for_user(username),
        hy2_enabled=(not hy2_is_off()) if hy2_enabled is None else hy2_enabled,
        vless_enabled=(not xray_is_off()) if vless_enabled is None else vless_enabled,
    )


def subscription_body(
    fmt: str,
    env: dict[str, str],
    username: str,
    password: str,
    info: Optional[dict[str, Any]] = None,
    *,
    user_agent: str = "",
    sbver: str = "",
    hy2_enabled: Optional[bool] = None,
    vless_enabled: Optional[bool] = None,
) -> tuple[bytes, str]:
    return _subscription_body(
        fmt,
        env,
        username,
        password,
        info,
        mode=mode_for_user(username),
        user_agent=user_agent,
        sbver=sbver,
        hy2_enabled=(not hy2_is_off()) if hy2_enabled is None else hy2_enabled,
        vless_enabled=(not xray_is_off()) if vless_enabled is None else vless_enabled,
    )


def blank_state(iface: str) -> dict[str, Any]:
    rx, tx = net_counters(iface)
    return {
        "month": current_month(),
        "network": {"rx": rx, "tx": tx, "last_rx": rx, "last_tx": tx},
        "users": {},
        "last_history": 0,
    }


def backup_corrupt_state() -> str:
    backup = STATE_FILE.with_name("state.json.corrupt")
    try:
        shutil.copy2(STATE_FILE, backup)
        return str(backup)
    except Exception as error:
        print(f"[hy2-aio] corrupt state backup failed: {error}", flush=True)
        return ""


def load_state(iface: str) -> tuple[dict[str, Any], str]:
    """读取统计状态；损坏时保留副本并返回错误文案，不静默清零。"""
    if not STATE_FILE.exists():
        return blank_state(iface), ""
    reason = ""
    try:
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            reason = "state.json 结构异常（不是对象）"
    except Exception as error:
        data = None
        reason = f"state.json 无法解析（{error}）"
    if not reason:
        return data, ""
    backup = backup_corrupt_state()
    suffix = f"，已保留副本 {backup}" if backup else "，且副本备份失败"
    return blank_state(iface), f"{reason}；流量统计从零开始{suffix}"


def drop_stale_user_state(state: dict[str, Any], users: dict[str, Any]) -> None:
    """回收不在 users.json 里的用户残留。

    删用户清理与周期采集是跨进程读改写，残留可能被并发写"复活"；
    采集统一回收后，竞态最长存活一个采集周期，无需跨进程锁。
    """
    users_state = state.get("users")
    if isinstance(users_state, dict):
        for name in [key for key in users_state if key not in users]:
            users_state.pop(name, None)
    destinations = state.get("destinations")
    if isinstance(destinations, dict):
        for name in [key for key in destinations if key not in users]:
            destinations.pop(name, None)
    client_ips = state.get("client_ips")
    if isinstance(client_ips, dict):
        for name in [key for key in client_ips if key not in users]:
            client_ips.pop(name, None)
    stream_bytes = state.get("stream_bytes")
    if isinstance(stream_bytes, dict):
        for key in [key for key in stream_bytes if str(key).split(":", 1)[0] not in users]:
            stream_bytes.pop(key, None)


def collect(run_backup: bool = True) -> dict[str, Any]:
    global LAST_BACKUP_ERROR, BACKUP_RETRY_AFTER
    with LOCK:
        env = load_env()
        users = load_users()
        modes = load_modes()
        iface = env["NETWORK_INTERFACE"]
        total_limit = int(env["TOTAL_BYTES"])
        state, state_error = load_state(iface)

        now_month = current_month()
        raw_rx, raw_tx = net_counters(iface)
        if state.get("month") != now_month:
            state["month"] = now_month
            state["network"] = {"rx": 0, "tx": 0, "last_rx": raw_rx, "last_tx": raw_tx}
            for user_state in state.get("users", {}).values():
                user_state["month_tx"] = 0
                user_state["month_rx"] = 0

        network = state.setdefault("network", {})
        last_rx = int(network.get("last_rx", raw_rx))
        last_tx = int(network.get("last_tx", raw_tx))
        delta_rx = raw_rx - last_rx if raw_rx >= last_rx else raw_rx
        delta_tx = raw_tx - last_tx if raw_tx >= last_tx else raw_tx
        network["rx"] = int(network.get("rx", 0)) + max(delta_rx, 0)
        network["tx"] = int(network.get("tx", 0)) + max(delta_tx, 0)
        network["last_rx"] = raw_rx
        network["last_tx"] = raw_tx

        errors: list[str] = [state_error] if state_error else []
        hy2_enabled = not hy2_is_off()
        vless_enabled = not xray_is_off()
        traffic: dict[str, Any] = {}
        online: dict[str, Any] = {}
        stream_dump: list[Any] = []

        # Hysteria 重启后，它自己的 per-user 计数器从 0 重来。如果还拿新值跟
        # 旧值比差额，要么少算（新值 > 旧值 → 只记差额）、要么把重启后的全部
        # 当新增。这里用「PID@starttime」识别进程是否换过，换过就把所有用户
        # 的 last_tx/last_rx 基线清零，下次采集从 0 起算，不会再算错。
        instance = hysteria_instance_marker() if hy2_enabled else ""
        if instance and state.get("hysteria_instance") not in (None, "", instance):
            for user_state in state.get("users", {}).values():
                if isinstance(user_state, dict):
                    user_state["last_tx"] = 0
                    user_state["last_rx"] = 0
            # stream 缓存按「用户:connection:stream」做键，重启后全失效
            state["stream_bytes"] = {}
        if instance:
            state["hysteria_instance"] = instance

        if hy2_enabled:
            try:
                # Snapshot only. Clearing here would drop bytes if we crash before persist.
                payload = hysteria_api("/traffic", env["API_SECRET"])
                traffic = payload if isinstance(payload, dict) else {}
            except Exception as error:
                traffic = {}
                errors.append(f"traffic API: {error}")

            try:
                payload = hysteria_api("/online", env["API_SECRET"])
                online = payload if isinstance(payload, dict) else {}
            except Exception as error:
                online = {}
                errors.append(f"online API: {error}")

            try:
                stream_dump = normalize_streams_payload(
                    hysteria_api("/dump/streams", env["API_SECRET"], attempts=2, delay=0.2)
                )
            except Exception:
                stream_dump = []

        state_users = state.setdefault("users", {})
        output_users: list[dict[str, Any]] = []
        timestamp = iso_now()
        online_devices, online_conns, online_ips = (
            resolve_live_online_state(
                users, online, streams=stream_dump, instance=instance
            )
            if hy2_enabled
            else ({}, {}, {})
        )
        remember_user_streams(state, stream_dump, timestamp)
        log_lines = cached_connect_log_lines(max_age=0.0)
        remember_client_ips(state, stream_dump, log_lines, timestamp)
        remember_log_destinations(state, log_lines, timestamp)

        for username, info in sorted(users.items()):
            user_state = state_users.setdefault(
                username,
                {
                    "month_tx": 0,
                    "month_rx": 0,
                    "lifetime_tx": 0,
                    "lifetime_rx": 0,
                    "last_active": "从未",
                },
            )
            raw = mapping_get_ci(traffic, username, users)
            raw = raw if isinstance(raw, dict) else None
            if raw is not None:
                tx, rx = accumulate_user_traffic(user_state, raw)
            else:
                tx = rx = 0
            devices = int(online_devices.get(username, 0) or 0)
            conns = int(online_conns.get(username, 0) or 0)
            if tx or rx or devices or conns:
                user_state["last_active"] = timestamp

            client_mode = mode_for_user(username, modes)
            recent_ips = client_ips_for_user(state, username)
            active_ips = online_ips.get(username) or []
            latest_ip = recent_ips[0]["ip"] if recent_ips else (active_ips[0] if active_ips else "")
            month_total = user_state["month_tx"] + user_state["month_rx"]
            output_users.append(
                {
                    "username": username,
                    "note": str(info.get("note", "")),
                    "disabled": user_is_disabled(info),
                    "online": devices,
                    "online_connections": conns,
                    "upload": user_state["month_tx"],
                    "download": user_state["month_rx"],
                    "total": month_total,
                    "lifetime_total": user_state["lifetime_tx"] + user_state["lifetime_rx"],
                    "last_active": user_state["last_active"],
                    "client_ip": latest_ip,
                    "client_location": cached_ip_location(latest_ip),
                    "mode": mode_label(client_mode),
                    "max_sub_devices": user_max_sub_devices(info),
                    "max_online_devices": user_max_online_devices(info),
                    "max_monthly_gb": user_max_monthly_gb(info),
                    "sub_device_count": len(subscription_clients_for_user(username)),
                }
            )

        quota_exceeded, quota_restore = evaluate_user_traffic_quotas(users, output_users)
        if quota_exceeded or quota_restore:
            month_tag = str(state.get("month") or datetime.now(timezone.utc).strftime("%Y-%m"))
            schedule_user_quota_transitions(quota_exceeded, quota_restore, month_tag)

        if not hy2_is_off():
            enforce_online_device_limits(users, online_devices, env.get("API_SECRET", ""))

        # 后台预热公网 IP 归属地缓存，避免点开「流量分析」时首次冷查询卡顿
        warmup_ips: list[str] = []
        pub_ip = str(env.get("PUBLIC_IP") or "").strip()
        if pub_ip:
            warmup_ips.append(pub_ip)
        for username in users:
            for item in client_ips_for_user(state, username):
                warmup_ips.append(item["ip"])
            for item in subscription_clients_for_user(username):
                if item.get("ip"):
                    warmup_ips.append(item["ip"])
        schedule_ip_geo_warmup(warmup_ips)

        drop_stale_user_state(state, users)

        apply_error = read_apply_error()
        if apply_error:
            errors.append(apply_error)

        stored_modes = read_json(MODE_FILE, {})
        if isinstance(stored_modes, dict) and isinstance(stored_modes.get("users"), dict):
            leftover_modes = [name for name in stored_modes["users"] if name not in users]
            if leftover_modes:
                for name in leftover_modes:
                    stored_modes["users"].pop(name, None)
                atomic_json(MODE_FILE, stored_modes)

        disk = shutil.disk_usage("/")
        memory = memory_info()
        uptime = float(Path("/proc/uptime").read_text(encoding="utf-8").split()[0])
        loads = [round(value, 2) for value in os.getloadavg()]
        used = int(network["rx"]) + int(network["tx"])

        data = {
            "version": env.get("AIO_VERSION", "unknown"),
            "generated_at": timestamp,
            "errors": errors,
            "server": {
                "ip": env["PUBLIC_IP"],
                "ipv6": secondary_ipv6(env),
                "domain": env["DOMAIN"],
                "hostname": socket.gethostname(),
                "interface": iface,
                "uptime": uptime,
                "cpu": cpu_percent(),
                "cpu_cores": os.cpu_count() or 1,
                "load": loads,
                "memory": memory,
                "disk": {
                    "total": disk.total,
                    "used": disk.used,
                    "percent": round(disk.used / disk.total * 100, 1),
                },
                "services": {
                    "Hysteria": (
                        "off" if not hy2_enabled else service_status("hysteria-server.service")
                    ),
                    "Xray": (
                        "off" if not vless_enabled else service_status("hy2-xray.service")
                    ),
                    "HY2 AIO": service_status("hy2-aio.service"),
                    "Caddy": service_status("caddy.service"),
                },
                "hy2_enabled": hy2_enabled,
                "vless_enabled": vless_enabled,
                # 端口：面板「端口设置」弹窗要显示当前值。
                # HY2 范围（端口跳跃）优先展示完整范围。
                "ports": {
                    "hy2": str(port_hop_ports(env) or env.get("HY2_PORT", "443") or ""),
                    "vless": str(xray_port(env) or ""),
                },
                # 归属地只在这里解析一次，落盘给访问资料文件复用（见 lib/access.sh）：
                # 节点名的国旗必须处处一致，CLI 那边不能自己再发一遍网络请求。
                "country_code": server_country_code(env),
                "traffic": {
                    "rx": int(network["rx"]),
                    "tx": int(network["tx"]),
                    "used": used,
                    "limit": total_limit,
                    "remain": max(total_limit - used, 0),
                    "percent": round(used / total_limit * 100, 4) if total_limit else 0,
                },
            },
            "client_mode_default": mode_label(normalize_mode(modes.get("default", {}))),
            "summary": {
                "users": len(output_users),
                "online_users": sum(1 for item in output_users if item["online"]),
                "devices": sum(item["online"] for item in output_users),
            },
            "users": output_users,
        }

        atomic_json(STATE_FILE, state)
        atomic_json(DATA_FILE, data)
        write_users_csv(output_users)
        write_history(state, data)
        if total_limit > 0:
            used_pct = used / total_limit * 100.0
            month_tag = str(state.get("month") or datetime.now(timezone.utc).strftime("%Y-%m"))
            if used_pct >= 95.0:
                notify_event(
                    "traffic_quota",
                    f"quota:{month_tag}:95",
                    "HY2 整机流量告警（95%）",
                    f"本月整机流量已使用 {used_pct:.1f}%，即将达到套餐上限。",
                    cooldown=86400.0 * 35,
                )
            elif used_pct >= 80.0:
                notify_event(
                    "traffic_quota",
                    f"quota:{month_tag}:80",
                    "HY2 整机流量提醒（80%）",
                    f"本月整机流量已使用 {used_pct:.1f}%，请注意余量。",
                    cooldown=86400.0 * 35,
                )
        if run_backup:
            now = time.time()
            if now >= BACKUP_RETRY_AFTER:
                try:
                    create_backup()
                    LAST_BACKUP_ERROR = None
                    BACKUP_RETRY_AFTER = 0.0
                except RuntimeError as error:
                    LAST_BACKUP_ERROR = str(error)
                    BACKUP_RETRY_AFTER = now + 3600
                    print(f"[hy2-aio] automatic backup failed: {error}", flush=True)
                    notify_event(
                        "backup_error",
                        "backup_error",
                        "HY2 自动备份失败",
                        f"备份出错：{error}",
                        cooldown=21600.0,
                    )
            if LAST_BACKUP_ERROR:
                errors.append(f"backup: {LAST_BACKUP_ERROR}")
                data["errors"] = errors
                atomic_json(DATA_FILE, data)
        apply_web_permissions()
        return data


def write_users_csv(users: list[dict[str, Any]]) -> None:
    temporary = USERS_CSV.with_suffix(".tmp")
    with temporary.open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.writer(file)
        writer.writerow(
            ["用户", "在线设备", "月上传字节", "月下载字节", "月合计字节",
             "历史累计字节", "最后活动", "速率模式"]
        )
        for user in users:
            writer.writerow(
                [
                    user["username"], user["online"], user["upload"], user["download"],
                    user["total"], user["lifetime_total"], user["last_active"],
                    user["mode"],
                ]
            )
    os.replace(temporary, USERS_CSV)


HISTORY_MAX_BYTES = 5 * 1024 * 1024


def rotate_history_if_needed() -> None:
    if not HISTORY_CSV.exists() or HISTORY_CSV.stat().st_size < HISTORY_MAX_BYTES:
        return
    rotated = HISTORY_CSV.with_name("history.csv.1")
    if rotated.exists():
        rotated.unlink()
    HISTORY_CSV.replace(rotated)


def write_history(state: dict[str, Any], data: dict[str, Any]) -> None:
    now = time.time()
    if now - float(state.get("last_history", 0)) < 300:
        return
    rotate_history_if_needed()
    exists = HISTORY_CSV.exists()
    with HISTORY_CSV.open("a", newline="", encoding="utf-8") as file:
        writer = csv.writer(file)
        if not exists:
            writer.writerow(
                ["时间", "整机接收", "整机发送", "整机合计", "CPU", "内存百分比",
                 "用户", "在线设备", "用户上传", "用户下载", "用户合计"]
            )
        traffic = data["server"]["traffic"]
        for user in data["users"]:
            writer.writerow(
                [
                    data["generated_at"], traffic["rx"], traffic["tx"], traffic["used"],
                    data["server"]["cpu"], data["server"]["memory"]["percent"],
                    user["username"], user["online"], user["upload"],
                    user["download"], user["total"],
                ]
            )
    state["last_history"] = now
    atomic_json(STATE_FILE, state)


from backup_ops import (
    backup_include_list as _backup_include_list,
    backup_member_readable as _backup_member_readable,
    backup_retention_days as _backup_retention_days,
    create_backup as _create_backup,
    tar_error_message,
    validate_backup_archive as _validate_backup_archive,
)


def backup_member_readable(relative: str) -> bool:
    return _backup_member_readable(BACKUP_ROOT, relative)


def backup_include_list() -> list[str]:
    return _backup_include_list(BACKUP_ROOT, BACKUP_REQUIRED_MEMBERS, BACKUP_OPTIONAL)


def validate_backup_archive(path: Path) -> None:
    _validate_backup_archive(path, BACKUP_REQUIRED_MEMBERS)


def create_backup(force: bool = False) -> Optional[Path]:
    return _create_backup(
        backup_root=BACKUP_ROOT,
        backup_dir=BACKUP_DIR,
        download_dir=DOWNLOAD_DIR,
        required_members=BACKUP_REQUIRED_MEMBERS,
        optional_members=BACKUP_OPTIONAL,
        retention_days=backup_retention_days(),
        backup_lock=BACKUP_LOCK,
        validated_cache=BACKUP_VALIDATED,
        force=force,
        runner=subprocess.run,
        validator=validate_backup_archive,
    )


def backup_retention_days() -> int:
    return _backup_retention_days(load_env())


def apply_web_permissions() -> None:
    for path in [DATA_FILE, USERS_CSV, HISTORY_CSV]:
        if path.exists():
            os.chmod(path, 0o640)
            try:
                shutil.chown(path, user="hy2-aio", group="caddy")
            except Exception:
                pass


def _unlink_quiet(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except TypeError:
        if path.exists():
            path.unlink()
    except OSError:
        pass


def request_port_change(target: str, value: str) -> bool:
    """让 root 侧执行 hy2 port（面板无权写 config.env，走 cmd 文件机制）。

    复用 hysteria 的 cmd 文件 + path unit：内容写 port:<target>:<value>，
    hysteria-control.sh 认出 port: 前缀后以 root 跑 `hy2 port`。
    返回是否在超时内完成（flag 消失 = root 侧处理完了）。
    """
    if target not in ("hy2", "vless"):
        raise ValueError(f"未知端口目标：{target}")
    value = str(value or "").strip()
    if not value:
        raise ValueError("端口值不能为空")
    # 只放行安全字符：数字、短横线（范围）
    import re as _re
    if not _re.fullmatch(r"[0-9]+(?:-[0-9]+)?", value):
        raise ValueError("端口格式无效")
    _unlink_quiet(HYSTERIA_RELOAD_FLAG)
    _unlink_quiet(PORT_RESULT_FILE)
    HYSTERIA_CMD_FILE.write_text(f"port:{target}:{value}" + chr(10), encoding="utf-8")
    HYSTERIA_RELOAD_FLAG.write_text(str(time.time()), encoding="utf-8")
    for _ in range(150):          # 最多 30 秒：改端口含重建+重启，比普通 restart 慢
        time.sleep(0.2)
        if not HYSTERIA_RELOAD_FLAG.exists():
            result_text = ""
            if PORT_RESULT_FILE.exists():
                try:
                    result_text = PORT_RESULT_FILE.read_text(encoding="utf-8").strip()
                except OSError:
                    result_text = ""
                _unlink_quiet(PORT_RESULT_FILE)
            if result_text.startswith("ERR:"):
                raise ValueError(result_text[4:].strip() or "端口变更失败")
            return True
    return False


def request_hysteria(action: str) -> None:
    """Ask root path unit to stop/start/restart hysteria-server (backend is unprivileged)."""
    if action not in ("stop", "start", "restart"):
        raise ValueError(f"未知 Hysteria 操作：{action}")
    _unlink_quiet(HYSTERIA_RELOAD_FLAG)
    HYSTERIA_CMD_FILE.write_text(action + "\n", encoding="utf-8")
    HYSTERIA_RELOAD_FLAG.write_text(str(time.time()), encoding="utf-8")
    for _ in range(75):
        time.sleep(0.2)
        if not HYSTERIA_RELOAD_FLAG.exists():
            return
    raise RuntimeError("等待 Hysteria 操作超时")


def request_restart_services() -> dict[str, Any]:
    """Ask root path unit to restart enabled proxy cores (Hysteria + Xray)."""
    _unlink_quiet(HYSTERIA_RELOAD_FLAG)
    HYSTERIA_CMD_FILE.write_text("restart-all\n", encoding="utf-8")
    HYSTERIA_RELOAD_FLAG.write_text(str(time.time()), encoding="utf-8")
    for _ in range(75):
        time.sleep(0.2)
        if not HYSTERIA_RELOAD_FLAG.exists():
            return collect(run_backup=False)
    raise RuntimeError("等待服务重启超时")


def _github_get_json(url: str) -> dict[str, Any]:
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "hy2-aio-panel",
        },
    )
    with urllib.request.urlopen(req, timeout=8) as resp:
        data = json.loads(resp.read().decode("utf-8", "replace"))
    if not isinstance(data, dict):
        raise RuntimeError("GitHub API 返回格式异常")
    return data


def check_upgrade_status(env: Optional[dict[str, str]] = None) -> dict[str, Any]:
    """Compare local version & commit SHA against GitHub latest release/ref before upgrading."""
    cfg = env if isinstance(env, dict) else load_env()
    repo = str(cfg.get("HY2_REPO") or "keiraee/hy2-allin-one").strip() or "keiraee/hy2-allin-one"
    track = str(cfg.get("HY2_TRACK_REF") or "").strip()
    current = str(cfg.get("AIO_VERSION") or "未知").strip() or "未知"
    saved_commit = str(cfg.get("HY2_REPO_SHA") or "").strip().lower()

    if track and track.lower() != "latest":
        target = track
    else:
        rel = _github_get_json(f"https://api.github.com/repos/{repo}/releases/latest")
        target = str(rel.get("tag_name") or "").strip()
        if not target:
            raise RuntimeError("未能获取最新 Release 标签")

    commit_data = _github_get_json(f"https://api.github.com/repos/{repo}/commits/{urllib.parse.quote(target)}")
    remote_commit = str(commit_data.get("sha") or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{40}", remote_commit):
        raise RuntimeError("未能获取远端提交哈希")

    m = re.match(r"^(v?\d+\.\d+\.\d+)", current)
    current_base = m.group(1).lstrip("v") if m else ""
    target_is_semver = bool(re.match(r"^v?\d+\.\d+\.\d+", target))
    if target_is_semver:
        up_to_date = bool(
            current_base
            and current_base == target.lstrip("v")
            and saved_commit
            and saved_commit == remote_commit
        )
    else:
        up_to_date = bool(saved_commit and saved_commit == remote_commit)

    return {
        "ok": True,
        "up_to_date": up_to_date,
        "current": current,
        "current_commit": saved_commit[:7] if saved_commit else "",
        "latest": target,
        "latest_commit": remote_commit[:7],
    }


def request_upgrade() -> None:
    """Ask root path unit to launch `hy2 upgrade` asynchronously."""
    _unlink_quiet(HYSTERIA_RELOAD_FLAG)
    HYSTERIA_CMD_FILE.write_text("upgrade\n", encoding="utf-8")
    HYSTERIA_RELOAD_FLAG.write_text(str(time.time()), encoding="utf-8")
    for _ in range(25):
        time.sleep(0.2)
        if not HYSTERIA_RELOAD_FLAG.exists():
            return
    raise RuntimeError("触发更新超时（root 侧未响应）")


def request_xray(action: str) -> None:
    """Ask root path unit to stop/start/restart hy2-xray (backend is unprivileged)."""
    if action not in ("stop", "start", "restart"):
        raise ValueError(f"未知 Xray 操作：{action}")
    _unlink_quiet(XRAY_RELOAD_FLAG)
    XRAY_CMD_FILE.write_text(action + "\n", encoding="utf-8")
    XRAY_RELOAD_FLAG.write_text(str(time.time()), encoding="utf-8")
    for _ in range(75):
        time.sleep(0.2)
        if not XRAY_RELOAD_FLAG.exists():
            return
    raise RuntimeError("等待 Xray 操作超时")


def restart_hysteria() -> None:
    request_hysteria("restart")


def xray_rebuild_available() -> bool:
    return XRAY_REBUILD_FILE.exists()


def rebuild_xray_config() -> None:
    if not xray_rebuild_available():
        return
    result = subprocess.run(
        [str(XRAY_REBUILD_FILE)], capture_output=True, text=True, timeout=30
    )
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or "rebuild_xray.py 执行失败")


def apply_xray_after_users(users: dict[str, Any]) -> None:
    if not xray_rebuild_available():
        return
    if not has_enabled_users(users):
        request_xray("stop")
        return
    if xray_is_off():
        return
    request_xray("restart")


def apply_hysteria_after_users(users: dict[str, Any]) -> None:
    if not has_enabled_users(users):
        set_hy2_off()
        request_hysteria("stop")
        return
    if hy2_is_off():
        return
    restart_hysteria()


def hy2_turn_off() -> dict[str, Any]:
    set_hy2_off()
    request_hysteria("stop")
    return collect()


def hy2_turn_on() -> dict[str, Any]:
    users = load_users()
    if not has_enabled_users(users):
        raise ValueError("请先启用至少一个用户")
    set_hy2_on()
    try:
        result = subprocess.run(
            [str(REBUILD_FILE)], capture_output=True, text=True, timeout=30
        )
        if result.returncode != 0:
            raise RuntimeError(result.stderr.strip() or "rebuild_config.py 执行失败")
    except Exception:
        set_hy2_off()
        raise
    request_hysteria("restart")
    return collect()


def xray_turn_off() -> dict[str, Any]:
    set_xray_off()
    request_xray("stop")
    return collect()


def xray_turn_on() -> dict[str, Any]:
    users = load_users()
    if not has_enabled_users(users):
        raise ValueError("请先启用至少一个用户")
    set_xray_on()
    try:
        rebuild_xray_config()
    except Exception:
        set_xray_off()
        raise
    request_xray("restart")
    return collect()


from activity import (
    CLIENT_ADDR_KEYS,
    CLIENT_IP_MAX,
    DEST_MAX_PER_USER,
    LOG_ISO_RE,
    TRAFFIC_HISTORY_DAYS,
    USERNAME_PATTERN,
    apply_seen_time,
    canonical_username as _canonical_username,
    client_ips_for_user as _client_ips_for_user,
    history_files as _history_files,
    hysteria_connect_log_lines,
    is_ip_host,
    is_plausible_host,
    live_streams_from_payload,
    load_user_history_rows as _load_user_history_rows,
    mapping_get_ci as _mapping_get_ci,
    nested_bucket_ci as _nested_bucket_ci,
    normalize_streams_payload,
    parse_history_time,
    parse_hysteria_connect_line,
    prune_client_ips,
    record_client_ip,
    remember_client_ips as _remember_client_ips,
    remember_log_destinations as _remember_log_destinations,
    remember_user_streams as _remember_user_streams,
    resolve_online_devices,
    root_host,
    series_from_history,
    session_stats_from_logs as _session_stats_from_logs,
    sites_from_state,
    split_host_port,
    stamp_from_log_line,
    stream_client_addr,
    stream_target,
    update_active_sessions,
)


def registered_usernames() -> dict[str, Any]:
    try:
        users = load_users()
    except Exception:
        return {}
    return users if isinstance(users, dict) else {}


def canonical_username(name: str, users: Optional[dict[str, Any]] = None) -> str:
    roster = users if isinstance(users, dict) else registered_usernames()
    return _canonical_username(name, roster)


def mapping_get_ci(
    mapping: Any, username: str, users: Optional[dict[str, Any]] = None
) -> Any:
    roster = users if isinstance(users, dict) else registered_usernames()
    return _mapping_get_ci(mapping, username, roster)


def nested_bucket_ci(
    mapping: Any, username: str, users: Optional[dict[str, Any]] = None
) -> dict[str, Any]:
    roster = users if isinstance(users, dict) else registered_usernames()
    return _nested_bucket_ci(mapping, username, roster)


def session_stats_from_logs(log_lines: list[str], username: str) -> dict[str, Any]:
    return _session_stats_from_logs(log_lines, username, registered_usernames())


def remember_log_destinations(
    state: dict[str, Any], log_lines: list[str], timestamp: str
) -> None:
    _remember_log_destinations(state, log_lines, timestamp, registered_usernames())


def remember_client_ips(
    state: dict[str, Any],
    streams: list[Any],
    log_lines: list[str],
    timestamp: str,
) -> None:
    _remember_client_ips(state, streams, log_lines, timestamp, registered_usernames())


def client_ips_for_user(state: Any, username: str) -> list[dict[str, str]]:
    return _client_ips_for_user(state, username, registered_usernames())


def remember_user_streams(
    state: dict[str, Any], streams: list[Any], timestamp: str
) -> None:
    _remember_user_streams(state, streams, timestamp, registered_usernames())


def live_streams_for_user(username: str) -> list[dict[str, Any]]:
    if hy2_is_off():
        return []
    try:
        env = load_env()
        payload = hysteria_api(
            "/dump/streams", env.get("API_SECRET", ""), attempts=1, delay=0.1
        )
    except Exception:
        return []
    return live_streams_from_payload(payload, username, registered_usernames())


def sites_for_user(username: str) -> list[dict[str, Any]]:
    return sites_from_state(read_json(STATE_FILE, {}), username, registered_usernames())


def history_files() -> list[Path]:
    return _history_files(HISTORY_CSV)


def load_user_history_rows(username: str) -> list[tuple[datetime, int, int]]:
    return _load_user_history_rows(HISTORY_CSV, username)


IP_GEO_CACHE_TTL = 86400.0
IP_GEO_FAILURE_TTL = 600.0
IP_GEO_CACHE_MAX = 512
_IP_GEO_LOCK = threading.Lock()
_IP_GEO_CACHE: dict[str, tuple[str, float]] = {}


_LAN_NETWORKS = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("fc00::/7"),
    ipaddress.ip_network("fe80::/10"),
)


def classify_non_global_ip(ip: str) -> Optional[str]:
    """非公网 IP 直接本地分类，避免无谓外网查询（也避免测试用 TEST-NET 触发联网）。"""
    text = str(ip or "").strip()
    if not text:
        return ""
    try:
        addr = ipaddress.ip_address(text)
    except ValueError:
        return ""
    if addr.is_loopback:
        return "本机回环"
    if any(addr.version == net.version and addr in net for net in _LAN_NETWORKS):
        return "局域网"
    if not addr.is_global:
        return ""
    return None


_CN_ISP_MAP = (
    (("china telecom", "chinanet", "chinatelecom", "电信"), "电信"),
    (("china unicom", "cnc group", "china169", "unicom", "联通"), "联通"),
    (("china mobile", "cmnet", "cmcc", "移动"), "移动"),
    (("china broadnet", "cbn", "广电"), "广电"),
    (("cernet", "cstnet", "教育网"), "教育网"),
    (("alibaba", "aliyun", "阿里云"), "阿里云"),
    (("tencent", "腾讯云"), "腾讯云"),
    (("huawei", "华为云"), "华为云"),
    (("amazon", "aws"), "AWS"),
    (("google",), "Google Cloud"),
    (("cloudflare",), "Cloudflare"),
    (("oracle",), "Oracle Cloud"),
    (("digitalocean",), "DigitalOcean"),
    (("vultr", "choopa"), "Vultr"),
    (("linode", "akamai"), "Linode"),
    (("microsoft", "azure"), "Azure"),
)
_HOSTING_ISPS = {
    "阿里云",
    "腾讯云",
    "华为云",
    "AWS",
    "Google Cloud",
    "Cloudflare",
    "Oracle Cloud",
    "DigitalOcean",
    "Vultr",
    "Linode",
    "Azure",
}
_CN_RESIDENTIAL_ISPS = {"电信", "联通", "移动", "广电"}


def normalize_ip_isp(isp: str) -> str:
    """将常见中英文运营商归一为简洁中文/云厂商简称，避免冗长英文后缀。"""
    text = str(isp or "").strip()
    if not text:
        return ""
    lower = text.lower()
    for keywords, label in _CN_ISP_MAP:
        if any(key in lower for key in keywords):
            return label
    # 已经是纯中文短运营商名时保留，其余生僻英文 ISP 不展示
    if re.fullmatch(r"[\u4e00-\u9fff]{2,8}", text):
        return text
    return ""


def classify_ip_network_type(
    country_code: str,
    isp_label: str,
    mobile: bool = False,
    hosting: bool = False,
) -> str:
    if mobile:
        return "蜂窝"
    if hosting or isp_label in _HOSTING_ISPS:
        return "机房"
    if str(country_code or "").upper() == "CN" and isp_label in _CN_RESIDENTIAL_ISPS:
        return "家宽"
    return ""


def format_ip_location(
    country_code: str = "",
    country: str = "",
    region: str = "",
    city: str = "",
    district: str = "",
    isp: str = "",
    mobile: bool = False,
    hosting: bool = False,
) -> str:
    parts: list[str] = []
    for piece in (country, region, city, district):
        cleaned = str(piece or "").strip()
        if cleaned and cleaned not in parts:
            parts.append(cleaned)
    place = " ".join(parts)
    flag = country_code_to_flag(country_code)
    if flag and place:
        place = f"{flag} {place}"
    elif flag:
        place = flag

    isp_label = normalize_ip_isp(isp)
    net_type = classify_ip_network_type(country_code, isp_label, mobile=mobile, hosting=hosting)
    tags = [tag for tag in (place, isp_label, net_type) if tag]
    return " · ".join(tags)


def fetch_cn_ip_detail(ip: str, timeout: float = 1.5) -> dict[str, str]:
    """补充查询中国大陆 IP 的省/市/区县与中文运营商（参考 ping0 粒度）。"""
    url = f"https://whois.pconline.com.cn/ipJson.jsp?ip={urllib.parse.quote(ip, safe=':')}&json=true"
    request = urllib.request.Request(url, headers={"User-Agent": "hy2-aio"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read().decode("gb18030", errors="replace").strip()
            data = json.loads(raw)
    except Exception:
        return {}
    if not isinstance(data, dict) or data.get("err"):
        return {}
    province = str(data.get("pro") or "").strip().rstrip("省市")
    city = str(data.get("city") or "").strip().rstrip("市")
    district = str(data.get("region") or "").strip()
    addr = str(data.get("addr") or "").strip()
    isp = ""
    if " " in addr:
        isp = addr.rsplit(" ", 1)[-1].strip()
    return {
        "region": province,
        "city": city,
        "district": district,
        "isp": isp,
    }


def fetch_ip_locations_batch(ips: list[str], timeout: float = 2.5) -> dict[str, str]:
    """通过 ip-api.com 批量接口一次查询多个公网 IP 的中文归属地、运营商与网络类型。"""
    if not ips:
        return {}
    url = (
        "http://ip-api.com/batch?lang=zh-CN"
        "&fields=status,query,country,countryCode,regionName,city,district,isp,mobile,hosting"
    )
    payload = json.dumps(ips[:100]).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=payload,
        headers={
            "Content-Type": "application/json",
            "User-Agent": "hy2-aio",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            rows = json.loads(response.read().decode("utf-8", errors="replace"))
    except Exception:
        return {}
    if not isinstance(rows, list):
        return {}
    parsed_rows: list[dict[str, Any]] = []
    cn_targets: list[str] = []
    for row in rows:
        if not isinstance(row, dict) or row.get("status") != "success":
            continue
        query = str(row.get("query") or "").strip()
        if not query:
            continue
        cc = str(row.get("countryCode") or "").strip().upper()
        parsed_rows.append(
            {
                "query": query,
                "cc": cc,
                "country": str(row.get("country") or "").strip(),
                "region": str(row.get("regionName") or "").strip(),
                "city": str(row.get("city") or "").strip(),
                "district": str(row.get("district") or "").strip(),
                "isp": str(row.get("isp") or "").strip(),
                "mobile": bool(row.get("mobile")),
                "hosting": bool(row.get("hosting")),
            }
        )
        if cc == "CN" and len(cn_targets) < 10 and query not in cn_targets:
            cn_targets.append(query)

    # 国内 IP 并发补查国内库（太平洋 IP 库），避免串行阻塞拖慢「流量分析」弹窗
    cn_details: dict[str, dict[str, str]] = {}
    if cn_targets:
        if len(cn_targets) == 1:
            cn_details[cn_targets[0]] = fetch_cn_ip_detail(cn_targets[0])
        else:
            with ThreadPoolExecutor(max_workers=min(6, len(cn_targets))) as pool:
                futures = {pool.submit(fetch_cn_ip_detail, ip): ip for ip in cn_targets}
                for fut, ip in futures.items():
                    try:
                        cn_details[ip] = fut.result(timeout=2.0) or {}
                    except Exception:
                        cn_details[ip] = {}

    resolved: dict[str, str] = {}
    for item in parsed_rows:
        query = item["query"]
        region = item["region"]
        city = item["city"]
        district = item["district"]
        isp = item["isp"]
        detail = cn_details.get(query)
        if detail:
            if detail.get("region"):
                region = detail["region"]
            if detail.get("city"):
                city = detail["city"]
            if detail.get("district"):
                district = detail["district"]
            if detail.get("isp"):
                isp = detail["isp"]
        loc = format_ip_location(
            country_code=item["cc"],
            country=item["country"],
            region=region,
            city=city,
            district=district,
            isp=isp,
            mobile=item["mobile"],
            hosting=item["hosting"],
        )
        if loc:
            resolved[query] = loc
    return resolved


def fetch_ip_location_fallback(ip: str, timeout: float = 2.0) -> str:
    """批量接口不可用时的单 IP 兜底查询。"""
    url = f"https://ipwho.is/{urllib.parse.quote(ip, safe=':')}"
    request = urllib.request.Request(url, headers={"User-Agent": "hy2-aio"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            data = json.loads(response.read().decode("utf-8", errors="replace"))
    except Exception:
        return ""
    if not isinstance(data, dict) or data.get("success") is False:
        return ""
    connection = data.get("connection") if isinstance(data.get("connection"), dict) else {}
    return format_ip_location(
        country_code=str(data.get("country_code") or ""),
        country=str(data.get("country") or ""),
        region=str(data.get("region") or ""),
        city=str(data.get("city") or ""),
        isp=str(connection.get("isp") or connection.get("org") or ""),
    )


_SUB_CLIENTS_LOCK = threading.Lock()
SUB_CLIENT_MAX = 8


def parse_subscription_client(user_agent: str) -> tuple[str, str]:
    """从订阅请求 User-Agent 推断客户端名称与设备平台。"""
    ua = str(user_agent or "").strip()
    if not ua:
        return "未知客户端", ""
    low = ua.lower()

    platform = ""
    if "android" in low:
        platform = "Android 手机"
    elif "ipad" in low:
        platform = "iPad"
    elif any(k in low for k in ("iphone", "ios")):
        platform = "iOS 设备"
    elif any(k in low for k in ("macintosh", "mac os", "macos", "darwin")):
        platform = "macOS 电脑"
    elif "windows" in low or "win64" in low or "win32" in low:
        platform = "Windows 电脑"
    elif "linux" in low:
        platform = "Linux"

    rules = (
        ("clashmetaforandroid", "ClashMetaForAndroid", "Android 手机"),
        ("clashforandroid", "ClashForAndroid", "Android 手机"),
        ("v2rayng", "v2rayNG", "Android 手机"),
        ("nekoboxforandroid", "NekoBox", "Android 手机"),
        ("sagernet", "SagerNet", "Android 手机"),
        ("surfboard", "Surfboard", "Android 手机"),
        ("husi", "husi", "Android 手机"),
        ("exclave", "Exclave", "Android 手机"),
        ("shadowrocket", "Shadowrocket", "iOS 设备"),
        ("quantumult", "Quantumult X", "iOS 设备"),
        ("loon", "Loon", "iOS 设备"),
        ("stash", "Stash", "Apple 设备"),
        ("surge", "Surge", "Apple 设备"),
        ("clashx", "ClashX", "macOS 电脑"),
        ("clash-verge", "Clash Verge", "电脑端"),
        ("clash verge", "Clash Verge", "电脑端"),
        ("flclash", "FlClash", "多端"),
        ("v2rayn", "v2rayN", "Windows 电脑"),
        ("hiddify", "Hiddify", "多端"),
        ("karing", "Karing", "多端"),
        ("sfi", "sing-box", "iOS 设备"),
        ("sfm", "sing-box", "macOS 电脑"),
        ("sfa", "sing-box", "Android 手机"),
        ("sing-box", "sing-box", ""),
        ("mihomo", "Mihomo", ""),
        ("clash.meta", "Clash Meta", ""),
        ("clash", "Clash", ""),
        ("curl/", "curl", "命令行"),
        ("wget/", "wget", "命令行"),
        ("mozilla/", "浏览器", ""),
    )
    for needle, name, default_platform in rules:
        if needle in low:
            return name, platform or default_platform

    token = ua.split("/", 1)[0].split(" ", 1)[0].strip()
    return (token[:24] or "未知客户端"), platform


def subscription_ip_key(ip: str) -> str:
    """将客户端 IP 归并到网段指纹（IPv4 /24、IPv6 /48）：
    既区分不同网络/不同用户的同款客户端，又容忍同一宽带/CGNAT 末段 IP 漂移。
    """
    text = str(ip or "").strip()
    if not text:
        return ""
    try:
        addr = ipaddress.ip_address(text)
    except ValueError:
        return text
    if addr.version == 4:
        return str(ipaddress.ip_network(f"{addr}/24", strict=False))
    return str(ipaddress.ip_network(f"{addr}/48", strict=False))


_PROXY_OR_CLI_UA_TOKENS = (
    "clash",
    "mihomo",
    "shadowrocket",
    "quantumult",
    "loon",
    "stash",
    "surge",
    "v2ray",
    "sing-box",
    "sfi",
    "sfm",
    "sfa",
    "nekobox",
    "sagernet",
    "surfboard",
    "husi",
    "exclave",
    "hiddify",
    "karing",
    "flclash",
    "happ",
    "v2raytun",
    "kitsunebi",
    "nekoray",
    "curl/",
    "wget/",
)
_CHAT_PREVIEW_UA_TOKENS = (
    "micromessenger",
    "telegrambot",
    "whatsapp",
    "discordbot",
    "slackbot",
    "qq/",
    "weibo",
    "dingtalk",
    "lark",
    "feishu",
)


def _header_ci(headers: Any, name: str) -> str:
    if headers is None or not hasattr(headers, "get"):
        return ""
    val = headers.get(name)
    if val is None and isinstance(headers, dict):
        low = name.lower()
        for k, v in headers.items():
            if str(k).lower() == low:
                val = v
                break
    return str(val or "").strip()


def is_browser_subscription_request(headers: Any) -> bool:
    """识别浏览器直接访问或聊天软件链接预览，避免泄露配置或误占导入名额。"""
    if headers is None or not hasattr(headers, "get"):
        return False
    ua_low = _header_ci(headers, "User-Agent").lower()
    if any(token in ua_low for token in _PROXY_OR_CLI_UA_TOKENS):
        return False
    sec_fetch_dest = _header_ci(headers, "Sec-Fetch-Dest").lower()
    sec_fetch_mode = _header_ci(headers, "Sec-Fetch-Mode").lower()
    if sec_fetch_dest == "document" or sec_fetch_mode == "navigate":
        return True
    accept_low = _header_ci(headers, "Accept").lower()
    if "text/html" in accept_low:
        return True
    if any(token in ua_low for token in _CHAT_PREVIEW_UA_TOKENS):
        return True
    return False


def subscription_browser_guide_html() -> bytes:
    """浏览器打开订阅链接时展示的简洁引导页，不下发任何节点配置或凭据。"""
    html = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex,nofollow">
<title>请使用代理客户端导入订阅</title>
<style>
  :root{color-scheme:light dark;--bg:#f7f7f6;--card:#fff;--line:#e4e4e1;--text:#111;--muted:#5c5c59;--accent:#2a78d6}
  @media(prefers-color-scheme:dark){:root{--bg:#111;--card:#181818;--line:#2a2a29;--text:#ececea;--muted:#a3a3a0;--accent:#3987e5}}
  *{box-sizing:border-box}
  body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;padding:20px;background:var(--bg);color:var(--text);font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;line-height:1.6}
  .card{width:min(440px,100%);background:var(--card);border:1px solid var(--line);border-radius:10px;padding:24px}
  h1{margin:0 0 10px;font-size:18px}
  p{margin:0 0 14px;font-size:14px;color:var(--muted)}
  .btn{display:inline-flex;align-items:center;justify-content:center;padding:9px 16px;border:0;border-radius:6px;background:var(--accent);color:#fff;font-size:14px;font-weight:600;cursor:pointer}
  .btn:active{opacity:.88}
  .tip{margin-top:12px;font-size:12.5px;color:var(--muted)}
</style>
</head>
<body>
  <main class="card">
    <h1>请使用代理客户端导入订阅</h1>
    <p>请复制当前页面链接到 <strong>Clash / Shadowrocket / sing-box / v2rayNG</strong> 中导入使用。</p>
    <p>为防止误点消耗名额，浏览器或聊天软件直接打开不会下发节点配置，也不会占用导入设备名额。</p>
    <button id="copyBtn" class="btn" type="button">复制订阅链接</button>
    <div id="tip" class="tip" aria-live="polite"></div>
  </main>
  <script>
  (function(){
    var btn=document.getElementById("copyBtn"),tip=document.getElementById("tip");
    btn.onclick=function(){
      var url=window.location.href;
      function done(){tip.textContent="已复制订阅链接，请到代理客户端粘贴导入。"}
      if(navigator.clipboard&&navigator.clipboard.writeText){
        navigator.clipboard.writeText(url).then(done,fallback);
      }else{fallback()}
      function fallback(){
        var ta=document.createElement("textarea");
        ta.value=url;ta.style.position="fixed";ta.style.opacity="0";
        document.body.appendChild(ta);ta.select();
        try{document.execCommand("copy");done();}catch(e){tip.textContent="请手动复制浏览器地址栏链接。";}
        document.body.removeChild(ta);
      }
    };
  })();
  </script>
</body>
</html>
"""
    return html.encode("utf-8")


def extract_subscription_hwid(headers: Any) -> dict[str, str]:
    """解析现代代理客户端（Happ/FlClash/Karing/Hiddify 等）上报的 X-HWID 硬件指纹头。"""
    if headers is None or not hasattr(headers, "get"):
        return {"hwid": "", "os": "", "model": ""}

    def _get_ci(name: str) -> str:
        val = headers.get(name)
        if val is None and isinstance(headers, dict):
            low = name.lower()
            for k, v in headers.items():
                if str(k).lower() == low:
                    val = v
                    break
        return str(val or "").strip()

    hwid = _get_ci("X-HWID")[:128]
    dev_os = _get_ci("X-Device-OS")[:40]
    dev_model = _get_ci("X-Device-Model")[:60]
    return {"hwid": hwid, "os": dev_os, "model": dev_model}


def _platform_from_hwid(dev_os: str, dev_model: str, fallback: str) -> str:
    os_low = dev_os.lower()
    os_label = ""
    if "ios" in os_low or "iphone" in os_low:
        os_label = "iOS"
    elif "ipad" in os_low:
        os_label = "iPad"
    elif "android" in os_low:
        os_label = "Android"
    elif "mac" in os_low or "darwin" in os_low:
        os_label = "macOS"
    elif "win" in os_low:
        os_label = "Windows"
    elif "linux" in os_low:
        os_label = "Linux"
    elif dev_os:
        os_label = dev_os

    if dev_model and os_label and os_label.lower() not in dev_model.lower():
        return f"{os_label} · {dev_model}"
    if dev_model:
        return dev_model
    if os_label:
        return os_label
    return fallback


_UA_DEVICE_MODEL_RE = re.compile(
    r"\b(?:(?:iPhone|iPad|iPod|Mac)\d+,\d+|Build/[A-Za-z0-9._-]+)\b",
    re.IGNORECASE,
)


def _extract_device_model(ua: str) -> str:
    """提取 UA 中的具体硬件型号标识（如 iphone18,3、mac15,6、build/xxx），无则返回空。"""
    match = _UA_DEVICE_MODEL_RE.search(str(ua or "").strip())
    return match.group(0).lower() if match else ""


def _is_loopback_ip(ip: str) -> bool:
    raw = str(ip or "").strip()
    if not raw:
        return False
    try:
        return ipaddress.ip_address(raw).is_loopback
    except ValueError:
        return False


def _sub_entry_status(row: dict[str, Any]) -> str:
    """归一化订阅访问记录状态：ok（下发成功，占名额）/ blocked（被拒，不占）/ browser（未下发，不占）。"""
    status = str(row.get("status") or "").strip().lower()
    if status in ("ok", "blocked", "browser"):
        return status
    client_name = str(row.get("client") or "").strip()
    ua = str(row.get("ua") or "").strip()
    if row.get("browser") or _is_legacy_browser_sub_entry(client_name, ua):
        return "browser"
    return "ok"


def record_subscription_client(
    username: str,
    user_agent: str,
    ip: str,
    headers: Any = None,
    is_browser: bool = False,
    status: str = "",
    reason: str = "",
) -> None:
    """记录用户拉取/访问订阅的客户端记录（ok 计入导入名额，blocked/browser 单独保留不挤占名额）。"""
    username = str(username or "").strip()
    if not username:
        return
    client_name, platform = parse_subscription_client(user_agent)
    hwid_info = extract_subscription_hwid(headers)
    hwid = hwid_info["hwid"]
    platform = _platform_from_hwid(hwid_info["os"], hwid_info["model"], platform)
    ip_clean = str(ip or "").strip()
    net_key = subscription_ip_key(ip_clean)
    now = iso_now()
    clean_status = str(status or "").strip().lower()
    if clean_status in ("ok", "blocked", "browser"):
        entry_status = clean_status
    elif is_browser or _is_legacy_browser_sub_entry(client_name, user_agent):
        entry_status = "browser"
    else:
        entry_status = "ok"
    entry_reason = str(reason or "").strip()[:40]
    if entry_status == "browser" and not entry_reason:
        entry_reason = "未下发配置"
    entry = {
        "client": client_name,
        "platform": platform,
        "ua": str(user_agent or "").strip()[:160],
        "ip": ip_clean,
        "net": net_key,
        "hwid": hwid,
        "last_seen": now,
        "status": entry_status,
        "reason": entry_reason,
        "browser": entry_status == "browser",
    }
    with _SUB_CLIENTS_LOCK:
        store = read_json(SUB_CLIENTS_FILE, {})
        if not isinstance(store, dict):
            store = {}
        rows = store.get(username)
        if not isinstance(rows, list):
            rows = []

        dev_model = _extract_device_model(entry["ua"])

        def _same_device(row: dict[str, Any]) -> bool:
            row_status = _sub_entry_status(row)
            # 之前被拒的同一台设备后续成功导入时，顺便替掉旧的失败记录
            if row_status != entry_status and not (entry_status == "ok" and row_status == "blocked"):
                return False
            row_hwid = str(row.get("hwid") or "").strip()
            if hwid:
                return bool(row_hwid) and row_hwid == hwid
            if row_hwid:
                return False
            row_model = _extract_device_model(str(row.get("ua") or ""))
            if dev_model and row_model:
                return str(row.get("client") or "") == client_name and row_model == dev_model
            row_net = str(row.get("net") or "") or subscription_ip_key(str(row.get("ip") or ""))
            return (
                str(row.get("client") or "") == client_name
                and str(row.get("platform") or "") == platform
                and row_net == net_key
            )

        updated = [
            row
            for row in rows
            if isinstance(row, dict) and not _same_device(row)
        ]
        updated.insert(0, entry)
        ok_rows = [row for row in updated if _sub_entry_status(row) == "ok"][:SUB_CLIENT_MAX]
        other_rows = [row for row in updated if _sub_entry_status(row) != "ok"][:SUB_CLIENT_MAX]
        merged = ok_rows + other_rows
        merged.sort(key=lambda row: str(row.get("last_seen") or ""), reverse=True)
        store[username] = merged
        atomic_json(SUB_CLIENTS_FILE, store)
        try:
            os.chmod(SUB_CLIENTS_FILE, 0o640)
        except OSError:
            pass


def _is_legacy_browser_sub_entry(client_name: str, ua: str) -> bool:
    """识别历史或显式标记的浏览器/聊天预览记录（仍不计入设备限额，但在面板展示中保留）。"""
    if client_name == "浏览器":
        return True
    ua_low = str(ua or "").lower()
    if not ua_low:
        return False
    if any(token in ua_low for token in _PROXY_OR_CLI_UA_TOKENS):
        return False
    return "mozilla/" in ua_low or any(token in ua_low for token in _CHAT_PREVIEW_UA_TOKENS)


def subscription_clients_for_user(
    username: str, *, include_browser: bool = False, include_all: bool = False
) -> list[dict[str, Any]]:
    store = read_json(SUB_CLIENTS_FILE, {})
    if not isinstance(store, dict):
        return []
    rows = store.get(username)
    if not isinstance(rows, list):
        return []
    show_all = bool(include_all)
    show_browser = show_all or bool(include_browser)
    max_items = SUB_CLIENT_MAX * 2 if (show_all or show_browser) else SUB_CLIENT_MAX
    result: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        client_name = str(row.get("client") or "").strip()
        ua = str(row.get("ua") or "").strip()
        entry_status = _sub_entry_status(row)
        if entry_status == "blocked" and not show_all:
            continue
        if entry_status == "browser" and not show_browser:
            continue
        platform = str(row.get("platform") or "").strip()
        if not platform and ua:
            parsed_name, parsed_plat = parse_subscription_client(ua)
            client_name = client_name or parsed_name
            platform = parsed_plat
        if not client_name:
            continue
        result.append(
            {
                "client": client_name,
                "platform": platform,
                "ua": ua,
                "ip": str(row.get("ip") or "").strip(),
                "net": str(row.get("net") or "").strip(),
                "hwid": str(row.get("hwid") or "").strip(),
                "last_seen": str(row.get("last_seen") or "").strip(),
                "status": entry_status,
                "reason": str(row.get("reason") or "").strip(),
                "browser": entry_status == "browser",
            }
        )
        if len(result) >= max_items:
            break
    return result


def parse_device_limit(raw: Any, label: str = "设备上限") -> int:
    """解析设备数量上限：0 或空表示不限，允许 0..99。"""
    if raw is None or raw == "":
        return 0
    if isinstance(raw, bool):
        raise ValueError(f"{label}需为 0（不限）到 99 的整数")
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError) as error:
        raise ValueError(f"{label}需为 0（不限）到 99 的整数") from error
    if value < 0 or value > 99:
        raise ValueError(f"{label}需为 0（不限）到 99 的整数")
    return value


def user_max_sub_devices(info: Any) -> int:
    if not isinstance(info, dict):
        return 0
    try:
        value = int(info.get("max_sub_devices") or 0)
    except (TypeError, ValueError):
        return 0
    return max(0, min(value, 99))


def user_max_online_devices(info: Any) -> int:
    if not isinstance(info, dict):
        return 0
    try:
        value = int(info.get("max_online_devices") or 0)
    except (TypeError, ValueError):
        return 0
    return max(0, min(value, 99))


def parse_monthly_gb_limit(raw: Any) -> float:
    """解析单用户月流量上限（十进制 GB）：0 或空表示不限，允许 0..100000。"""
    if raw is None or raw == "":
        return 0
    if isinstance(raw, bool):
        raise ValueError("月流量上限需为 0（不限）到 100000 的数字")
    try:
        value = float(str(raw).strip())
    except (TypeError, ValueError) as error:
        raise ValueError("月流量上限需为 0（不限）到 100000 的数字") from error
    if not math.isfinite(value) or value < 0 or value > 100000:
        raise ValueError("月流量上限需为 0（不限）到 100000 的数字")
    rounded = round(value, 2)
    return int(rounded) if rounded == int(rounded) else rounded


def user_max_monthly_gb(info: Any) -> float:
    if not isinstance(info, dict):
        return 0
    try:
        value = float(info.get("max_monthly_gb") or 0)
    except (TypeError, ValueError):
        return 0
    if not math.isfinite(value) or value <= 0:
        return 0
    rounded = round(min(value, 100000.0), 2)
    return int(rounded) if rounded == int(rounded) else rounded


def user_monthly_limit_bytes(info: Any) -> int:
    gb = user_max_monthly_gb(info)
    return int(round(gb * 1_000_000_000)) if gb > 0 else 0


def evaluate_user_traffic_quotas(
    users: dict[str, Any], output_users: list[dict[str, Any]]
) -> tuple[list[tuple[str, float]], list[str]]:
    """检查单用户月流量是否超额（需自动禁用）或次月/调高限额后可自动恢复。"""
    totals = {str(item.get("username", "")): int(item.get("total") or 0) for item in output_users}
    exceeded: list[tuple[str, float]] = []
    restore: list[str] = []
    for username, info in users.items():
        if not isinstance(info, dict):
            continue
        limit_bytes = user_monthly_limit_bytes(info)
        total = totals.get(username, 0)
        disabled = user_is_disabled(info)
        quota_disabled = bool(info.get("quota_disabled", False))
        if not disabled and limit_bytes > 0 and total >= limit_bytes:
            exceeded.append((username, user_max_monthly_gb(info)))
        elif disabled and quota_disabled and (limit_bytes == 0 or total < limit_bytes):
            restore.append(username)
    return exceeded, restore


def _apply_user_quota_transitions(
    exceeded: list[tuple[str, float]], restore: list[str], month_tag: str
) -> None:
    """后台执行超额禁用或次月自动恢复，避免在 collect() 持锁期间重入 LOCK。"""
    kick_names: list[str] = []
    apply_needed = False

    def _mutate(users: dict[str, Any]) -> None:
        for username, _gb in exceeded:
            info = users.get(username)
            if isinstance(info, dict) and not user_is_disabled(info):
                info["disabled"] = True
                info["quota_disabled"] = True
                kick_names.append(username)
        for username in restore:
            info = users.get(username)
            if isinstance(info, dict) and user_is_disabled(info) and info.get("quota_disabled"):
                info["disabled"] = False
                info["quota_disabled"] = False

    try:
        snapshot = mutate_users(_mutate, apply_hysteria=True)
        apply_needed = bool(snapshot.get("apply_pending", False))
    except Exception as error:
        print(f"[hy2-aio] user quota transition failed: {error}", flush=True)
        return

    if apply_needed:
        try:
            _apply_services()
        except Exception as error:
            print(f"[hy2-aio] quota transition apply failed: {error}", flush=True)
    for username, gb in exceeded:
        if username in kick_names:
            kick_user_safely(username)
            notify_event(
                "traffic_quota",
                f"user_quota:{month_tag}:{username}",
                "HY2 用户流量超限",
                f"用户 {username} 本月流量已达上限（{gb} GB），已自动禁用并踢下线。",
                cooldown=86400.0 * 35,
            )
    if restore:
        print(f"[hy2-aio] user quota restored for new cycle: {', '.join(restore)}", flush=True)
    _collect_after_mutation()


def schedule_user_quota_transitions(
    exceeded: list[tuple[str, float]], restore: list[str], month_tag: str
) -> None:
    threading.Thread(
        target=_apply_user_quota_transitions,
        args=(list(exceeded), list(restore), month_tag),
        daemon=True,
        name="hy2-aio-user-quota",
    ).start()


def reset_subscription_clients(username: str) -> None:
    username = str(username or "").strip()
    if not username:
        return
    with _SUB_CLIENTS_LOCK:
        if not SUB_CLIENTS_FILE.exists():
            return
        store = read_json(SUB_CLIENTS_FILE, {})
        if isinstance(store, dict) and username in store:
            store.pop(username, None)
            atomic_json(SUB_CLIENTS_FILE, store)
            try:
                os.chmod(SUB_CLIENTS_FILE, 0o640)
            except OSError:
                pass


def reset_all_subscription_clients() -> int:
    """清空所有用户的已导入订阅设备记录，返回原本有记录的用户数。"""
    with _SUB_CLIENTS_LOCK:
        if not SUB_CLIENTS_FILE.exists():
            return 0
        store = read_json(SUB_CLIENTS_FILE, {})
        cleared = len(store) if isinstance(store, dict) else 0
        atomic_json(SUB_CLIENTS_FILE, {})
        try:
            os.chmod(SUB_CLIENTS_FILE, 0o640)
        except OSError:
            pass
        return cleared


def check_subscription_device_limit(
    username: str,
    info: dict[str, Any],
    user_agent: str,
    ip: str = "",
    headers: Any = None,
    *,
    server_ip: str = "",
    server_ips: Optional[list[str]] = None,
) -> Optional[str]:
    """校验订阅导入设备上限（方案 A）：有 X-HWID 优先按硬件指纹识别，其次匹配具体型号 UA / 本机代理续期，否则按 (客户端, 平台, IP 网段)。"""
    limit = user_max_sub_devices(info)
    if limit <= 0:
        return None
    client_name, platform = parse_subscription_client(user_agent)
    hwid_info = extract_subscription_hwid(headers)
    hwid = hwid_info["hwid"]
    platform = _platform_from_hwid(hwid_info["os"], hwid_info["model"], platform)
    dev_model = _extract_device_model(user_agent)
    ip_clean = normalize_ip(str(ip or ""))
    known_server_ips: set[str] = set()
    for cand in [server_ip, *(server_ips or [])]:
        norm = normalize_ip(str(cand or ""))
        if norm:
            known_server_ips.add(norm)
    via_self_proxy = bool(ip_clean and ip_clean in known_server_ips)
    net_key = subscription_ip_key(ip_clean)
    existing = subscription_clients_for_user(username)
    for row in existing:
        row_hwid = str(row.get("hwid") or "").strip()
        if hwid:
            if row_hwid and row_hwid == hwid:
                return None
            continue
        if row_hwid:
            continue
        row_model = _extract_device_model(str(row.get("ua") or ""))
        if dev_model and row_model:
            if row.get("client") == client_name and row_model == dev_model:
                return None
            continue
        row_net = str(row.get("net") or "") or subscription_ip_key(str(row.get("ip") or ""))
        if row.get("client") == client_name and row.get("platform") == platform:
            if row_net == net_key or via_self_proxy:
                return None
    if len(existing) >= limit:
        return f"已达到允许导入设备上限（{limit} 台），请联系管理员调整上限或重置已记录设备"
    return None


SUB_LIMIT_NOTIFY_COOLDOWN = 1800.0
_ONLINE_OVER_LIMIT_LOCK = threading.Lock()
_ONLINE_OVER_LIMIT_STATE: dict[str, tuple[float, float, int]] = {}
ONLINE_LIMIT_MIN_HITS = 3
ONLINE_LIMIT_GRACE_SECONDS = 40.0


def enforce_online_device_limits(
    users: dict[str, Any],
    online: dict[str, Any],
    secret: str,
    *,
    now: Optional[float] = None,
    min_hits: int = ONLINE_LIMIT_MIN_HITS,
    grace_seconds: float = ONLINE_LIMIT_GRACE_SECONDS,
) -> list[str]:
    """校验同时在线设备上限（方案 B）：连续超限防抖确认后踢下线，避免切网/端口跳跃误杀。"""
    if not secret or not isinstance(users, dict) or not isinstance(online, dict):
        return []
    ts = time.monotonic() if now is None else float(now)
    required_hits = max(1, int(min_hits))
    required_grace = max(0.0, float(grace_seconds))
    stale_gap = max(required_grace * 2.0, 90.0)

    over_details: list[tuple[str, int, int]] = []
    with _ONLINE_OVER_LIMIT_LOCK:
        for stale_user in [u for u in _ONLINE_OVER_LIMIT_STATE if u not in users]:
            _ONLINE_OVER_LIMIT_STATE.pop(stale_user, None)
        for username, info in users.items():
            if user_is_disabled(info):
                _ONLINE_OVER_LIMIT_STATE.pop(username, None)
                continue
            limit = user_max_online_devices(info)
            if limit <= 0:
                _ONLINE_OVER_LIMIT_STATE.pop(username, None)
                continue
            raw = mapping_get_ci(online, username, users)
            try:
                devices = int(raw or 0)
            except (TypeError, ValueError):
                devices = 0
            if devices <= limit:
                _ONLINE_OVER_LIMIT_STATE.pop(username, None)
                continue
            prev = _ONLINE_OVER_LIMIT_STATE.get(username)
            if prev is None or ts < prev[1] or (ts - prev[1]) > stale_gap:
                first_at, hits = ts, 1
            else:
                first_at, hits = prev[0], prev[2] + 1
            _ONLINE_OVER_LIMIT_STATE[username] = (first_at, ts, hits)
            if hits >= required_hits and (ts - first_at) >= required_grace:
                over_details.append((username, devices, limit))

    if not over_details:
        return []

    over_limit = [name for name, _, _ in over_details]
    try:
        kick_users(over_limit, secret)
        with _ONLINE_OVER_LIMIT_LOCK:
            for name in over_limit:
                _ONLINE_OVER_LIMIT_STATE.pop(name, None)
        summary = ", ".join(f"{name} ({devices}/{limit})" for name, devices, limit in over_details)
        print(
            f"[hy2-aio] online device limit exceeded, kicked: {summary}",
            flush=True,
        )
        for name, devices, limit in over_details:
            notify_event(
                "device_limit",
                f"online_limit:{name}",
                "HY2 在线设备超限",
                f"用户 {name} 持续超过同时在线上限（当前 {devices} 个在线 IP / 上限 {limit}），已自动踢下线。",
            )
    except Exception as error:
        print(f"[hy2-aio] online limit kick failed: {error}", flush=True)
    return over_limit


_NOTIFY_LOCK = threading.Lock()
_NOTIFY_LAST_SENT: dict[str, float] = {}
NOTIFY_DEFAULT_COOLDOWN = 1800.0


def default_notify_config() -> dict[str, Any]:
    return {
        "enabled": False,
        "bark_url": "",
        "telegram_bot_token": "",
        "telegram_chat_id": "",
        "webhook_url": "",
        "events": {
            "device_limit": True,
            "traffic_quota": True,
            "backup_error": True,
        },
    }


def _validate_http_url(raw: Any, label: str) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    parsed = urllib.parse.urlparse(text)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"{label}必须是合法的 http:// 或 https:// 地址")
    return text


def normalize_notify_config(raw: Any) -> dict[str, Any]:
    base = default_notify_config()
    if not isinstance(raw, dict):
        return base
    bark_url = _validate_http_url(raw.get("bark_url"), "Bark 推送地址")
    webhook_url = _validate_http_url(raw.get("webhook_url"), "Webhook 地址")
    tg_token = str(raw.get("telegram_bot_token") or "").strip()
    tg_chat = str(raw.get("telegram_chat_id") or "").strip()
    if (tg_token and not tg_chat) or (tg_chat and not tg_token):
        raise ValueError("Telegram Bot Token 和 Chat ID 需要同时填写")
    raw_events = raw.get("events") if isinstance(raw.get("events"), dict) else {}
    events = {
        "device_limit": bool(raw_events.get("device_limit", True)),
        "traffic_quota": bool(raw_events.get("traffic_quota", True)),
        "backup_error": bool(raw_events.get("backup_error", True)),
    }
    return {
        "enabled": bool(raw.get("enabled", False)),
        "bark_url": bark_url,
        "telegram_bot_token": tg_token,
        "telegram_chat_id": tg_chat,
        "webhook_url": webhook_url,
        "events": events,
    }


def load_notify_config() -> dict[str, Any]:
    with _NOTIFY_LOCK:
        raw = read_json(NOTIFY_FILE, {})
    try:
        return normalize_notify_config(raw)
    except ValueError:
        return default_notify_config()


def save_notify_config(raw: dict[str, Any]) -> dict[str, Any]:
    config = normalize_notify_config(raw)
    with _NOTIFY_LOCK:
        atomic_json(NOTIFY_FILE, config)
        try:
            os.chmod(NOTIFY_FILE, 0o600)
        except OSError:
            pass
    return config


def _normalize_bark_endpoint(raw_url: str) -> str:
    """兼容用户直接粘贴 Bark 示例链接（如 https://api.day.app/KEY/这里可以自定义推送内容）。"""
    cleaned = raw_url.strip().rstrip("/")
    parsed = urllib.parse.urlparse(cleaned)
    parts = [p for p in parsed.path.split("/") if p]
    if parsed.netloc.lower() == "api.day.app" and len(parts) >= 1:
        return f"{parsed.scheme}://{parsed.netloc}/{parts[0]}"
    return cleaned


def _post_notify_json(url: str, payload: dict[str, Any], timeout: float = 5.0) -> None:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=data,
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "User-Agent": "hy2-aio",
        },
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        response.read(256)


def dispatch_notification(
    config: dict[str, Any], title: str, body: str, *, raise_on_error: bool = False
) -> list[str]:
    """向已配置的渠道发送通知，返回成功通道名称列表。"""
    sent: list[str] = []
    errors: list[str] = []

    bark_url = str(config.get("bark_url") or "").strip()
    if bark_url:
        try:
            endpoint = _normalize_bark_endpoint(bark_url)
            _post_notify_json(endpoint, {"title": title, "body": body, "group": "HY2-AIO"})
            sent.append("Bark")
        except Exception as error:
            errors.append(f"Bark: {error}")

    tg_token = str(config.get("telegram_bot_token") or "").strip()
    tg_chat = str(config.get("telegram_chat_id") or "").strip()
    if tg_token and tg_chat:
        try:
            tg_url = f"https://api.telegram.org/bot{tg_token}/sendMessage"
            _post_notify_json(tg_url, {"chat_id": tg_chat, "text": f"{title}\n{body}"})
            sent.append("Telegram")
        except Exception as error:
            errors.append(f"Telegram: {error}")

    webhook_url = str(config.get("webhook_url") or "").strip()
    if webhook_url:
        try:
            host = urllib.parse.urlparse(webhook_url).netloc.lower()
            text = f"{title}\n{body}"
            if "feishu" in host or "larksuite" in host:
                payload: dict[str, Any] = {"msg_type": "text", "content": {"text": text}}
            elif "dingtalk" in host or "qyapi.weixin" in host:
                payload = {"msgtype": "text", "text": {"content": text}}
            else:
                payload = {"title": title, "body": body, "text": text}
            _post_notify_json(webhook_url, payload)
            sent.append("Webhook")
        except Exception as error:
            errors.append(f"Webhook: {error}")

    if raise_on_error:
        if not sent and not errors:
            raise ValueError("请至少填写一个通知渠道（Bark / Telegram / Webhook）")
        if errors and not sent:
            raise RuntimeError("；".join(errors))
    else:
        if sent:
            print(f"[hy2-aio] notify sent ({', '.join(sent)}): {title}", flush=True)
        if errors:
            print(f"[hy2-aio] notify error: {'; '.join(errors)}", flush=True)
    return sent


def notify_event(
    event_key: str,
    dedup_key: str,
    title: str,
    body: str,
    *,
    cooldown: float = NOTIFY_DEFAULT_COOLDOWN,
) -> bool:
    """异步触发告警通知（带冷却防刷屏，绝不阻塞主流程）。"""
    config = load_notify_config()
    if not config.get("enabled"):
        return False
    events = config.get("events") if isinstance(config.get("events"), dict) else {}
    if not events.get(event_key, False):
        return False
    if not (
        config.get("bark_url")
        or (config.get("telegram_bot_token") and config.get("telegram_chat_id"))
        or config.get("webhook_url")
    ):
        return False

    now = time.time()
    with _NOTIFY_LOCK:
        last = _NOTIFY_LAST_SENT.get(dedup_key, 0.0)
        if last and now - last < cooldown:
            return False
        _NOTIFY_LAST_SENT[dedup_key] = now
        if len(_NOTIFY_LAST_SENT) > 256:
            _NOTIFY_LAST_SENT.clear()
            _NOTIFY_LAST_SENT[dedup_key] = now

    threading.Thread(
        target=dispatch_notification,
        args=(config, title, body),
        daemon=True,
        name="hy2-aio-notify",
    ).start()
    return True


_ACTIVE_SESSIONS_LOCK = threading.Lock()
_ACTIVE_SESSIONS: dict[str, dict[str, tuple[str, float]]] = {}
_ACTIVE_SESSIONS_INSTANCE: str = ""
_ACTIVE_SESSIONS_CURSOR: str = ""


def hysteria_session_log_delta(pid: str = "", cursor: str = "") -> tuple[list[str], str]:
    """按进程 PID 与 journald 游标增量拉取 Hysteria 连接日志。"""
    base_cmd = ["journalctl", "-u", "hysteria-server.service"]
    if str(pid).isdigit():
        base_cmd.append(f"_PID={pid}")

    def _run_journal(cur: str) -> subprocess.CompletedProcess[str]:
        cmd = list(base_cmd)
        if cur:
            cmd.append(f"--after-cursor={cur}")
        else:
            cmd.extend(["--since", "24 hours ago", "-n", "5000"])
        cmd.extend(["-o", "cat", "--show-cursor", "--no-pager"])
        return subprocess.run(cmd, capture_output=True, text=True, timeout=3, check=False)

    try:
        result = _run_journal(cursor)
        if result.returncode != 0 and cursor:
            result = _run_journal("")
        if result.returncode != 0:
            return [], cursor
    except Exception:
        return [], cursor

    new_cursor = cursor
    lines: list[str] = []
    for raw_line in (result.stdout or "").splitlines():
        if raw_line.startswith("-- cursor: "):
            cand = raw_line[len("-- cursor: ") :].strip()
            if cand:
                new_cursor = cand
            continue
        if raw_line.strip() == "-- No entries --":
            continue
        lines.append(raw_line)
    return lines, new_cursor


def resolve_live_online_state(
    users: dict[str, Any],
    raw_online: dict[str, Any],
    *,
    streams: Optional[list[Any]] = None,
    instance: Optional[str] = None,
) -> tuple[dict[str, int], dict[str, int], dict[str, list[str]]]:
    """结合 /online 与增量连接日志，返回各用户的在线 IP 数、原始连接数及活跃 IP 列表。"""
    global _ACTIVE_SESSIONS_INSTANCE, _ACTIVE_SESSIONS_CURSOR
    inst = hysteria_instance_marker() if instance is None else str(instance or "")
    has_any_online = isinstance(raw_online, dict) and any(
        isinstance(val, (int, float)) and int(val) > 0 for val in raw_online.values()
    )
    with _ACTIVE_SESSIONS_LOCK:
        if inst and _ACTIVE_SESSIONS_INSTANCE and inst != _ACTIVE_SESSIONS_INSTANCE:
            _ACTIVE_SESSIONS.clear()
            _ACTIVE_SESSIONS_CURSOR = ""
        if inst:
            _ACTIVE_SESSIONS_INSTANCE = inst
        if has_any_online:
            pid = inst.split("@", 1)[0] if inst else ""
            lines, new_cursor = hysteria_session_log_delta(pid, _ACTIVE_SESSIONS_CURSOR)
            _ACTIVE_SESSIONS_CURSOR = new_cursor
            if lines:
                update_active_sessions(_ACTIVE_SESSIONS, lines, users)
        else:
            _ACTIVE_SESSIONS.clear()
        return resolve_online_devices(users, raw_online, _ACTIVE_SESSIONS, streams=streams)


def _quick_enforce_online_limits() -> None:
    """周期采集间隙的轻量巡检：仅在存在配置了在线上限的用户时才请求本地 /online。"""
    if hy2_is_off():
        return
    try:
        users = load_users()
        if not any(
            not user_is_disabled(info) and user_max_online_devices(info) > 0
            for info in users.values()
        ):
            return
        secret = load_env().get("API_SECRET", "")
        if not secret:
            return
        online = hysteria_api("/online", secret, attempts=1, delay=0.1)
        if isinstance(online, dict):
            online_devices, _, _ = resolve_live_online_state(users, online)
            enforce_online_device_limits(users, online_devices, secret)
    except Exception:
        return


def lookup_ip_locations(ips: list[str]) -> dict[str, str]:
    """查询一组 IP 的归属地（带内存缓存与 TTL，绝不抛异常阻塞接口）。"""
    now = time.time()
    result: dict[str, str] = {}
    missing: list[str] = []
    seen: set[str] = set()

    for raw in ips:
        ip = str(raw or "").strip()
        if not ip or ip in seen:
            continue
        seen.add(ip)
        local_label = classify_non_global_ip(ip)
        if local_label is not None:
            result[ip] = local_label
            continue
        with _IP_GEO_LOCK:
            cached = _IP_GEO_CACHE.get(ip)
        if cached is not None:
            loc, stamp = cached
            ttl = IP_GEO_CACHE_TTL if loc else IP_GEO_FAILURE_TTL
            if now - stamp < ttl:
                result[ip] = loc
                continue
        missing.append(ip)

    if not missing:
        return result

    batch = fetch_ip_locations_batch(missing)
    unresolved = [ip for ip in missing if ip not in batch]
    if not batch and unresolved:
        # 仅在批量接口整体失败时少量兜底，避免拖慢面板弹窗打开
        for ip in unresolved[:5]:
            loc = fetch_ip_location_fallback(ip)
            if loc:
                batch[ip] = loc

    stamp = time.time()
    with _IP_GEO_LOCK:
        if len(_IP_GEO_CACHE) + len(missing) > IP_GEO_CACHE_MAX:
            _IP_GEO_CACHE.clear()
        for ip in missing:
            loc = batch.get(ip, "")
            _IP_GEO_CACHE[ip] = (loc, stamp)
            result[ip] = loc
    return result


_LOG_CACHE_LOCK = threading.Lock()
_LOG_CACHE_LINES: list[str] = []
_LOG_CACHE_AT = 0.0
LOG_CACHE_TTL = 15.0


def cached_connect_log_lines(max_age: float = LOG_CACHE_TTL) -> list[str]:
    """短时缓存 journalctl 连接日志，避免切换用户看流量分析时反复起子进程。"""
    global _LOG_CACHE_LINES, _LOG_CACHE_AT
    now = time.time()
    if max_age > 0:
        with _LOG_CACHE_LOCK:
            if _LOG_CACHE_AT > 0 and now - _LOG_CACHE_AT < max_age:
                return list(_LOG_CACHE_LINES)
    lines = hysteria_connect_log_lines()
    with _LOG_CACHE_LOCK:
        _LOG_CACHE_LINES = list(lines)
        _LOG_CACHE_AT = time.time()
    return lines


def cached_ip_location(ip: str) -> str:
    """只读内存缓存的 IP 归属地，绝不触发网络请求（供主列表快速展示）。"""
    text = str(ip or "").strip()
    if not text:
        return ""
    local_label = classify_non_global_ip(text)
    if local_label is not None:
        return local_label
    with _IP_GEO_LOCK:
        cached = _IP_GEO_CACHE.get(text)
    if cached is not None:
        loc, stamp = cached
        if loc and time.time() - stamp < IP_GEO_CACHE_TTL:
            return loc
    return ""


def schedule_ip_geo_warmup(ips: list[str]) -> None:
    """后台预热未命中的公网 IP 归属地，不阻塞 collect() 或 HTTP 响应。"""
    now = time.time()
    todo: list[str] = []
    seen: set[str] = set()
    for raw in ips:
        ip = str(raw or "").strip()
        if not ip or ip in seen:
            continue
        seen.add(ip)
        if classify_non_global_ip(ip) is not None:
            continue
        with _IP_GEO_LOCK:
            cached = _IP_GEO_CACHE.get(ip)
        if cached is not None:
            loc, stamp = cached
            ttl = IP_GEO_CACHE_TTL if loc else IP_GEO_FAILURE_TTL
            if now - stamp < ttl:
                continue
        todo.append(ip)
    if not todo:
        return
    threading.Thread(
        target=lookup_ip_locations,
        args=(todo,),
        daemon=True,
        name="hy2-aio-geo-warmup",
    ).start()


def user_traffic_analysis(username: str) -> dict[str, Any]:
    username = str(username or "").strip()
    if not USERNAME_PATTERN.fullmatch(username):
        raise ValueError("用户名格式错误")
    users = load_users()
    if username not in users:
        raise ValueError("用户不存在")

    data = read_json(DATA_FILE, {})
    snapshot: dict[str, Any] = {}
    traffic: dict[str, Any] = {}
    if isinstance(data, dict):
        for item in data.get("users") or []:
            if isinstance(item, dict) and str(item.get("username", "")) == username:
                snapshot = item
                break
        server = data.get("server")
        if isinstance(server, dict) and isinstance(server.get("traffic"), dict):
            traffic = server["traffic"]

    upload = int(snapshot.get("upload", 0) or 0)
    download = int(snapshot.get("download", 0) or 0)
    total = int(snapshot.get("total", upload + download) or (upload + download))
    lifetime = int(snapshot.get("lifetime_total", 0) or 0)
    used = int(traffic.get("used", 0) or 0)
    share = round(total / used * 100, 1) if used else 0.0
    egress = ""
    if isinstance(data, dict) and isinstance(data.get("server"), dict):
        egress = str(data["server"].get("ip") or "")
    if not egress:
        try:
            egress = str(load_env().get("PUBLIC_IP", "") or "")
        except Exception:
            egress = ""
    series = series_from_history(load_user_history_rows(username))
    live = live_streams_for_user(username)
    stored_state = read_json(STATE_FILE, {})
    client_ips = client_ips_for_user(stored_state, username)
    seen_ips = {item["ip"] for item in client_ips}
    for row in live:
        ip = str(row.get("client") or "")
        if ip and ip not in seen_ips:
            client_ips.insert(
                0,
                {
                    "ip": ip,
                    "port": str(row.get("client_port") or ""),
                    "last_seen": str(row.get("last_active") or ""),
                },
            )
            seen_ips.add(ip)
    if len(client_ips) == 1:
        fallback = client_ips[0]
        for row in live:
            if not row.get("client"):
                row["client"] = fallback["ip"]
                row["client_port"] = fallback.get("port") or ""
    sessions = session_stats_from_logs(cached_connect_log_lines(), username)
    by_ip = sessions.pop("by_ip", {}) if isinstance(sessions, dict) else {}
    if isinstance(by_ip, dict):
        for item in client_ips:
            seconds = by_ip.get(item["ip"])
            if seconds:
                item["session_seconds"] = int(seconds)
    peak: Optional[dict[str, Any]] = None
    for item in series:
        delta_total = int(item["up"]) + int(item["down"])
        if peak is None or delta_total > int(peak["total"]):
            peak = {
                "t": item["t"],
                "up": item["up"],
                "down": item["down"],
                "total": delta_total,
            }
    visible_clients = client_ips[:CLIENT_IP_MAX]
    sub_clients = subscription_clients_for_user(username, include_all=True)
    ip_locations = lookup_ip_locations(
        [
            egress,
            *(item["ip"] for item in visible_clients),
            *(item["ip"] for item in sub_clients if item.get("ip")),
        ]
    )
    for item in visible_clients:
        loc = ip_locations.get(item["ip"], "")
        if loc:
            item["location"] = loc
    for item in sub_clients:
        loc = ip_locations.get(item.get("ip", ""), "")
        if loc:
            item["location"] = loc
    return {
        "username": username,
        "month": {
            "upload": upload,
            "download": download,
            "total": total,
            "lifetime_total": lifetime,
            "share_percent": share,
        },
        "series": series,
        "has_history": bool(series),
        "peak": peak,
        "egress_ip": egress,
        "egress_location": ip_locations.get(egress, ""),
        "client_ips": visible_clients,
        "sub_clients": sub_clients,
        "live": live,
        "sites": sites_for_user(username),
        "online": int(snapshot.get("online", 0) or 0),
        "last_active": str(snapshot.get("last_active") or ""),
        "sessions": sessions,
    }


def forget_user_side_state(username: str) -> None:
    modes = read_json(MODE_FILE, {})
    if isinstance(modes, dict) and isinstance(modes.get("users"), dict):
        if username in modes["users"]:
            modes["users"].pop(username, None)
            atomic_json(MODE_FILE, modes)
            try:
                os.chmod(MODE_FILE, 0o640)
            except OSError:
                pass
    if STATE_FILE.exists():
        try:
            state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            if not isinstance(state, dict):
                raise ValueError("state.json 结构异常")
        except Exception:
            # 损坏文件先留副本再覆盖，别让删用户顺手把现场毁了。
            backup_corrupt_state()
            state = {}
        users_state = state.get("users")
        if isinstance(users_state, dict) and username in users_state:
            users_state.pop(username, None)
        destinations = state.get("destinations")
        if isinstance(destinations, dict) and username in destinations:
            destinations.pop(username, None)
        client_ips = state.get("client_ips")
        if isinstance(client_ips, dict) and username in client_ips:
            client_ips.pop(username, None)
        stream_bytes = state.get("stream_bytes")
        if isinstance(stream_bytes, dict):
            prefix = username + ":"
            for key in [item for item in list(stream_bytes) if str(item).startswith(prefix)]:
                stream_bytes.pop(key, None)
        atomic_json(STATE_FILE, state)
    with _SUB_CLIENTS_LOCK:
        if SUB_CLIENTS_FILE.exists():
            sub_store = read_json(SUB_CLIENTS_FILE, {})
            if isinstance(sub_store, dict) and username in sub_store:
                sub_store.pop(username, None)
                atomic_json(SUB_CLIENTS_FILE, sub_store)
                try:
                    os.chmod(SUB_CLIENTS_FILE, 0o640)
                except OSError:
                    pass


def users_fingerprint(users: dict[str, Any]) -> str:
    return json.dumps(users, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def publish_users_to_panel(users: dict[str, Any], timestamp: str) -> None:
    """把 users.json 立刻写进 data.json，避免面板还要等一次全量采集。"""
    if not DATA_FILE.exists():
        return
    try:
        data = read_json(DATA_FILE, {})
    except Exception:
        return
    if not isinstance(data, dict):
        data = {}
    existing: dict[str, dict[str, Any]] = {}
    raw_users = data.get("users")
    if isinstance(raw_users, list):
        for item in raw_users:
            if isinstance(item, dict) and item.get("username"):
                existing[str(item["username"])] = item
    modes = load_modes()
    output: list[dict[str, Any]] = []
    for username, info in sorted(users.items()):
        if not isinstance(info, dict):
            info = {}
        prev = existing.get(username, {})
        kept = username in existing
        upload = int(prev.get("upload") or 0) if kept else 0
        download = int(prev.get("download") or 0) if kept else 0
        output.append(
            {
                "username": username,
                "note": str(info.get("note", "") or ""),
                "disabled": user_is_disabled(info),
                "online": int(prev.get("online") or 0) if kept else 0,
                "online_connections": int(prev.get("online_connections") or 0) if kept else 0,
                "upload": upload,
                "download": download,
                "total": upload + download,
                "lifetime_total": int(prev.get("lifetime_total") or 0) if kept else 0,
                "last_active": str(prev.get("last_active") or "从未") if kept else "从未",
                "client_ip": str(prev.get("client_ip") or "") if kept else "",
                "client_location": (
                    cached_ip_location(str(prev.get("client_ip") or ""))
                    or str(prev.get("client_location") or "")
                )
                if kept
                else "",
                "mode": mode_label(mode_for_user(username, modes)),
                "max_sub_devices": user_max_sub_devices(info),
                "max_online_devices": user_max_online_devices(info),
                "max_monthly_gb": user_max_monthly_gb(info),
                "sub_device_count": len(subscription_clients_for_user(username)),
            }
        )
    data["client_mode_default"] = mode_label(normalize_mode(modes.get("default", {})))
    data["users"] = output
    data["generated_at"] = timestamp
    server = data.get("server")
    if not isinstance(server, dict):
        server = {}
        data["server"] = server
    server["hy2_enabled"] = not hy2_is_off()
    server["vless_enabled"] = not xray_is_off()
    summary = data.get("summary")
    if not isinstance(summary, dict):
        summary = {}
        data["summary"] = summary
    summary["users"] = len(output)
    summary["online_users"] = sum(1 for item in output if item.get("online"))
    summary["devices"] = sum(int(item.get("online") or 0) for item in output)
    try:
        atomic_json(DATA_FILE, data)
        apply_web_permissions()
    except Exception as error:
        print(f"[hy2-aio] panel user sync failed: {error}", flush=True)


def mutation_snapshot(users: dict[str, Any]) -> dict[str, Any]:
    timestamp = iso_now()
    publish_users_to_panel(users, timestamp)
    return {
        "generated_at": timestamp,
        "server": {
            "hy2_enabled": not hy2_is_off(),
            "vless_enabled": not xray_is_off(),
        },
    }


def _collect_after_mutation() -> None:
    try:
        collect(run_backup=False)
    except Exception as error:
        print(f"[hy2-aio] post-mutation collect failed: {error}", flush=True)


def schedule_collect() -> None:
    threading.Thread(
        target=_collect_after_mutation,
        daemon=True,
        name="hy2-aio-collect",
    ).start()


def read_apply_error() -> str:
    try:
        return APPLY_ERROR_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def set_apply_error(message: str = "") -> None:
    try:
        APPLY_ERROR_FILE.parent.mkdir(parents=True, exist_ok=True)
        if message:
            APPLY_ERROR_FILE.write_text(message.strip() + "\n", encoding="utf-8")
            return
        if APPLY_ERROR_FILE.exists():
            APPLY_ERROR_FILE.unlink()
    except OSError as error:
        print(f"[hy2-aio] apply error file failed: {error}", flush=True)


APPLY_LOCK = threading.Lock()


def _apply_services() -> None:
    last_error: Optional[BaseException] = None
    for attempt in range(1, 4):
        try:
            current = load_users()
            apply_hysteria_after_users(current)
            apply_xray_after_users(current)
            set_apply_error("")
            return
        except Exception as error:
            last_error = error
            print(
                f"[hy2-aio] post-mutation service apply failed ({attempt}/3): {error}",
                flush=True,
            )
            if attempt < 3:
                time.sleep(1)
    raise RuntimeError(str(last_error) if last_error else "内核重启失败")


def _apply_and_collect(kick_username: str = "") -> None:
    """按磁盘上的最新用户表重启内核，再采集。不回滚已提交的 users.json。"""
    with APPLY_LOCK:
        try:
            _apply_services()
        except Exception as error:
            set_apply_error(f"用户已保存，但内核未加载最新配置：{error}")
            print(f"[hy2-aio] post-mutation service apply gave up: {error}", flush=True)
        if kick_username:
            kick_user_safely(kick_username)
        _collect_after_mutation()


def schedule_apply_and_collect(kick_username: str = "") -> None:
    threading.Thread(
        target=_apply_and_collect,
        args=(kick_username,),
        daemon=True,
        name="hy2-aio-apply",
    ).start()


def mutate_users(mutator, apply_hysteria: bool = True) -> dict[str, Any]:
    """修改 users.json；认证相关变更才重建配置。立刻回面板，内核重启由调用方在 HTTP 200 之后调度。"""
    with LOCK, user_mutation_lock():
        users = load_users()
        users_backup = USERS_FILE.read_bytes()
        users_mode = USERS_FILE.stat().st_mode & 0o777
        config_backup = HYSTERIA_CONFIG.read_bytes()
        config_mode = HYSTERIA_CONFIG.stat().st_mode & 0o777
        xray_existed = XRAY_CONFIG.exists()
        xray_backup = XRAY_CONFIG.read_bytes() if xray_existed else None
        xray_mode = XRAY_CONFIG.stat().st_mode & 0o777 if xray_existed else 0o640
        was_off = hy2_is_off()
        before = users_fingerprint(users)
        try:
            mutator(users)
        except ValueError:
            raise
        except Exception as error:
            raise ValueError(str(error) or "用户数据无效") from error
        if users_fingerprint(users) == before:
            return mutation_snapshot(users)
        try:
            atomic_json(USERS_FILE, users)
            if apply_hysteria:
                result = subprocess.run(
                    [str(REBUILD_FILE)], capture_output=True, text=True, timeout=30
                )
                if result.returncode != 0:
                    raise RuntimeError(result.stderr.strip() or "rebuild_config.py 执行失败")
                rebuild_xray_config()
                if not has_enabled_users(users):
                    set_hy2_off()
        except Exception:
            atomic_bytes(USERS_FILE, users_backup, users_mode)
            if apply_hysteria:
                atomic_bytes(HYSTERIA_CONFIG, config_backup, config_mode)
                if xray_existed and xray_backup is not None:
                    atomic_bytes(XRAY_CONFIG, xray_backup, xray_mode)
                elif XRAY_CONFIG.exists() and not xray_existed:
                    _unlink_quiet(XRAY_CONFIG)
                try:
                    if was_off:
                        set_hy2_off()
                    else:
                        set_hy2_on()
                except Exception:
                    pass
            raise
        os.chmod(USERS_FILE, 0o640)
        try:
            shutil.chown(USERS_FILE, user="hy2-aio", group="hy2-aio")
        except Exception:
            pass
        snapshot = mutation_snapshot(users)
        if apply_hysteria:
            snapshot["apply_pending"] = True
    return snapshot


def apply_user_change(username: str, update, apply_hysteria: bool = True) -> dict[str, Any]:
    if not USERNAME_PATTERN.fullmatch(username):
        raise ValueError("用户名格式错误")

    def mutator(users: dict[str, Any]) -> None:
        if username not in users:
            raise ValueError("用户不存在")
        update(users[username])

    return mutate_users(mutator, apply_hysteria=apply_hysteria)


def add_user(username: str) -> dict[str, Any]:
    if not USERNAME_PATTERN.fullmatch(username):
        raise ValueError("用户名格式错误")

    def mutator(users: dict[str, Any]) -> None:
        if username in users:
            return
        users[username] = {
            "password": secrets.token_hex(16),
            "token": secrets.token_hex(24),
            "vless_id": new_vless_id(),
            "note": "",
            "disabled": False,
        }

    return mutate_users(mutator)


def remove_user(username: str) -> dict[str, Any]:
    if not USERNAME_PATTERN.fullmatch(username):
        raise ValueError("用户名格式错误")

    def mutator(users: dict[str, Any]) -> None:
        if username not in users:
            return
        if len(users) <= 1:
            raise ValueError("不能删除最后一个用户")
        del users[username]

    data = mutate_users(mutator)
    forget_user_side_state(username)
    return data


def rotate_user(username: str) -> dict[str, Any]:
    if not USERNAME_PATTERN.fullmatch(username):
        raise ValueError("用户名格式错误")

    def mutator(users: dict[str, Any]) -> None:
        if username not in users:
            raise ValueError("用户不存在")
        users[username]["password"] = secrets.token_hex(16)
        users[username]["token"] = secrets.token_hex(24)
        users[username]["vless_id"] = new_vless_id()

    return mutate_users(mutator)


def subscription_for_token(token: str):
    for username, info in load_users().items():
        if str(info.get("token")) == token:
            return username, info
    return None, None


def user_credential_value(username: str, kind: str) -> str:
    if not USERNAME_PATTERN.fullmatch(username):
        raise ValueError("用户名格式错误")
    # subscription 可带格式后缀：subscription / subscription-v2ray / subscription-singbox
    # 面板按客户端分类复制时用得上，省得用户自己往链接后面拼 ?fmt=
    if kind not in ("subscription", "subscription-v2ray", "subscription-singbox", "direct", "password"):
        raise ValueError("未知凭据类型")
    users = load_users()
    if username not in users:
        raise ValueError("用户不存在")
    info = users[username]
    env = load_env()
    password = str(info["password"])
    token = str(info["token"])
    if kind == "password":
        return password
    if kind.startswith("subscription"):
        base = f"{public_base_url(env)}/s/{token}"
        fmt = {"subscription-v2ray": "v2ray", "subscription-singbox": "singbox"}.get(kind, "")
        return f"{base}?fmt={fmt}" if fmt else base
    return direct_links(
        env,
        username,
        password,
        info,
        hy2_enabled=not hy2_is_off(),
        vless_enabled=not xray_is_off(),
    )


RATE_BUCKETS: dict[str, list[float]] = {}
RATE_BUCKET_LOCK = threading.Lock()


def client_ip(handler: BaseHTTPRequestHandler) -> str:
    forwarded = str(handler.headers.get("X-Forwarded-For", "") or "").strip()
    if forwarded:
        return forwarded.split(",")[0].strip()
    real = str(handler.headers.get("X-Real-IP", "") or "").strip()
    if real:
        return real
    client_addr = getattr(handler, "client_address", None)
    if client_addr:
        return str(client_addr[0])
    return "unknown"


def rate_limit_allow(bucket: str, ip: str, limit: int, window: float) -> bool:
    if limit <= 0:
        return True
    key = f"{bucket}:{ip}"
    now = time.time()
    with RATE_BUCKET_LOCK:
        hits = RATE_BUCKETS.setdefault(key, [])
        cutoff = now - window
        while hits and hits[0] < cutoff:
            hits.pop(0)
        if len(hits) >= limit:
            return False
        hits.append(now)
        if len(RATE_BUCKETS) > 256:
            stale = [
                old_key
                for old_key, stamps in RATE_BUCKETS.items()
                if not stamps or stamps[-1] < cutoff
            ]
            for old_key in stale:
                RATE_BUCKETS.pop(old_key, None)
        return True


LOG_EXPORT_UNITS = (
    "hysteria-server.service",
    "hy2-xray.service",
    "hy2-aio.service",
    "caddy.service",
)
LOG_EXPORT_MAX_LINES = 10000
LOG_EXPORT_RANGES = {
    "1h": "1 hour ago",
    "24h": "24 hours ago",
    "3d": "3 days ago",
}


def journalctl_export_args(range_key: str = "24h") -> list[str]:
    key = str(range_key or "24h").strip() or "24h"
    since = LOG_EXPORT_RANGES.get(key)
    if since is None:
        raise ValueError("导出范围无效")
    args = ["journalctl"]
    for unit in LOG_EXPORT_UNITS:
        args.extend(["-u", unit])
    args.extend(["--no-pager", "--since", since, "-n", str(LOG_EXPORT_MAX_LINES)])
    return args


def export_service_logs(range_key: str = "24h") -> tuple[bytes, str]:
    args = journalctl_export_args(range_key)
    try:
        result = subprocess.run(args, capture_output=True, timeout=15, check=False)
    except FileNotFoundError as error:
        raise RuntimeError("本机没有 journalctl") from error
    except subprocess.TimeoutExpired as error:
        raise RuntimeError("导出日志超时") from error
    if result.returncode != 0:
        detail = (result.stderr or b"").decode("utf-8", errors="replace").strip()
        raise RuntimeError(detail or "导出日志失败")
    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    body = result.stdout or b""
    if isinstance(body, str):
        body = body.encode("utf-8")
    return body, f"hy2-logs-{stamp}.txt"


def rate_limit_from_env(env: dict[str, str], key: str, default: int) -> int:
    try:
        return max(0, int(env.get(key, str(default)) or default))
    except ValueError:
        return default


class Handler(BaseHTTPRequestHandler):
    server_version = "HY2AIO/1.0"

    def log_message(self, format_string: str, *args: Any) -> None:
        return

    def require_api_secret(self) -> bool:
        expected = str(load_env().get("API_SECRET", "") or "")
        provided = str(self.headers.get("X-API-Secret", "") or "")
        expected_b = expected.encode("utf-8")
        provided_b = provided.encode("utf-8")
        if (
            not expected_b
            or len(provided_b) != len(expected_b)
            or not hmac.compare_digest(provided_b, expected_b)
        ):
            self.send_json(401, {"ok": False, "error": "unauthorized"})
            return False
        return True

    def require_same_origin(self) -> bool:
        """Reject cross-site browser POSTs when Origin/Referer is present."""
        origin = str(self.headers.get("Origin", "") or "").strip()
        referer = str(self.headers.get("Referer", "") or "").strip()
        if not origin and not referer:
            return True
        env = load_env()
        domain = str(env.get("DOMAIN", "") or "").strip().lower()
        port = str(env.get("PANEL_PORT", "443") or "443").strip()
        if not domain:
            return True

        def host_ok(url: str) -> bool:
            try:
                parsed = urllib.parse.urlparse(url)
                url_port = parsed.port
            except Exception:
                return False
            host = (parsed.hostname or "").lower()
            if host != domain:
                return False
            if url_port is None:
                # 端口缺省时按协议补默认端口；面板不在默认端口时，
                # 隐含 443/80 的同域页面仍属跨端口，不能当同源。
                scheme = (parsed.scheme or "").lower()
                if scheme == "https":
                    url_port = 443
                elif scheme == "http":
                    url_port = 80
                else:
                    return False
            return str(url_port) == port

        # Origin: null（沙箱 iframe / data: / file://）视为跨站拒绝，
        # 否则配合浏览器缓存的 Basic Auth 可伪造 POST 改用户。
        if origin and not host_ok(origin):
            print(f"[hy2-aio] forbidden origin got={origin!r} domain={domain!r} port={port!r}", flush=True)
            self.send_json(403, {"ok": False, "error": "forbidden origin"})
            return False
        if not origin and referer and not host_ok(referer):
            print(f"[hy2-aio] forbidden referer got={referer!r} domain={domain!r} port={port!r}", flush=True)
            self.send_json(403, {"ok": False, "error": "forbidden referer"})
            return False
        return True

    def require_rate_limit(self, bucket: str, env_key: str, default: int, window: float = 60.0) -> bool:
        env = load_env()
        limit = rate_limit_from_env(env, env_key, default)
        if rate_limit_allow(bucket, client_ip(self), limit, window):
            return True
        self.send_json(429, {"ok": False, "error": "请求过于频繁，请稍后再试"})
        return False

    def send_json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return

    def send_text_download(self, body: bytes, filename: str) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def send_binary_download(self, body: bytes, filename: str) -> None:
        try:
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return

    def send_subscription(self, token: str) -> None:
        if not self.require_rate_limit("subscription", "RATE_LIMIT_SUBSCRIPTION", 30):
            return
        username, info = subscription_for_token(token)
        if username is None or info is None:
            self.send_error(404)
            return
        if user_is_disabled(info):
            try:
                record_subscription_client(
                    username,
                    self.headers.get("User-Agent", ""),
                    client_ip(self),
                    headers=self.headers,
                    status="blocked",
                    reason="账号已禁用",
                )
            except Exception:
                pass
            self.send_json(403, {"ok": False, "error": "账号已被禁用"})
            return
        if is_browser_subscription_request(self.headers):
            try:
                record_subscription_client(
                    username,
                    self.headers.get("User-Agent", ""),
                    client_ip(self),
                    headers=self.headers,
                    is_browser=True,
                    status="browser",
                    reason="未下发配置",
                )
            except Exception:
                pass
            guide = subscription_browser_guide_html()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Robots-Tag", "noindex, nofollow")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Length", str(len(guide)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(guide)
            return
        try:
            env = load_env()
            # 格式优先级：?fmt= 显式指定 > User-Agent 自动识别。
            # 显式参数永远优先 —— 有些客户端会伪造/缺省 UA，靠猜不可靠。
            # 用 getattr 兜底：单测用 stub handler 时可能没有 path 属性，
            # 真实运行时 do_GET/do_HEAD 一定有。缺了就当成没传 fmt。
            raw_path = getattr(self, "path", "") or ""
            query = urllib.parse.parse_qs(raw_path.split("?", 1)[1] if "?" in raw_path else "")
            ua = self.headers.get("User-Agent", "")
            req_ip = client_ip(self)
            pub_ips = server_public_ips(env)
            limit_error = check_subscription_device_limit(
                username, info, ua, req_ip, headers=self.headers, server_ips=pub_ips
            )
            if limit_error:
                try:
                    record_subscription_client(
                        username,
                        ua,
                        req_ip,
                        headers=self.headers,
                        status="blocked",
                        reason="超限被拒",
                    )
                except Exception:
                    pass
                client_name, platform = parse_subscription_client(ua)
                hwid_info = extract_subscription_hwid(self.headers)
                platform = _platform_from_hwid(hwid_info["os"], hwid_info["model"], platform)
                dev_desc = f"{client_name} / {platform}" if platform else client_name
                dedup_id = hwid_info["hwid"] or dev_desc
                print(
                    f"[hy2-aio] sub_limit blocked: user={username} dev={dev_desc} ip={req_ip}",
                    flush=True,
                )
                if not _is_loopback_ip(req_ip):
                    notify_event(
                        "device_limit",
                        f"sub_limit:{username}:{dedup_id}",
                        "HY2 订阅导入被拒",
                        f"用户 {username} 已达导入上限，已拦截新设备（{dev_desc} · {req_ip}）拉取订阅。",
                        cooldown=SUB_LIMIT_NOTIFY_COOLDOWN,
                    )
                body_err = json.dumps({"ok": False, "error": limit_error}, ensure_ascii=False).encode("utf-8")
                self.send_response(403)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("X-Hwid-Max-Devices-Reached", "true")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body_err)))
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body_err)
                return
            forced = normalize_subscription_format((query.get("fmt") or [""])[0])
            sbver = (query.get("sbver") or [""])[0]
            fmt = forced or subscription_format_from_ua(ua)
            body, content_type = subscription_body(
                fmt, env, username, str(info["password"]), info, user_agent=ua, sbver=sbver
            )
            if fmt == "clash":
                try:
                    body = inject_relay_nodes(body, env, info, username)
                except Exception as error:
                    print(f"[hy2-aio] relay node inject failed: {error}", flush=True)
            elif fmt == "v2ray":
                try:
                    body = inject_relay_links(body, env, info, username)
                except Exception as error:
                    print(f"[hy2-aio] relay link inject failed: {error}", flush=True)
            try:
                skip_self_proxy_record = False
                req_ip_norm = normalize_ip(req_ip)
                if req_ip_norm and req_ip_norm in pub_ips:
                    c_name, c_plat = parse_subscription_client(ua)
                    h_info = extract_subscription_hwid(self.headers)
                    c_plat = _platform_from_hwid(h_info["os"], h_info["model"], c_plat)
                    skip_self_proxy_record = any(
                        r.get("client") == c_name and r.get("platform") == c_plat
                        for r in subscription_clients_for_user(username)
                    )
                if not skip_self_proxy_record:
                    record_subscription_client(username, ua, req_ip, headers=self.headers, status="ok")
            except Exception:
                pass
            # Clash traffic bar must match panel "整机套餐" (NIC counters), not per-user HY2.
            cached = read_json(DATA_FILE, {})
            traffic = cached.get("server", {}).get("traffic", {})
            if not isinstance(traffic, dict):
                traffic = {}
            rx = int(traffic.get("rx", 0) or 0)
            tx = int(traffic.get("tx", 0) or 0)
            limit = int(traffic.get("limit", 0) or 0) or int(env.get("TOTAL_BYTES", "0") or 0)
            if not limit:
                limit = int(env.get("TOTAL_BYTES", "0") or 0)
        except Exception as error:
            self.send_json(500, {"ok": False, "error": "订阅生成失败"})
            print(f"[hy2-aio] subscription error: {error}", flush=True)
            return

        self.send_response(200)
        self.send_header("Content-Type", content_type)
        # 文件名不给扩展名：部分客户端会拿扩展名反推格式，跟 Content-Type
        # 打架反而导不进去。格式区分交给 Content-Type 和 ?fmt= 参数。
        self.send_header("Content-Disposition", f"attachment; filename=HY2-{username}")
        # 整机取网卡计数（rx/tx 为网卡收发），上下行无法真实拆分，仅和值有意义；
        # 命名沿用全站约定 upload≙tx。Hysteria 口径经上游 core/server 核对：
        # tx=客户端上行、rx=客户端下行。
        self.send_header(
            "Subscription-Userinfo",
            f"upload={tx}; download={rx}; total={limit}; expire=0",
        )
        self.send_header("Profile-Update-Interval", "1")
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def send_ruleset(self, name: str) -> None:
        if name not in RULESET_FILES:
            self.send_error(404)
            return
        dest = RULES_DIR / name
        if not dest.is_file() or dest.stat().st_size < 32:
            try:
                sync_rulesets(force=True, only=name)
            except Exception as error:
                print(f"[hy2-aio] ruleset fetch {name} failed: {error}", flush=True)
        if dest.is_file() and dest.stat().st_size >= 32:
            body = dest.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Cache-Control", "public, max-age=3600")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)
            return
        mirrors = ruleset_upstream_urls(name)
        if mirrors:
            self.send_response(302)
            self.send_header("Location", mirrors[0])
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return
        self.send_error(503)

    def do_HEAD(self) -> None:
        self.do_GET()

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path == "/health":
            self.send_json(200, {"ok": True, "time": iso_now()})
            return
        if path == "/relay/list":
            if not self.require_api_secret():
                return
            env = load_env()
            self.send_json(
                200,
                {
                    "ok": True,
                    "server_ip": str(env.get("PUBLIC_IP") or "").strip(),
                    "server_ipv6": secondary_ipv6(env),
                    "relays": [relay_public(relay) for relay in load_relays()],
                },
            )
            return
        if path == "/s/relay/self-update":
            self.handle_relay_self_update()
            return
        if path.startswith("/s/relay/download/"):
            self.handle_relay_download(path)
            return
        if path.startswith("/rules/"):
            self.send_ruleset(path[7:].strip("/"))
            return
        if path.startswith("/s/"):
            self.send_subscription(path[3:].strip("/"))
            return
        # 兼容旧分拆版：GET /{token}（无 /s/ 前缀）
        bare = path.strip("/")
        if bare and "/" not in bare and all(c in "0123456789abcdefABCDEF" for c in bare) and 32 <= len(bare) <= 64:
            self.send_subscription(bare)
            return
        self.send_error(404)

    def read_body(self) -> dict[str, Any]:
        try:
            length = int(self.headers.get("Content-Length", 0) or 0)
        except ValueError:
            raise ValueError("Content-Length 无效")
        if length < 0 or length > 65536:
            raise ValueError("请求体过大或无效")
        raw = self.rfile.read(length) if length else b""
        try:
            payload = json.loads(raw.decode("utf-8") or "{}")
        except (UnicodeDecodeError, json.JSONDecodeError):
            payload = {}
        return payload if isinstance(payload, dict) else {}

    def handle_user_change(self, action: str, payload: dict[str, Any]) -> None:
        username = str(payload.get("username", "")).strip()
        try:
            if action == "note":
                note = str(payload.get("note", "")).strip()
                if len(note) > 100:
                    self.send_json(400, {"ok": False, "error": "备注最长 100 字符"})
                    return
                data = apply_user_change(
                    username,
                    lambda info: info.update({"note": note}),
                    apply_hysteria=False,
                )
            elif action == "limits":
                max_sub = parse_device_limit(payload.get("max_sub_devices"), "导入设备上限")
                max_online = parse_device_limit(payload.get("max_online_devices"), "在线设备上限")
                max_gb = parse_monthly_gb_limit(payload.get("max_monthly_gb"))
                reset_sub = bool(payload.get("reset_sub_clients"))
                if reset_sub:
                    reset_subscription_clients(username)
                data = apply_user_change(
                    username,
                    lambda info: info.update(
                        {
                            "max_sub_devices": max_sub,
                            "max_online_devices": max_online,
                            "max_monthly_gb": max_gb,
                        }
                    ),
                    apply_hysteria=False,
                )
                if reset_sub:
                    # 即使上限数字没变，重置已导入设备后也要刷新面板快照
                    publish_users_to_panel(load_users(), iso_now())
            elif action == "disable":
                data = apply_user_change(
                    username,
                    lambda info: info.update({"disabled": True, "quota_disabled": False}),
                )
            elif action == "enable":
                data = apply_user_change(
                    username,
                    lambda info: info.update({"disabled": False, "quota_disabled": False}),
                )
            elif action == "add":
                data = add_user(username)
            elif action == "remove":
                data = remove_user(username)
            elif action == "rotate":
                data = rotate_user(username)
            else:
                self.send_error(404)
                return
        except ValueError as error:
            self.send_json(400, {"ok": False, "error": str(error)})
            return
        except PermissionError as error:
            self.send_json(500, {"ok": False, "error": str(error)})
            print(f"[hy2-aio] permission error: {error}", flush=True)
            return
        except RuntimeError as error:
            self.send_json(500, {"ok": False, "error": str(error)})
            print(f"[hy2-aio] runtime error: {error}", flush=True)
            return
        apply_pending = bool(data.pop("apply_pending", False))
        response: dict[str, Any] = {
            "ok": True,
            "generated_at": data["generated_at"],
            "hy2_enabled": bool(data.get("server", {}).get("hy2_enabled", True)),
        }
        if action in ("disable", "remove") and not response["hy2_enabled"]:
            response["message"] = "已无启用用户，HY2 已关闭"

        # 禁用/删除/轮换密钥之后，这个人可能还挂着已经建立的 QUIC 连接。
        # Hysteria 的 userpass 在重载新 config.yaml 前仍持有旧密码表，
        # 因此当 apply_pending 为真时，把踢人延后到内核重启完成之后再执行，
        # 避免重启前踢人被客户端立即重连绕过。
        kick_target = ""
        if action in ("disable", "remove", "rotate"):
            if apply_pending:
                kick_target = username
            else:
                kicked = kick_user_safely(username)
                if kicked:
                    response["kicked"] = kicked

        self.send_json(200, response)
        if apply_pending:
            schedule_apply_and_collect(kick_target)

    def handle_user_credentials(self, payload: dict[str, Any]) -> None:
        username = str(payload.get("username", ""))
        kind = str(payload.get("kind", "")).strip().lower()
        try:
            value = user_credential_value(username, kind)
        except ValueError as error:
            self.send_json(400, {"ok": False, "error": str(error)})
            return
        self.send_json(200, {"ok": True, "kind": kind, "value": value})

    def handle_relay_heartbeat(self) -> None:
        """Public agent endpoint: authenticated by the relay token, not API_SECRET."""
        content_type = str(self.headers.get("Content-Type", "") or "")
        content_type = content_type.split(";", 1)[0].strip().lower()
        if content_type != "application/json":
            self.send_json(415, {"ok": False, "error": "需要 Content-Type: application/json"})
            return
        if not self.require_rate_limit("relay", "RATE_LIMIT_RELAY", 120):
            return
        payload = self.read_body()
        auth = str(self.headers.get("Authorization", "") or "")
        token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
        if not token:
            token = str(self.headers.get("X-Relay-Token", "") or "").strip()
        if not token:
            token = str(payload.get("token") or "").strip()
        relays, relay = relay_by_token(token)
        if relay is None:
            self.send_json(401, {"ok": False, "error": "token 无效"})
            return

        ipv6 = str(payload.get("ipv6") or "").strip()
        if ipv6:
            try:
                ip = ipaddress.ip_address(ipv6)
            except ValueError:
                self.send_json(400, {"ok": False, "error": "ipv6 无效"})
                return
            if ip.version != 6 or ip.is_link_local or ip.is_loopback or ip.is_unspecified:
                self.send_json(400, {"ok": False, "error": "ipv6 不是可用的全局地址"})
                return
        try:
            listen_port = int(payload.get("listen_port") or 0)
        except (TypeError, ValueError):
            self.send_json(400, {"ok": False, "error": "listen_port 无效"})
            return
        if listen_port <= 0 or listen_port > 65535:
            self.send_json(400, {"ok": False, "error": "listen_port 无效"})
            return
        try:
            connections = max(int(payload.get("connections") or 0), 0)
        except (TypeError, ValueError):
            connections = 0

        old_ip = str(relay.get("ipv6") or "")
        relay["last_seen"] = iso_now()
        if ipv6:
            relay["ipv6"] = ipv6
        relay["listen_port"] = listen_port
        relay["target"] = str(payload.get("target") or "")[:255]
        relay["version"] = str(payload.get("version") or "")[:64]
        relay["connections"] = connections
        save_relays(relays)
        if ipv6 and ipv6 != old_ip:
            print(
                f"[hy2-aio] relay online: {relay.get('name')} {ipv6}:{listen_port}",
                flush=True,
            )
        self.send_json(200, {"ok": True, "relay_id": relay.get("id"), "name": relay.get("name")})

    def handle_relay_add(self) -> None:
        payload = self.read_body()
        name = str(payload.get("name") or "home").strip()[:32] or "home"
        users = normalize_relay_users(payload.get("users"), set(load_users()))
        try:
            public_ipv6 = normalize_relay_public_ipv6(payload.get("public_ipv6"))
            target_ip_version = normalize_relay_target_ip_version(payload.get("target_ip_version"))
        except ValueError as error:
            self.send_json(400, {"ok": False, "error": str(error)})
            return
        relays = load_relays()
        relay = {
            "id": "r_" + secrets.token_hex(4),
            "name": name,
            "token": secrets.token_urlsafe(24),
            "created_at": iso_now(),
            "last_seen": "",
            "ipv6": "",
            "listen_port": 0,
            "target": "",
            "version": "",
            "connections": 0,
            "users": users,
            "public_ipv6": public_ipv6,
            "target_ip_version": target_ip_version,
        }
        relays.append(relay)
        save_relays(relays)
        env = load_env()
        config = relay_agent_config(env, relay)
        self.send_json(
            200,
            {
                "ok": True,
                "relay": {
                    **relay_public(relay),
                    "token": relay["token"],
                    "agent_config": config,
                    "cli": (
                        f"-panel-url {config['panel_url']} "
                        f"-relay-token {relay['token']} -relay-name {name}"
                    ),
                },
            },
        )

    def handle_relay_remove(self) -> None:
        payload = self.read_body()
        relay_id = str(payload.get("id") or "")
        if not relay_id:
            self.send_json(400, {"ok": False, "error": "缺少 id"})
            return
        relays = [relay for relay in load_relays() if str(relay.get("id")) != relay_id]
        save_relays(relays)
        self.send_json(200, {"ok": True})

    def handle_relay_token(self) -> None:
        payload = self.read_body()
        relay_id = str(payload.get("id") or "")
        for relay in load_relays():
            if str(relay.get("id")) == relay_id:
                self.send_json(200, {"ok": True, "token": relay.get("token") or ""})
                return
        self.send_json(404, {"ok": False, "error": "中转不存在"})

    def handle_relay_users(self) -> None:
        payload = self.read_body()
        relay_id = str(payload.get("id") or "")
        if not relay_id:
            self.send_json(400, {"ok": False, "error": "缺少 id"})
            return
        users = normalize_relay_users(payload.get("users"), set(load_users()))
        relays = load_relays()
        for relay in relays:
            if str(relay.get("id")) == relay_id:
                relay["users"] = users
                save_relays(relays)
                self.send_json(200, {"ok": True, "relay": relay_public(relay)})
                return
        self.send_json(404, {"ok": False, "error": "中转不存在"})

    def handle_relay_settings(self) -> None:
        payload = self.read_body()
        relay_id = str(payload.get("id") or "")
        if not relay_id:
            self.send_json(400, {"ok": False, "error": "缺少 id"})
            return
        try:
            public_ipv6 = normalize_relay_public_ipv6(payload.get("public_ipv6"))
            target_ip_version = (
                normalize_relay_target_ip_version(payload.get("target_ip_version"))
                if "target_ip_version" in payload
                else None
            )
        except ValueError as error:
            self.send_json(400, {"ok": False, "error": str(error)})
            return
        relays = load_relays()
        for relay in relays:
            if str(relay.get("id")) == relay_id:
                relay["public_ipv6"] = public_ipv6
                if target_ip_version is not None:
                    relay["target_ip_version"] = target_ip_version
                save_relays(relays)
                self.send_json(200, {"ok": True, "relay": relay_public(relay)})
                return
        self.send_json(404, {"ok": False, "error": "中转不存在"})

    def handle_relay_download_ticket(self) -> None:
        """Create a short-lived, signed download URL for a relay installer."""
        payload = self.read_body()
        relay_id = str(payload.get("id") or "")
        os_name = str(payload.get("os") or "windows").strip().lower()
        if os_name not in RELAY_ASSET_FILES:
            self.send_json(400, {"ok": False, "error": "不支持的系统"})
            return
        relay = next((item for item in load_relays() if str(item.get("id")) == relay_id), None)
        if relay is None:
            self.send_json(404, {"ok": False, "error": "中转不存在"})
            return
        env = load_env()
        filename = f"home-relay-{relay_safe_name(relay)}" + (".exe" if os_name == "windows" else "")
        self.send_json(
            200,
            {
                "ok": True,
                "url": relay_download_url(env, relay, os_name),
                "filename": filename,
            },
        )

    def handle_relay_self_update(self) -> None:
        """Stable agent endpoint: the relay token authorizes downloading its
        own configured installer. Used by the one-command install/update flow
        shown on the panel deploy page."""
        query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        os_name = (query.get("os") or ["windows"])[0].strip().lower()
        if os_name not in RELAY_ASSET_FILES:
            self.send_json(400, {"ok": False, "error": "不支持的系统"})
            return
        auth = str(self.headers.get("Authorization", "") or "")
        token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
        if not token:
            token = str(self.headers.get("X-Relay-Token", "") or "").strip()
        _, relay = relay_by_token(token)
        if relay is None:
            self.send_json(401, {"ok": False, "error": "token 无效"})
            return
        if not self.require_rate_limit("relay-self-update", "RATE_LIMIT_RELAY_DOWNLOAD", 60):
            return
        env = load_env()
        try:
            body = build_relay_installer(os_name, relay_installer_config(env, relay))
        except FileNotFoundError as error:
            self.send_json(503, {"ok": False, "error": str(error)})
            return
        except ValueError as error:
            self.send_json(500, {"ok": False, "error": str(error)})
            return
        filename = f"home-relay-{relay_safe_name(relay)}" + (".exe" if os_name == "windows" else "")
        self.send_binary_download(body, filename)

    def handle_relay_commands(self) -> None:
        """Return the stable install/update commands for the deploy page."""
        payload = self.read_body()
        relay_id = str(payload.get("id") or "")
        relay = next((item for item in load_relays() if str(item.get("id")) == relay_id), None)
        if relay is None:
            self.send_json(404, {"ok": False, "error": "中转不存在"})
            return
        try:
            install_dir = normalize_windows_install_dir(payload.get("install_dir"))
        except ValueError as error:
            self.send_json(400, {"ok": False, "error": str(error)})
            return
        self.send_json(200, {"ok": True, **relay_update_commands(load_env(), relay, install_dir)})

    def handle_relay_download(self, path: str) -> None:
        """Public download endpoint authenticated by a short-lived signature."""
        relay_id = path[len("/s/relay/download/"):].strip("/")
        query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        os_name = (query.get("os") or [""])[0].strip().lower()
        signature = (query.get("sig") or [""])[0].strip()
        try:
            expires = int((query.get("exp") or [""])[0])
        except ValueError:
            self.send_json(400, {"ok": False, "error": "下载参数无效"})
            return
        if not relay_id or os_name not in RELAY_ASSET_FILES:
            self.send_json(404, {"ok": False, "error": "下载参数无效"})
            return
        if expires < int(time.time()):
            self.send_json(403, {"ok": False, "error": "下载链接已过期，请回面板重新生成"})
            return
        env = load_env()
        expected = relay_download_signature(env, relay_id, os_name, expires)
        if not hmac.compare_digest(expected, signature):
            self.send_json(403, {"ok": False, "error": "下载链接无效"})
            return
        relay = next((item for item in load_relays() if str(item.get("id")) == relay_id), None)
        if relay is None:
            self.send_json(404, {"ok": False, "error": "中转不存在"})
            return
        if not self.require_rate_limit("relay-download", "RATE_LIMIT_RELAY_DOWNLOAD", 60):
            return
        try:
            body = build_relay_installer(os_name, relay_installer_config(env, relay))
        except FileNotFoundError as error:
            self.send_json(503, {"ok": False, "error": str(error)})
            return
        except ValueError as error:
            self.send_json(500, {"ok": False, "error": str(error)})
            return
        filename = f"home-relay-{relay_safe_name(relay)}" + (".exe" if os_name == "windows" else "")
        self.send_binary_download(body, filename)

    def do_POST(self) -> None:
        path = self.path.split("?", 1)[0]
        if path == "/s/relay/heartbeat":
            self.handle_relay_heartbeat()
            return
        if not self.require_api_secret():
            return
        if not self.require_same_origin():
            return
        # 只收 application/json：text/plain 简单请求可绕过 CORS 预检，
        # 是 CSRF 的载体；JSON 类型会触发预检，浏览器侧直接挡住。
        content_type = str(self.headers.get("Content-Type", "") or "")
        content_type = content_type.split(";", 1)[0].strip().lower()
        if content_type != "application/json":
            self.send_json(415, {"ok": False, "error": "需要 Content-Type: application/json"})
            return
        if not self.require_rate_limit("api", "RATE_LIMIT_API", 120):
            return
        path = self.path.split("?", 1)[0]
        if path == "/relay/add":
            self.handle_relay_add()
            return
        if path == "/relay/remove":
            self.handle_relay_remove()
            return
        if path == "/relay/token":
            self.handle_relay_token()
            return
        if path == "/relay/users":
            self.handle_relay_users()
            return
        if path == "/relay/download-ticket":
            self.handle_relay_download_ticket()
            return
        if path == "/relay/commands":
            self.handle_relay_commands()
            return
        if path == "/relay/settings":
            self.handle_relay_settings()
            return
        try:
            if path == "/hy2/off":
                data = hy2_turn_off()
                self.send_json(
                    200,
                    {
                        "ok": True,
                        "hy2_enabled": False,
                        "generated_at": data["generated_at"],
                    },
                )
                return
            if path == "/ports":
                payload = self.read_body()
                target = str(payload.get("target", "")).strip().lower()
                value = str(payload.get("value", "")).strip()
                try:
                    ok_done = request_port_change(target, value)
                except ValueError as error:
                    self.send_json(400, {"ok": False, "error": str(error)})
                    return
                if not ok_done:
                    self.send_json(500, {"ok": False, "error": "端口变更超时（root 侧未响应）"})
                    return
                # 后端被 port 流程重启过，读一下最新状态回给前端
                data = collect()
                self.send_json(
                    200,
                    {"ok": True, "target": target, "value": value, "generated_at": data["generated_at"]},
                )
                return
            if path == "/hy2/on":
                try:
                    data = hy2_turn_on()
                except ValueError as error:
                    self.send_json(400, {"ok": False, "error": str(error)})
                    return
                self.send_json(
                    200,
                    {
                        "ok": True,
                        "hy2_enabled": True,
                        "generated_at": data["generated_at"],
                    },
                )
                return
            if path == "/vless/off":
                data = xray_turn_off()
                self.send_json(
                    200,
                    {
                        "ok": True,
                        "vless_enabled": False,
                        "generated_at": data["generated_at"],
                    },
                )
                return
            if path == "/vless/on":
                try:
                    data = xray_turn_on()
                except ValueError as error:
                    self.send_json(400, {"ok": False, "error": str(error)})
                    return
                self.send_json(
                    200,
                    {
                        "ok": True,
                        "vless_enabled": True,
                        "generated_at": data["generated_at"],
                    },
                )
                return
            if path == "/sync":
                data = collect()
                self.send_json(200, {"ok": True, "generated_at": data["generated_at"]})
                return
            if path == "/restart":
                data = request_restart_services()
                self.send_json(200, {"ok": True, "generated_at": data["generated_at"]})
                return
            if path == "/upgrade/check":
                result = check_upgrade_status()
                self.send_json(200, result)
                return
            if path == "/upgrade":
                request_upgrade()
                self.send_json(200, {"ok": True, "started": True})
                return
            if path == "/logs/export":
                payload = self.read_body()
                range_key = str(payload.get("range", "24h") or "24h").strip() or "24h"
                try:
                    body, filename = export_service_logs(range_key)
                except ValueError as error:
                    self.send_json(400, {"ok": False, "error": str(error)})
                    return
                except RuntimeError as error:
                    self.send_json(500, {"ok": False, "error": str(error)})
                    return
                self.send_text_download(body, filename)
                return
            if path == "/backup":
                data = collect(run_backup=False)
                backup = create_backup(force=True)
                self.send_json(
                    200,
                    {
                        "ok": True,
                        "generated_at": data["generated_at"],
                        "backup": str(backup) if backup else None,
                    },
                )
                return
            if path == "/user/credentials":
                self.handle_user_credentials(self.read_body())
                return
            if path == "/notify/get":
                self.send_json(200, {"ok": True, "config": load_notify_config()})
                return
            if path == "/mode/get":
                payload = self.read_body()
                try:
                    result = get_client_mode(str(payload.get("username", "")).strip())
                except ValueError as error:
                    self.send_json(400, {"ok": False, "error": str(error)})
                    return
                self.send_json(200, {"ok": True, **result})
                return
            if path == "/mode/save":
                payload = self.read_body()
                try:
                    result = save_client_mode(payload)
                except ValueError as error:
                    self.send_json(400, {"ok": False, "error": str(error)})
                    return
                self.send_json(200, {"ok": True, **result})
                return
            if path == "/sub-clients/reset-all":
                cleared = reset_all_subscription_clients()
                publish_users_to_panel(load_users(), iso_now())
                self.send_json(200, {"ok": True, "cleared_users": cleared})
                return
            if path == "/notify/save":
                try:
                    saved = save_notify_config(self.read_body())
                except ValueError as error:
                    self.send_json(400, {"ok": False, "error": str(error)})
                    return
                self.send_json(200, {"ok": True, "config": saved})
                return
            if path == "/notify/test":
                body = self.read_body()
                try:
                    cfg = (
                        normalize_notify_config(body)
                        if body
                        else load_notify_config()
                    )
                    sent = dispatch_notification(
                        cfg,
                        "HY2 AIO 测试通知",
                        "如果你看到这条消息，说明告警通知通道已连通。",
                        raise_on_error=True,
                    )
                except (ValueError, RuntimeError) as error:
                    self.send_json(400, {"ok": False, "error": str(error)})
                    return
                self.send_json(200, {"ok": True, "sent": sent})
                return
            if path == "/user/traffic":
                payload = self.read_body()
                try:
                    data = user_traffic_analysis(str(payload.get("username", "")).strip())
                except ValueError as error:
                    self.send_json(400, {"ok": False, "error": str(error)})
                    return
                self.send_json(200, {"ok": True, **data})
                return
            if path == "/user/kick":
                # 只断开现有连接，不动 users.json —— 跟他重连还会成功。
                # 跟「禁用」的区别就在这里：禁用是先屏蔽再踢（回不来），
                # 这个是纯踢（想让他换个 IP 重连就用这个）。
                payload = self.read_body()
                username = str(payload.get("username", "")).strip()
                if not USERNAME_PATTERN.fullmatch(username):
                    self.send_json(400, {"ok": False, "error": "用户名格式错误"})
                    return
                if username not in load_users():
                    self.send_json(400, {"ok": False, "error": "用户不存在"})
                    return
                kicked = kick_user_safely(username)
                if kicked:
                    self.send_json(200, {"ok": True, "kicked": kicked})
                else:
                    self.send_json(
                        200, {"ok": True, "kicked": 0, "message": "没有可断开的连接（或 Hysteria 未运行）"}
                    )
                return
            if path in (
                "/user/note",
                "/user/limits",
                "/user/disable",
                "/user/enable",
                "/user/add",
                "/user/remove",
                "/user/rotate",
            ):
                action = path[6:] if path.startswith("/user/") else path.lstrip("/")
                self.handle_user_change(action, self.read_body())
                return
        except PermissionError as error:
            self.send_json(500, {"ok": False, "error": str(error)})
            print(f"[hy2-aio] api permission error: {error}", flush=True)
            return
        except RuntimeError as error:
            self.send_json(500, {"ok": False, "error": str(error)})
            print(f"[hy2-aio] api runtime error: {error}", flush=True)
            return
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return
        except Exception as error:
            try:
                self.send_json(500, {"ok": False, "error": "内部错误"})
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                return
            print(f"[hy2-aio] api error: {error}", flush=True)
            return
        self.send_error(404)


def _sync_rulesets_background() -> None:
    try:
        sync_rulesets()
    except Exception as error:
        print(f"[hy2-aio] background ruleset sync failed: {error}", flush=True)


def collector_loop() -> None:
    global LAST_RULES_SYNC
    failures = 0
    while True:
        try:
            collect()
            failures = 0
        except Exception as error:
            failures += 1
            print(f"[hy2-aio] collect failed ({failures}): {error}", flush=True)
        now = time.time()
        if now - LAST_RULES_SYNC >= RULES_REFRESH_INTERVAL:
            LAST_RULES_SYNC = now
            threading.Thread(
                target=_sync_rulesets_background, daemon=True, name="hy2-aio-rules-sync"
            ).start()
        for idx in range(4):
            time.sleep(15)
            if idx < 3:
                _quick_enforce_online_limits()


def main() -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    WEB_DIR.mkdir(parents=True, exist_ok=True)
    DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
    RULES_DIR.mkdir(parents=True, exist_ok=True)
    try:
        check_runtime_permissions()
    except Exception as error:
        print(f"[hy2-aio] permission check failed: {error}", flush=True)
    try:
        collect()
    except Exception as error:
        print(f"[hy2-aio] initial collect failed: {error}", flush=True)
    threading.Thread(target=collector_loop, daemon=True).start()
    ThreadingHTTPServer(LISTEN, Handler).serve_forever()


if __name__ == "__main__":
    main()
