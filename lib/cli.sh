#!/usr/bin/env bash
# cli.sh - 状态/账号/同步等命令 + 交互菜单

status_cmd() {
  need_root status
  read_env
  local port_suffix="" status_ports
  [ "${PANEL_PORT:-443}" != "443" ] && port_suffix=":${PANEL_PORT}"
  echo "HY2 AIO v${AIO_VERSION:-unknown}"
  echo "面板：https://$(url_host "$DOMAIN")${port_suffix}/${PANEL_PATH}/"
  if command -v port_hop_enabled >/dev/null 2>&1 && port_hop_enabled; then
    echo "Hysteria UDP：$(hop_range)（端口跳跃，间隔 ${PORT_HOP_INTERVAL:-30}s）"
  else
    echo "Hysteria UDP：${HY2_PORT:-443}"
  fi
echo "VLESS TCP：${XRAY_PORT:-${HY2_PORT:-443}}"
  # 内核版本：低于脚本内置的默认版本时提示可以升级（不自动升级，避免
  # 在用户不知情的情况下换二进制）。
  local hver="" target
  hver="$(hysteria_installed_version 2>/dev/null || true)"
  target="$(version_extract "${HYSTERIA_VERSION:-v2.14.0}")"
  if [ -n "$hver" ]; then
    echo "Hysteria 内核：v${hver}"
    if [ -n "$target" ] && version_is_newer "$target" "$hver"; then
      echo "  可升级到 v${target}：hy2 upgrade"
    fi
  else
    echo "Hysteria 内核：未安装"
  fi
  echo "统计 API：127.0.0.1:${STATS_PORT}"
  echo "面板后端：${BACKEND_HOST}:${BACKEND_PORT}"
  if command -v obfs_is_enabled >/dev/null 2>&1 && obfs_is_enabled; then
    echo "混淆：on (salamander)"
  else
    echo "混淆：off"
  fi
  echo "QUIC 保活：${QUIC_KEEP_ALIVE_PERIOD:-5s} / idle ${QUIC_MAX_IDLE_TIMEOUT:-30s}"
  if [ -f "${HY2_OFF_FILE:-/etc/hy2-aio/hy2.off}" ]; then
    echo "Hysteria：已关闭（开启：hy2 on）"
  fi
  echo
  systemctl --no-pager --full status \
    hysteria-server.service hy2-xray.service hy2-aio.service caddy.service \
    | sed -n '1,60p' || true
  echo
  status_ports="${PANEL_PORT}|${STATS_PORT}|${BACKEND_PORT}|${HY2_PORT}"
  if [ -n "${XRAY_PORT:-}" ] && [ "$XRAY_PORT" != "$HY2_PORT" ] && [ "$XRAY_PORT" != "$PANEL_PORT" ]; then
    status_ports="${status_ports}|${XRAY_PORT}"
  fi
  ss -lntup | grep -E ":(${status_ports})\\b" || true
}

show_cmd() {
  need_root show
  read_env
  write_access_file
  cat "$ACCESS_FILE"
}

panel_cmd() {
  need_root panel
  read_env
  local port_suffix=""
  [ "${PANEL_PORT:-443}" != "443" ] && port_suffix=":${PANEL_PORT}"
  echo "面板地址：https://$(url_host "$DOMAIN")${port_suffix}/${PANEL_PATH}/"
  echo "面板账号：${PANEL_USER}"
  echo "面板密码：${PANEL_PASS}"
}

sync_cmd() {
  need_root sync
  read_env
  api_post sync
  echo
}

logs_cmd() {
  need_root logs
  local lines="${1:-120}"
  [[ "$lines" =~ ^[0-9]+$ ]] || die "行数必须是非负整数，例如：hy2 logs 200"
  journalctl -u hysteria-server.service -u hy2-xray.service -u hy2-aio.service -u caddy.service \
    --no-pager -n "$lines"
}

restart_cmd() {
  need_root restart
  read_env
  ensure_hysteria_config_perms
  systemctl daemon-reload
  if [ -f "${HY2_OFF_FILE:-/etc/hy2-aio/hy2.off}" ]; then
    log "Hysteria 已关闭，跳过重启（开启：hy2 on）"
  else
    # 先停再清残留链再起：Hysteria 上次若被秒杀，NAT 链可能没删干净，
    # 下次启动 `iptables -N` 撞名会 FATAL（Chain already exists），服务彻底起不来。
    # 顺序必须是 stop → clean → start，运行中清理会中断在线转发。
    systemctl stop hysteria-server.service 2>/dev/null || true
    if clean_hysteria_nat_rules; then
      log "已清理 Hysteria 遗留的 NAT 重定向规则"
    fi
    systemctl start hysteria-server.service
    wait_hysteria_stats_api
  fi
  systemctl restart hy2-aio.service

  # config.env 里的 XRAY_PORT 可能被手工改过（比如端口被运营商干扰需要换口），
  # 但 xray.json 只在用户变更时重建 —— 单纯 restart 不会刷新，导致「改了 env
  # 却不生效」。这里比对两者，不一致就触发一次重建（走后端 sync，它会重读
  # config.env 并调 rebuild_xray.py），再拉起 Xray。
  local want_xray_port got_xray_port
  want_xray_port="${XRAY_PORT:-}"
  if [ -n "$want_xray_port" ] && [ -f "${XRAY_CONFIG:-/etc/hy2-aio/xray.json}" ]; then
    got_xray_port="$(python3 - "$XRAY_CONFIG" <<'PY'
import json, sys
try:
    inbounds = json.load(open(sys.argv[1], encoding="utf-8")).get("inbounds", [])
    ports = {str(i.get("port")) for i in inbounds if i.get("port")}
    print(next(iter(ports)) if len(ports) == 1 else "")
except Exception:
    print("")
PY
)"
    if [ -n "$got_xray_port" ] && [ "$got_xray_port" != "$want_xray_port" ]; then
      log "检测到 Xray 端口配置变化（$got_xray_port → $want_xray_port），重建配置"
      if [ -x "${XRAY_REBUILD_FILE:-}" ]; then
        "$XRAY_REBUILD_FILE" || warn "rebuild_xray.py 执行失败"
        chown hy2-aio:hy2-aio "$XRAY_CONFIG" 2>/dev/null || true
        chmod 0640 "$XRAY_CONFIG" 2>/dev/null || true
      fi
      wait_backend_ready 10 || true
      api_post sync >/dev/null 2>&1 || true
    fi
  fi

  if ! xray_is_off && hy2_has_enabled_user 2>/dev/null; then
    restart_hy2_xray_or_die
  fi
  systemctl restart caddy.service
  sleep 2
  status_cmd
}

wait_hysteria_stats_api() {
  local port="${STATS_PORT:-9999}"
  if python3 - "$port" <<'PY'
import socket
import sys
import time

port = int(sys.argv[1])
deadline = time.time() + 5
while time.time() < deadline:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.4):
            raise SystemExit(0)
    except OSError:
        time.sleep(0.2)
raise SystemExit(1)
PY
  then
    return 0
  fi
  warn "Hysteria 统计接口 127.0.0.1:${port} 暂未就绪，面板可能短暂无法读取流量"
}

hy2_off_cmd() {
  need_root off
  read_env
  hy2_set_off_flag
  systemctl stop hysteria-server.service
  systemctl restart hy2-aio.service || true
  log "Hysteria 已关闭。开启：hy2 on"
}

hy2_on_cmd() {
  need_root on
  read_env
  hy2_has_enabled_user || die "请先启用至少一个用户"
  hy2_clear_off_flag
  "$REBUILD_FILE"
  chown hysteria:hysteria "$HYSTERIA_CONFIG" 2>/dev/null || true
  chmod 0660 "$HYSTERIA_CONFIG" 2>/dev/null || true
  systemctl restart hysteria-server.service
  wait_hysteria_stats_api
  systemctl restart hy2-aio.service || true
  log "Hysteria 已开启"
}

update_cmd() {
  local target="${1:-hysteria}"
  case "$target" in
    ""|hysteria|hy2)
      need_root update
      log "升级 Hysteria 2（钉死版本 + SHA256）"
      install_hysteria 1
      if [ -f "${HY2_OFF_FILE:-/etc/hy2-aio/hy2.off}" ]; then
        log "Hysteria 已关闭，内核已更新（开启：hy2 on）"
      else
        systemctl restart hysteria-server.service
      fi
      hysteria version || true
      ;;
    xray|vless|reality)
      update_xray_cmd
      ;;
    *)
      die "未知内核：${target}。请用：hy2 update  或  hy2 update-xray"
      ;;
  esac
}

update_xray_cmd() {
  need_root update-xray
  log "升级 Xray-core（钉死版本 + SHA256，按当前 CPU 架构拉取）"
  install_xray 1
  if hy2_has_enabled_user; then
    restart_hy2_xray_or_die
  else
    systemctl stop hy2-xray.service || true
    log "当前无启用用户，Xray 内核已更新（启用用户后会自动拉起）"
  fi
  xray version || true
}

soft_read_env_for_uninstall() {
  # Uninstall must still work when config.env is missing or historically invalid.
  if [ -f "$ENV_FILE" ]; then
    local line key value
    while IFS= read -r line || [ -n "$line" ]; do
      line="${line#"${line%%[![:space:]]*}"}"
      line="${line%"${line##*[![:space:]]}"}"
      [ -z "$line" ] && continue
      case "$line" in
        \#*) continue ;;
        *=*) ;;
        *) continue ;;
      esac
      key="${line%%=*}"
      value="${line#*=}"
      [[ "$key" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] || continue
      printf -v "$key" '%s' "$value"
      export "$key"
    done < "$ENV_FILE"
  fi
  HY2_PORT="${HY2_PORT:-443}"
  PANEL_PORT="${PANEL_PORT:-443}"
  API_SECRET="${API_SECRET:-}"
}

uninstall_cmd() {
  need_root uninstall
  soft_read_env_for_uninstall
  local answer="${HY2_YES:-}"
  if [ "$answer" != "1" ]; then
    echo "将完全卸载 HY2 AIO，卸载后不留残留（可直接重新安装）："
    echo "  1. 逐个停止：hy2-aio / hy2-xray / hysteria-server / caddy 与 reload 单元"
    echo "  2. 卸载 Hysteria / Xray / Caddy，删除全部配置、数据、面板、用户、防火墙规则"
    echo "  3. 删除 $CONFIG_DIR、$STATE_DIR、$ROLLBACK_DIR、$HYSTERIA_DIR（不可恢复）"
    echo "如需保留用户/流量数据，请先执行：hy2 backup"
    read -r -p "确认完全卸载？输入 YES：" answer
    [ "$answer" = "YES" ] || die "已取消"
  fi

  # 1) 逐个停止服务，确保端口全部释放（不影响重装）
  log "停止服务"
  local unit
  for unit in \
    hy2-aio.service \
    hy2-xray.service \
    hysteria-server.service \
    hy2-aio-reload-hysteria.path \
    hy2-aio-reload-hysteria.service \
    hy2-aio-reload-xray.path \
    hy2-aio-reload-xray.service \
    caddy.service
  do
    systemctl disable "$unit" >/dev/null 2>&1 || true
    systemctl stop "$unit" >/dev/null 2>&1 || true
    if systemctl is-active --quiet "$unit" 2>/dev/null; then
      warn "$unit 未停止，强制终止"
      systemctl kill -s SIGKILL "$unit" >/dev/null 2>&1 || true
      systemctl stop "$unit" >/dev/null 2>&1 || true
    fi
  done

  # 2) 移除管理组件
  remove_hy2_cli
  rm -f \
    "$SERVICE_FILE" \
    "$HYSTERIA_SERVICE_FILE" \
    "$XRAY_SERVICE_FILE" \
    "$RELOAD_PATH_FILE" \
    "$RELOAD_SERVICE_FILE" \
    "$XRAY_RELOAD_PATH_FILE" \
    "$XRAY_RELOAD_SERVICE_FILE" \
    "$CADDY_SERVICE_FILE"
  rm -rf "${HYSTERIA_DROPIN_DIR:-/etc/systemd/system/hysteria-server.service.d}"
  rm -rf "$APP_DIR" "$WEB_DIR"
  rm -f /run/hy2-aio/reload-hysteria /run/hy2-aio/hysteria-cmd \
    /run/hy2-aio/reload-xray /run/hy2-aio/xray-cmd

  # 3) 逐个完全卸载组件
  log "卸载 Hysteria"
  rm -f "$HYSTERIA_BIN"

  log "卸载 Xray"
  rm -f "$XRAY_BIN"

  log "卸载 Caddy"
  local caddy_bin
  caddy_bin="$(command -v caddy 2>/dev/null || true)"
  if [ -n "$caddy_bin" ] && command -v dpkg >/dev/null 2>&1 && dpkg -S "$caddy_bin" >/dev/null 2>&1; then
    DEBIAN_FRONTEND=noninteractive apt-get purge -y caddy >/dev/null 2>&1 \
      || warn "apt 卸载 caddy 失败，继续清理文件"
  elif command -v rpm >/dev/null 2>&1 && rpm -q caddy >/dev/null 2>&1; then
    if command -v dnf >/dev/null 2>&1; then
      dnf remove -y caddy >/dev/null 2>&1 || warn "dnf 卸载 caddy 失败，继续清理文件"
    elif command -v zypper >/dev/null 2>&1; then
      zypper --non-interactive remove caddy >/dev/null 2>&1 || warn "zypper 卸载 caddy 失败，继续清理文件"
    else
      yum remove -y caddy >/dev/null 2>&1 || warn "yum 卸载 caddy 失败，继续清理文件"
    fi
  fi
  rm -f "$CADDY_BIN" "$CADDY_APT_LIST" "$CADDY_APT_LIST.disabled" "$CADDY_APT_KEYRING"
  rm -rf "$CADDY_DIR" "$CADDY_DATA_DIR" "$CADDY_LOG_DIR"

  # 4) 清理 fail2ban / 内核参数 / 防火墙
  if declare -F remove_fail2ban_panel >/dev/null 2>&1; then
    remove_fail2ban_panel
  else
    rm -f /etc/fail2ban/filter.d/hy2-caddy-auth.conf /etc/fail2ban/jail.d/hy2-caddy-auth.conf
  fi
  if declare -F remove_hy2_sysctl >/dev/null 2>&1; then
    remove_hy2_sysctl
  else
    rm -f /etc/sysctl.d/99-hy2-aio.conf
  fi
  if declare -F remove_hy2_firewall_rules >/dev/null 2>&1; then
    remove_hy2_firewall_rules || true
  fi

  # 5) 删除配置、数据与用户
  rm -rf "$CONFIG_DIR" "$STATE_DIR" "$ROLLBACK_DIR" "$HYSTERIA_DIR" "$HYSTERIA_HOME_DIR"
  rm -f "$ACCESS_FILE"
  local u
  for u in hy2-aio hysteria caddy; do
    id "$u" >/dev/null 2>&1 || continue
    userdel "$u" >/dev/null 2>&1 || warn "用户 $u 删除失败（可能仍被占用）"
    if getent group "$u" >/dev/null 2>&1; then
      groupdel "$u" >/dev/null 2>&1 || true
    fi
  done

  systemctl daemon-reload 2>/dev/null || true

  # 6) 验证无残留
  local p leftover=""
  for p in \
    "$CONFIG_DIR" "$STATE_DIR" "$ROLLBACK_DIR" "$HYSTERIA_DIR" "$HYSTERIA_HOME_DIR" "$APP_DIR" "$WEB_DIR" \
    "$HYSTERIA_BIN" "$XRAY_BIN" "$CADDY_BIN" "$CADDY_APT_LIST"
  do
    [ -e "$p" ] && leftover="${leftover} ${p}"
  done
  [ -n "$leftover" ] && warn "仍有残留：$leftover"
  log "HY2 AIO 已完全卸载，可直接重新安装"
}

cert_cmd() {
  need_root cert
  read_env
  local domain="${DOMAIN:-}" panel_port="${PANEL_PORT:-443}" i cert_info
  [ -n "$domain" ] || die "config.env 缺少 DOMAIN"
  command -v caddy >/dev/null 2>&1 || die "未安装 Caddy"
  [ -f "$CADDY_FILE" ] || die "缺少 Caddyfile：$CADDY_FILE"

  log "重新申请 ${domain} 的 HTTPS 证书"
  if ! ss -lnt 2>/dev/null | grep -qE '[:.]80([^0-9]|$)'; then
    warn "本机没有进程监听 TCP 80；HTTP-01 验证要求外网能访问本机 80 端口（云安全组/防火墙需放行 TCP 80）"
  fi

  # 清掉该域名的旧证书状态（失败缓存与本地自签兜底），强制重新向 CA 申请
  rm -rf "$CADDY_DATA_DIR/certificates"/*/"$domain" \
    "$CADDY_DATA_DIR/.local/share/caddy/certificates"/*/"$domain" 2>/dev/null || true

  if ! systemctl restart caddy.service; then
    journalctl -u caddy.service --no-pager -n 40 >&2 || true
    die "Caddy 启动失败，无法申请证书"
  fi

  for i in $(seq 1 12); do
    sleep 5
    if [[ "$domain" == *:* ]]; then
      cert_info="$(echo | openssl s_client -connect "127.0.0.1:${panel_port}" 2>/dev/null \
        | openssl x509 -noout -subject -issuer -enddate 2>/dev/null || true)"
    else
      cert_info="$(echo | openssl s_client -connect "127.0.0.1:${panel_port}" -servername "$domain" 2>/dev/null \
        | openssl x509 -noout -subject -issuer -enddate 2>/dev/null || true)"
    fi
    if [ -n "$cert_info" ] && ! printf '%s\n' "$cert_info" | grep -qi 'caddy local authority'; then
      log "证书已签发："
      printf '%s\n' "$cert_info"
      return 0
    fi
  done
  warn "等待约 1 分钟仍未拿到受信任证书（当前仍是本地自签兜底证书）"
  warn "常见原因：云安全组未放行 TCP 80、域名未解析到本机公网 IP、面板端口被占用"
  journalctl -u caddy.service --no-pager -n 20 >&2 || true
  return 1
}

menu_call() {
  local fn="$1"
  shift || true
  if ! declare -F "$fn" >/dev/null 2>&1; then
    echo "当前版本缺少命令：$fn"
    echo "请先执行：hy2 upgrade"
    return 1
  fi
  "$fn" "$@"
}

menu_toggle_user() {
  local username="" state
  read -r -p "请输入用户名：" username
  [ -n "$username" ] || { echo "用户名不能为空"; return 1; }
  [ -f "$USERS_FILE" ] || { echo "找不到用户文件"; return 1; }
  state="$(python3 - "$USERS_FILE" "$username" <<'PY'
import json, sys
path, name = sys.argv[1], sys.argv[2]
users = json.load(open(path, encoding="utf-8"))
if name not in users:
    raise SystemExit(f"用户不存在：{name}")
value = users[name].get("disabled", False)
if isinstance(value, str):
    disabled = value.strip().lower() in ("1", "true", "yes", "on")
elif isinstance(value, (int, float)) and not isinstance(value, bool):
    disabled = value != 0
else:
    disabled = bool(value)
print("enable" if disabled else "disable")
PY
)" || return 1
  modify_user "$state" "$username"
}

menu_install_help() {
  if [ -f "${ENV_FILE:-/etc/hy2-aio/config.env}" ]; then
    echo "本机已安装，不能重复 install。"
    echo "跨版本升级请选「1) 升级 HY2 AIO」，或执行：hy2 upgrade && hy2 restart"
    return 0
  fi
  if declare -F install_stack >/dev/null 2>&1; then
    install_stack
    return $?
  fi
  echo "新机安装请执行："
  echo "  curl -fsSL https://raw.githubusercontent.com/serendip215-cell/hy2-allin-one/main/hy2.sh -o hy2.sh && sudo bash hy2.sh install"
}

UPDATE_HINT=""
UPDATE_CHECK_FILE="${STATE_DIR}/update-check.json"
UPDATE_CHECK_TTL=3600

normalize_hint_version() {
  local v="${1:-}"
  v="${v#"${v%%[![:space:]]*}"}"
  v="${v%"${v##*[![:space:]]}"}"
  v="${v#v}"
  printf '%s' "$v"
}

print_update_hint() {
  if [ -n "${UPDATE_HINT:-}" ]; then
    echo "${UPDATE_HINT}"
  fi
}

refresh_update_hint() {
  UPDATE_HINT=""
  local slug current latest now payload
  slug="${HY2_REPO:-${REPO_SLUG:-serendip215-cell/hy2-allin-one}}"
  current="$(normalize_hint_version "${AIO_VERSION:-${SCRIPT_VERSION:-}}")"
  [ -n "$current" ] || return 0
  now="$(date +%s)"

  if [ -f "$UPDATE_CHECK_FILE" ]; then
    if latest="$(python3 - "$UPDATE_CHECK_FILE" "$now" "$UPDATE_CHECK_TTL" <<'PY' 2>/dev/null
import json, sys
path, now, ttl = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
data = json.load(open(path, encoding="utf-8"))
checked = int(data.get("checked_at") or 0)
if now - checked >= ttl:
    raise SystemExit(1)
print(str(data.get("latest") or "").strip())
PY
)"; then
      latest="$(normalize_hint_version "$latest")"
      if [ -n "$latest" ] && version_is_newer "$latest" "$current"; then
        UPDATE_HINT="当前 v${current} · 可升级 v${latest}（hy2 upgrade && hy2 restart）"
      fi
      return 0
    fi
  fi

  payload="$(curl -fsSL --connect-timeout 2 --max-time 3 \
    -H 'Cache-Control: no-cache' -H 'Pragma: no-cache' \
    "https://api.github.com/repos/${slug}/releases/latest" 2>/dev/null)" || return 0
  latest="$(printf '%s' "$payload" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("tag_name") or "")' 2>/dev/null)" || return 0
  latest="$(normalize_hint_version "$latest")"
  [ -n "$latest" ] || return 0

  python3 - "$UPDATE_CHECK_FILE" "$now" "$latest" <<'PY' 2>/dev/null || true
import json, sys
from pathlib import Path
path = Path(sys.argv[1])
path.parent.mkdir(parents=True, exist_ok=True)
path.write_text(json.dumps({"checked_at": int(sys.argv[2]), "latest": sys.argv[3]}, ensure_ascii=False) + "\n", encoding="utf-8")
PY

  if version_is_newer "$latest" "$current"; then
    UPDATE_HINT="当前 v${current} · 可升级 v${latest}（hy2 upgrade && hy2 restart）"
  fi
}

menu_upgrade() {
  local hy2_bin="${SELF_INSTALL:-/usr/local/bin/hy2}" bootstrap=""
  if [ -x "$hy2_bin" ]; then
    # 不用 exec，升级完还能回菜单
    "$hy2_bin" upgrade
    return $?
  fi
  # Re-enter bootstrap so upgrade fetches remote modules instead of repairing this checkout.
  if [ -f "${SCRIPT_DIR}/hy2.sh" ]; then
    bootstrap="${SCRIPT_DIR}/hy2.sh"
  elif [ -f "$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/hy2.sh" ]; then
    bootstrap="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/hy2.sh"
  fi
  if [ -n "$bootstrap" ]; then
    bash "$bootstrap" upgrade
    return $?
  fi
  echo "请执行：hy2 upgrade"
  return 1
}

_menu_env_val() {
  local key="$1" env_file="${HY2_ENV_FILE:-${ENV_FILE:-/etc/hy2-aio/config.env}}"
  [ -r "$env_file" ] || return 0
  awk -F= -v k="$key" '$1==k {gsub(/\r/,""); print substr($0, index($0,"=")+1); exit}' "$env_file" 2>/dev/null || true
}

_menu_svc_badge() {
  local svc="$1" off_file="${2:-}"
  if [ -n "$off_file" ] && [ -f "$off_file" ]; then
    printf '%s' "○已关"
    return 0
  fi
  if command -v systemctl >/dev/null 2>&1 && systemctl is-active --quiet "$svc" 2>/dev/null; then
    printf '%s' "●运行"
  elif command -v systemctl >/dev/null 2>&1; then
    printf '%s' "✖停止"
  else
    printf '%s' "-"
  fi
}

show_menu_status() {
  local hy2_s xray_s aio_s caddy_s pub4 pub6 dom pport port_suffix="" net_desc panel_url
  hy2_s="$(_menu_svc_badge hysteresis-server.service "${HY2_OFF_FILE:-/etc/hy2-aio/hy2.off}")"
  xray_s="$(_menu_svc_badge hy2-xray.service "${XRAY_OFF_FILE:-/etc/hy2-aio/xray.off}")"
  aio_s="$(_menu_svc_badge hy2-aio.service)"
  caddy_s="$(_menu_svc_badge caddy.service)"
  pub4="$(_menu_env_val PUBLIC_IP)"
  pub6="$(_menu_env_val PUBLIC_IPV6)"
  dom="$(_menu_env_val DOMAIN)"
  pport="$(_menu_env_val PANEL_PORT)"
  [ -n "$pport" ] && [ "$pport" != "443" ] && port_suffix=":${pport}"

  if [ -n "$pub4" ]; then
    case "$pub4" in
      *:*) net_desc="纯 IPv6（${pub4}）" ;;
      *)
        if [ -n "$pub6" ]; then
          net_desc="IPv4 + IPv6 双栈（${pub4} / ${pub6}）"
        else
          net_desc="纯 IPv4（${pub4}）"
        fi
        ;;
    esac
  else
    net_desc="未检测到配置"
  fi
  echo "状态：HY2 ${hy2_s}  |  Xray ${xray_s}  |  面板 ${aio_s}  |  Caddy ${caddy_s}"
  echo "网络：${net_desc}"
  if [ -n "$dom" ]; then
    if declare -F url_host >/dev/null 2>&1; then
      panel_url="https://$(url_host "$dom")${port_suffix}/$(_menu_env_val PANEL_PATH)/"
    else
      panel_url="https://${dom}${port_suffix}/$(_menu_env_val PANEL_PATH)/"
    fi
    echo "面板：${panel_url}"
  fi
}

menu_users_submenu() {
  local sub username note
  menu_call users_cmd || true
  echo
  echo "── 用户管理 ──────────────────────────────────────────────"
  echo "  1) 添加用户    2) 删除用户    3) 禁用/启用用户"
  echo "  4) 轮换密钥    5) 设置备注    0) 返回上级"
  read -r -p "请选择 [0-5]: " sub || sub="0"
  case "$sub" in
    0|"") return 1 ;;
    1)
      read -r -p "请输入用户名：" username || username=""
      [ -n "$username" ] || { echo "已取消"; return 1; }
      menu_call modify_user "add-user" "$username"
      ;;
    2)
      read -r -p "请输入用户名：" username || username=""
      [ -n "$username" ] || { echo "已取消"; return 1; }
      menu_call modify_user "remove-user" "$username"
      ;;
    3) menu_toggle_user ;;
    4)
      read -r -p "请输入用户名：" username || username=""
      [ -n "$username" ] || { echo "已取消"; return 1; }
      menu_call modify_user "rotate-user" "$username"
      ;;
    5)
      read -r -p "请输入用户名：" username || username=""
      [ -n "$username" ] || { echo "已取消"; return 1; }
      read -r -p "请输入设备备注（留空清除）：" note || note=""
      menu_call modify_user "note" "$username" "$note"
      ;;
    *) echo "无效选择" ;;
  esac
}

menu_ipv6_submenu() {
  local sub addr
  menu_call ipv6_cmd show || true
  echo
  echo "── IPv6 / 双栈管理 ───────────────────────────────────────"
  echo "  1) 自动检测并开启双栈   2) 手动指定 IPv6"
  echo "  3) 关闭附加 IPv6        0) 返回上级"
  read -r -p "请选择 [0-3]: " sub || sub="0"
  case "$sub" in
    0|"") return 1 ;;
    1) menu_call ipv6_cmd auto ;;
    2)
      read -r -p "请输入公网 IPv6 地址：" addr || addr=""
      [ -n "$addr" ] || { echo "已取消"; return 1; }
      menu_call ipv6_cmd "$addr"
      ;;
    3) menu_call ipv6_cmd off ;;
    *) echo "无效选择" ;;
  esac
}

menu_port_hop_submenu() {
  local sub val
  menu_call port_cmd show || true
  menu_call hop_cmd show || true
  echo
  echo "── 端口与端口跳跃 ────────────────────────────────────────"
  echo "  1) 修改 HY2 UDP 端口    2) 修改 VLESS TCP 端口"
  echo "  3) 开启端口跳跃         4) 关闭端口跳跃"
  echo "  5) 端口跳跃自检         6) 修改跳跃范围"
  echo "  0) 返回上级"
  read -r -p "请选择 [0-6]: " sub || sub="0"
  case "$sub" in
    0|"") return 1 ;;
    1)
      read -r -p "新 HY2 UDP 端口（单口如 8443，或范围如 8443-9443）：" val || val=""
      [ -n "$val" ] || { echo "已取消"; return 1; }
      menu_call port_cmd hy2 "$val"
      ;;
    2)
      read -r -p "新 VLESS TCP 端口（如 2083）：" val || val=""
      [ -n "$val" ] || { echo "已取消"; return 1; }
      menu_call port_cmd vless "$val"
      ;;
    3) menu_call hop_cmd on ;;
    4) menu_call hop_cmd off ;;
    5) menu_call hop_cmd check ;;
    6)
      read -r -p "端口范围（如 ${HY2_PORT:-8443}-$((10#${HY2_PORT:-8443} + 1000))）：" val || val=""
      [ -n "$val" ] || { echo "已取消"; return 1; }
      menu_call hop_cmd range "$val"
      ;;
    *) echo "无效选择" ;;
  esac
}

menu_kernel_submenu() {
  local sub
  echo "── 更新内核 ──────────────────────────────────────────────"
  echo "  1) 更新 Hysteria2 内核    2) 更新 Xray-core 内核    0) 返回"
  read -r -p "请选择 [0-2]: " sub || sub="0"
  case "$sub" in
    0|"") return 1 ;;
    1) menu_call update_cmd ;;
    2) menu_call update_xray_cmd ;;
    *) echo "无效选择" ;;
  esac
}

menu_maint_submenu() {
  local sub
  echo "── 证书与修复 ────────────────────────────────────────────"
  echo "  1) 重新申请 HTTPS 证书    2) 修复配置 (repair)    0) 返回"
  read -r -p "请选择 [0-2]: " sub || sub="0"
  case "$sub" in
    0|"") return 1 ;;
    1) menu_call cert_cmd ;;
    2) menu_call repair_cmd ;;
    *) echo "无效选择" ;;
  esac
}

menu_backup_submenu() {
  local sub
  echo "── 备份与回滚 ────────────────────────────────────────────"
  echo "  1) 立即备份配置与用户    2) 回滚最近快照    0) 返回"
  read -r -p "请选择 [0-2]: " sub || sub="0"
  case "$sub" in
    0|"") return 1 ;;
    1) menu_call backup_cmd ;;
    2) menu_call rollback_cmd ;;
    *) echo "无效选择" ;;
  esac
}

menu_tools_submenu() {
  local sub
  echo "── 系统工具 ──────────────────────────────────────────────"
  echo "  1) 依赖自检与修复 (deps fix)    2) 同步面板数据 (sync)"
  echo "  3) 新机安装说明                 4) 完全卸载 HY2 AIO"
  echo "  0) 返回上级"
  read -r -p "请选择 [0-4]: " sub || sub="0"
  case "$sub" in
    0|"") return 1 ;;
    1) menu_call deps_cmd fix ;;
    2) menu_call sync_cmd ;;
    3) menu_install_help ;;
    4) menu_call uninstall_cmd ;;
    *) echo "无效选择" ;;
  esac
}

show_menu() {
  [ -t 1 ] && clear 2>/dev/null || true
  echo "=========================================================="
  echo " HY2 AIO v${AIO_VERSION:-?}  管理控制台"
  echo "=========================================================="
  show_menu_status
  print_update_hint
  echo "----------------------------------------------------------"
  echo " 常用操作"
  printf '  %-24s %s\n' "1) 服务状态与端口"     "2) 查看面板账号/密码"
  printf '  %-24s %s\n' "3) 查看订阅与直链"     "4) 用户管理（增删/禁用/改密）"
  printf '  %-24s %s\n' "5) 重启全部服务"       "6) 查看运行日志"
  echo
  echo " 网络与功能"
  printf '  %-24s %s\n' "7) IPv6 / 双栈管理"    "8) 端口与端口跳跃"
  printf '  %-24s %s\n' "9) 速率模式 (BBR/Brutal)" "10) 混淆开关 (obfs)"
  printf '  %-24s %s\n' "11) HY2 协议开关 (开/关)" ""
  echo
  echo " 升级与维护"
  printf '  %-24s %s\n' "12) 升级 HY2 AIO（推荐）" "13) 更新内核 (HY2 / Xray)"
  printf '  %-24s %s\n' "14) 证书重签 / 修复配置"  "15) 备份与回滚"
  printf '  %-24s %s\n' "16) 依赖 / 同步 / 卸载"   "0) 退出（回车刷新，q 退出）"
  echo "=========================================================="
}

menu_interactive() {
  local choice="" obfs_choice="" proto_choice="" skip_pause=0
  refresh_update_hint
  while true; do
    skip_pause=0
    show_menu
    if ! read -r -p "请选择 [0-16，回车刷新]: " choice; then
      exit 0
    fi
    case "$choice" in
      "")
        continue
        ;;
      0|q|Q|exit|99)
        exit 0
        ;;
      1) menu_call status_cmd ;;
      2|23) menu_call panel_cmd ;;
      3) menu_call show_cmd ;;
      4) menu_users_submenu || skip_pause=1 ;;
      5) menu_call restart_cmd ;;
      6) menu_call logs_cmd ;;
      7) menu_ipv6_submenu || skip_pause=1 ;;
      8) menu_port_hop_submenu || skip_pause=1 ;;
      9) menu_call mode_interactive ;;
      10)
        echo "0) 返回  1) 查看状态  2) 开启混淆  3) 关闭混淆"
        read -r -p "请选择 [0-3]: " obfs_choice || obfs_choice="0"
        case "$obfs_choice" in
          0|"") skip_pause=1 ;;
          1) menu_call obfs_cmd show ;;
          2) menu_call obfs_cmd on ;;
          3) menu_call obfs_cmd off ;;
          *) echo "无效选择" ;;
        esac
        ;;
      11)
        echo "0) 返回  1) 开启 HY2  2) 关闭 HY2"
        read -r -p "请选择 [0-2]: " proto_choice || proto_choice="0"
        case "$proto_choice" in
          0|"") skip_pause=1 ;;
          1) menu_call hy2_on_cmd ;;
          2) menu_call hy2_off_cmd ;;
          *) echo "无效选择" ;;
        esac
        ;;
      12) menu_upgrade ;;
      13) menu_kernel_submenu || skip_pause=1 ;;
      14) menu_maint_submenu || skip_pause=1 ;;
      15) menu_backup_submenu || skip_pause=1 ;;
      16) menu_tools_submenu || skip_pause=1 ;;
      24) menu_call update_xray_cmd ;;
      *)
        echo "无效选择：$choice"
        sleep 1
        continue
        ;;
    esac
    if [ "$skip_pause" -eq 0 ]; then
      echo
      read -r -p "按回车返回菜单..." _ || true
    fi
  done
}

# 统一命令路由：hy2.sh 与 bin/hy2.sh 共同委托此处，避免双入口漏分发。
dispatch_cli_command() {
  local command="${1:-menu}"
  case "$command" in
    menu)        menu_interactive ;;
    status)      status_cmd ;;
    show)        show_cmd ;;
    panel)       panel_cmd ;;
    sync)        sync_cmd ;;
    mode)        mode_cmd "$@" ;;
    backup)      backup_cmd ;;
    rollback)    rollback_cmd ;;
    logs)        logs_cmd "${2:-}" ;;
    restart)     restart_cmd ;;
    cert)        cert_cmd ;;
    users)       users_cmd ;;
    add-user)    modify_user "add-user" "${2:-}" ;;
    remove-user) modify_user "remove-user" "${2:-}" ;;
    rotate-user) modify_user "rotate-user" "${2:-}" ;;
    note)        modify_user "note" "${2:-}" "${3:-}" ;;
    disable)     modify_user "disable" "${2:-}" ;;
    enable)      modify_user "enable" "${2:-}" ;;
    on)          hy2_on_cmd ;;
    off)         hy2_off_cmd ;;
    update)      update_cmd "${2:-}" ;;
    update-xray) update_xray_cmd ;;
    uninstall)   uninstall_cmd ;;
    obfs)        obfs_cmd "${2:-show}" ;;
    hop)         hop_cmd "${2:-show}" "${3:-}" ;;
    port)        port_cmd "${2:-show}" "${3:-}" ;;
    ipv6)        ipv6_cmd "${2:-show}" ;;
    deps)        deps_cmd "${2:-check}" ;;
    help|-h|--help|-help) usage ;;
    *)           usage; exit 1 ;;
  esac
}
