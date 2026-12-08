#!/usr/bin/env bash
# HY2 AIO - 一键部署 Hysteria 2 + 多用户订阅 + 轻量面板
# 用法：sudo bash hy2.sh install
#       sudo hy2

set -Eeuo pipefail
umask 077

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# Pin remote installs to a release tag by default (override with HY2_REPO_REF=main for tip).
DEFAULT_REPO_SLUG="serendip215-cell/hy2-allin-one"
REPO_SLUG="${HY2_REPO:-$DEFAULT_REPO_SLUG}"
REPO_REF="${HY2_REPO_REF:-main}"

apply_repo_url() {
  if [ -n "${HY2_REPO_URL:-}" ]; then
    REPO_URL="${HY2_REPO_URL%/}"
  else
    REPO_URL="https://raw.githubusercontent.com/${REPO_SLUG}/${REPO_REF}"
  fi
}

log_repo_source() {
  local label="${1:-来源}"
  _bootstrap_log "${label}：${REPO_SLUG} @ ${REPO_TRACK:-$REPO_REF}"
  _bootstrap_log "模块地址：${REPO_URL}"
}

normalize_aio_version() {
  local v="${1:-}"
  v="${v#"${v%%[![:space:]]*}"}"
  v="${v%"${v##*[![:space:]]}"}"
  [ -n "$v" ] || { printf '%s' "未知"; return 0; }
  case "$v" in
    v*) printf '%s' "$v" ;;
    [0-9]*) printf 'v%s' "$v" ;;
    *) printf '%s' "$v" ;;
  esac
}

read_installed_aio_version() {
  local env_file="${1:-${HY2_ENV_FILE:-/etc/hy2-aio/config.env}}" value=""
  if [ -f "$env_file" ]; then
    value="$(awk -F= '/^AIO_VERSION=/{gsub(/\r/,""); print $2; exit}' "$env_file" || true)"
  fi
  normalize_aio_version "$value"
}

upgrade_already_current() {
  local from to saved_commit from_base
  from="$(read_installed_aio_version "${1:-}")"
  to="$(normalize_aio_version "${2:-}")"
  from_base="$from"
  if [[ "$from_base" =~ ^(v?[0-9]+\.[0-9]+\.[0-9]+) ]]; then
    from_base="${BASH_REMATCH[1]}"
  fi
  case "$to" in
    v[0-9]*|[0-9]*)
      [ "$from" != "未知" ] && [ -n "$to" ] && [ "$from_base" = "$to" ] || return 1
      ;;
    *)
      # 分支轨道（如 main）版本号不变，只认提交。
      [ -n "$to" ] && [ "$to" != "未知" ] || return 1
      ;;
  esac
  # 版本相同仍要比远程提交：正式版 tag 可能原地移动。
  saved_commit="$(read_env_value HY2_REPO_SHA "${1:-}")"
  is_commit_sha "${HY2_FETCH_COMMIT:-}" || return 1
  is_commit_sha "$saved_commit" || return 1
  [ "$saved_commit" = "$HY2_FETCH_COMMIT" ]
}

log_upgrade_plan() {
  local from to env_file="${1:-/etc/hy2-aio/config.env}"
  [ "${HY2_UPGRADE_BANNER:-0}" = "1" ] && return 0
  from="$(read_installed_aio_version "$env_file")"
  to="$(normalize_aio_version "${REPO_TRACK:-$REPO_REF}")"
  _bootstrap_log "升级 ${from} → ${to}"
  HY2_UPGRADE_BANNER=1
  export HY2_UPGRADE_BANNER
}

apply_repo_url

# 临时函数（模块加载前使用）
_bootstrap_log() { printf '\033[1;36m[%s]\033[0m %s\n' "$(date '+%H:%M:%S')" "$*"; }
_bootstrap_die() { printf '\033[1;31m[ERROR]\033[0m %s\n' "$*" >&2; exit 1; }
# GitHub raw CDN can keep serving the previous main tree for a few minutes after push.
# --retry 只对瞬时错误（超时/429/5xx）生效，404 等仍立即失败。
_bootstrap_curl() {
  curl -fsSL --connect-timeout 10 --max-time 60 --retry 3 --retry-delay 2 \
    -H 'Cache-Control: no-cache' -H 'Pragma: no-cache' "$@"
}

is_commit_sha() {
  printf '%s' "${1:-}" | grep -qiE '^[0-9a-f]{40}$'
}

read_env_value() {
  local key="$1" env_file="${2:-${HY2_ENV_FILE:-/etc/hy2-aio/config.env}}"
  [ -f "$env_file" ] || return 0
  awk -F= -v key="$key" '$1==key {gsub(/\r/,""); print substr($0, index($0,"=")+1); exit}' "$env_file"
}

file_sha256() {
  python3 - "$1" <<'PY'
import hashlib, pathlib, sys
data = pathlib.Path(sys.argv[1]).read_bytes().replace(b"\r\n", b"\n").replace(b"\r", b"\n")
print(hashlib.sha256(data).hexdigest())
PY
}

hash_label() {
  local digest="${1:-}" commit="${2:-}" out
  [ -n "$digest" ] || { printf '%s' "无"; return 0; }
  out="${digest:0:12}"
  if is_commit_sha "$commit"; then
    out="${out}（提交 ${commit:0:12}）"
  fi
  printf '%s' "$out"
}

remember_fetch_commit() {
  local sha="${1:-}" url="${HY2_REPO_URL:-${REPO_URL:-}}"
  if ! is_commit_sha "$sha"; then
    sha="$(printf '%s' "$url" | python3 -c 'import re,sys; m=re.search(r"/([0-9a-fA-F]{40})(?:/|$)", sys.stdin.read()); print((m.group(1) if m else "").lower())')"
  fi
  if is_commit_sha "$sha"; then
    HY2_FETCH_COMMIT="$sha"
    export HY2_FETCH_COMMIT
  fi
}

log_fetched_modules_hash() {
  local new="${1:-}" old old_commit new_commit
  old="$(read_env_value HY2_MODULES_SHA)"
  old_commit="$(read_env_value HY2_REPO_SHA)"
  new_commit="${HY2_FETCH_COMMIT:-}"
  _bootstrap_log "上次哈希：$(hash_label "$old" "$old_commit")"
  _bootstrap_log "本次哈希：$(hash_label "$new" "$new_commit")"
  if [ -z "$old" ]; then
    _bootstrap_log "首次记录哈希"
  elif [ "$old" = "$new" ]; then
    _bootstrap_log "哈希未变化（模块文件与上次相同）"
  else
    _bootstrap_log "哈希已变化"
  fi
  HY2_FETCH_MODULES_SHA="$new"
  export HY2_FETCH_MODULES_SHA
}

# Branch names like main are mutable; raw.githubusercontent.com caches them.
# Pin downloads to the current commit so SHA256SUMS and modules refresh together.
# Tags can move (same version, new files); resolve them like branches.
pin_github_raw_to_commit() {
  local requested="${REPO_REF:-}" payload sha
  if [ -n "${HY2_REPO_URL:-}" ]; then
    apply_repo_url
    remember_fetch_commit "$REPO_REF"
    return 0
  fi
  [ -n "$requested" ] || return 0
  if is_commit_sha "$requested"; then
    apply_repo_url
    remember_fetch_commit "$requested"
    return 0
  fi
  REPO_TRACK="${REPO_TRACK:-$requested}"
  if ! payload="$(_bootstrap_curl "https://api.github.com/repos/${REPO_SLUG}/commits/${requested}")"; then
    _bootstrap_log "提示：GitHub API 暂不可用或被限流，直接拉取 ${REPO_SLUG}@${requested}"
    REPO_REF="$requested"
    apply_repo_url
    return 0
  fi
  sha="$(printf '%s' "$payload" | python3 -c 'import sys, json; print(json.load(sys.stdin).get("sha") or "")' 2>/dev/null || true)"
  if ! is_commit_sha "$sha"; then
    _bootstrap_log "提示：未拿到提交哈希，直接拉取 ${REPO_SLUG}@${requested}"
    REPO_REF="$requested"
    apply_repo_url
    return 0
  fi
  _bootstrap_log "钉住提交：${REPO_TRACK} → ${sha:0:12}"
  REPO_REF="$sha"
  apply_repo_url
  remember_fetch_commit "$sha"
}

# 下载远程模块（先拉 SHA256SUMS，再逐文件校验）
fetch_modules() {
  local target_dir="$1"
  mkdir -p "$target_dir/lib" "$target_dir/bin" "$target_dir/web" "$target_dir/app" "$target_dir/assets/relay"
  local files=(
    "lib/core.sh"
    "lib/install.sh"
    "lib/config.sh"
    "lib/network.sh"
    "lib/panel.sh"
    "lib/user.sh"
    "lib/cert.sh"
    "lib/access.sh"
    "lib/backup.sh"
    "lib/mode.sh"
    "lib/backend.sh"
    "lib/cli.sh"
    "lib/deps.sh"
    "bin/hy2.sh"
    "web/index.html"
    "app/activity.py"
    "app/backup_ops.py"
    "app/common.py"
    "app/subscription.py"
    "app/server.py"
    "app/rebuild_config.py"
    "app/rebuild_xray.py"
    "assets/relay/home-relay-linux-amd64"
    "assets/relay/home-relay-linux-arm64"
    "assets/relay/home-relay-windows-amd64.exe"
  )
  # 面板字体与客户端图标（二进制，不进 SHA256SUMS——那份清单只登记 shell 模块）。
  # 单独下载，逐个校验后落到模块目录的 assets/，由 panel.sh 复制到 WEB_DIR。
  local assets=(
    "assets/fonts/inter-400.woff2"
    "assets/fonts/inter-600.woff2"
    "assets/fonts/jetbrains-mono-400.woff2"
    "assets/fonts/jetbrains-mono-700.woff2"
    "assets/icons/clash-32.webp"
    "assets/icons/clash-64.webp"
    "assets/icons/v2ray-32.webp"
    "assets/icons/v2ray-64.webp"
    "assets/icons/singbox-32.webp"
    "assets/icons/singbox-64.webp"
    # 面板二维码库。必须在下载清单里 —— 漏了它，install_panel_vendor
    # 先查本地这个路径就查不到,只能去拉 GitHub raw(国内必超时),
    # 二维码静默缺失、面板扫码一直转圈(2026-11-24 真机踩到)。
    "assets/vendor/qrcode.min.js"
  )
  local sums tmp f expected
  sums="$(mktemp)"
  _bootstrap_log "下载：SHA256SUMS"
  _bootstrap_curl "${REPO_URL}/SHA256SUMS?nocache=$(date +%s)" -o "$sums" || { rm -f "$sums"; _bootstrap_die "下载 SHA256SUMS 失败（请确认已发布 ${REPO_REF}）"; }
  log_fetched_modules_hash "$(file_sha256 "$sums")"

  for f in "${files[@]}"; do
    _bootstrap_log "下载：$f"
    tmp="$(mktemp)"
    _bootstrap_curl "${REPO_URL}/${f}?nocache=$(date +%s)" -o "$tmp" || { rm -f "$tmp" "$sums"; _bootstrap_die "下载失败：$f"; }
    case "$f" in
      *.html) head -1 "$tmp" | grep -qiE '^<!doctype html|^<html' || { rm -f "$tmp" "$sums"; _bootstrap_die "模块内容校验失败：$f"; } ;;
      *.exe)  head -c2 "$tmp" | grep -q '^MZ' || { rm -f "$tmp" "$sums"; _bootstrap_die "模块内容校验失败：$f"; } ;;
      *home-relay-linux-amd64|*home-relay-linux-arm64) head -c4 "$tmp" | grep -q 'ELF' || { rm -f "$tmp" "$sums"; _bootstrap_die "模块内容校验失败：$f"; } ;;
      *)      head -1 "$tmp" | grep -qE '^#!|^#' || { rm -f "$tmp" "$sums"; _bootstrap_die "模块内容校验失败：$f"; } ;;
    esac
    [ -s "$tmp" ] || { rm -f "$tmp" "$sums"; _bootstrap_die "模块为空：$f"; }
    expected="$(awk -v name="$f" '{ gsub(/\r/, ""); if ($2 == name) { print $1; exit } }' "$sums")"
    [ -n "$expected" ] || { rm -f "$tmp" "$sums"; _bootstrap_die "SHA256SUMS 中缺少：$f"; }
    python3 - "$tmp" "$expected" <<'PY' || { rm -f "$tmp" "$sums"; _bootstrap_die "SHA256 校验失败：$f"; }
import hashlib, pathlib, sys
path = pathlib.Path(sys.argv[1])
expected = sys.argv[2].lower()
digest = hashlib.sha256(path.read_bytes()).hexdigest()
if digest != expected:
    raise SystemExit(f"got {digest}, want {expected}")
PY
    mv "$tmp" "${target_dir}/${f}"
  done

  # 字体与图标：失败只警告不中断——面板会退到系统字体/内置 SVG，功能不受影响
  mkdir -p "${target_dir}/assets/fonts" "${target_dir}/assets/icons" "${target_dir}/assets/vendor"
  for f in "${assets[@]}"; do
    tmp="$(mktemp)"
    # 按扩展名选魔数：woff2 是 wOF2，webp 是 RIFF
    case "$f" in
      *.woff2) magic='wOF2' ;;
      *.webp)  magic='RIFF' ;;
      *)       magic='' ;;
    esac
    # js(二维码库)没有魔数,额外要求正文含 qrcode 字样 —— 否则 CDN 返回的
    # 404/错误页会被当成正常文件落盘,到自检阶段才发现校验不符(多绕一圈)
    local body_ok=1
    case "$f" in
      *.js) body_ok=0 ;;
    esac
    if _bootstrap_curl "${REPO_URL}/${f}?nocache=$(date +%s)" -o "$tmp" 2>/dev/null \
      && [ -s "$tmp" ] && { [ -z "$magic" ] || head -c4 "$tmp" | grep -q "$magic"; } \
      && { [ "$body_ok" = "1" ] || head -c 200 "$tmp" | grep -q qrcode; }; then
      mv "$tmp" "${target_dir}/${f}"
      _bootstrap_log "下载：${f}"
    else
      rm -f "$tmp"
      _bootstrap_log "跳过：${f}（面板将回退内置样式）"
    fi
  done

  rm -f "$sums"
}

# 加载本地模块（开发模式）
load_local_modules() {
  source "${SCRIPT_DIR}/lib/core.sh"
  source "${SCRIPT_DIR}/lib/install.sh"
  source "${SCRIPT_DIR}/lib/config.sh"
  source "${SCRIPT_DIR}/lib/network.sh"
  source "${SCRIPT_DIR}/lib/panel.sh"
  source "${SCRIPT_DIR}/lib/user.sh"
  source "${SCRIPT_DIR}/lib/cert.sh"
  source "${SCRIPT_DIR}/lib/access.sh"
  source "${SCRIPT_DIR}/lib/backup.sh"
  source "${SCRIPT_DIR}/lib/mode.sh"
  source "${SCRIPT_DIR}/lib/backend.sh"
  source "${SCRIPT_DIR}/lib/cli.sh"
  source "${SCRIPT_DIR}/lib/deps.sh"
}

# 加载已安装的模块
load_installed_modules() {
  local modules_dir="/usr/local/lib/hy2-aio/modules"
  if [ -d "$modules_dir/lib" ]; then
    SCRIPT_DIR="$modules_dir"
    source "${modules_dir}/lib/core.sh"
    source "${modules_dir}/lib/install.sh"
    source "${modules_dir}/lib/config.sh"
    source "${modules_dir}/lib/network.sh"
    source "${modules_dir}/lib/panel.sh"
    source "${modules_dir}/lib/user.sh"
    source "${modules_dir}/lib/cert.sh"
    source "${modules_dir}/lib/access.sh"
    source "${modules_dir}/lib/backup.sh"
    source "${modules_dir}/lib/mode.sh"
    source "${modules_dir}/lib/backend.sh"
    source "${modules_dir}/lib/cli.sh"
    source "${modules_dir}/lib/deps.sh"
  else
    die "模块未安装，请运行：sudo bash hy2.sh install"
  fi
}

resolve_latest_repo_ref() {
  local tag payload
  REPO_SLUG="${HY2_REPO:-${REPO_SLUG:-$DEFAULT_REPO_SLUG}}"
  if ! payload="$(_bootstrap_curl "https://api.github.com/repos/${REPO_SLUG}/releases/latest")"; then
    if [ "$REPO_SLUG" = "$DEFAULT_REPO_SLUG" ]; then
      _bootstrap_log "提示：未获取到 Release，回退跟踪 ${REPO_SLUG}@main"
      REPO_REF="main"
      apply_repo_url
      return 0
    fi
    _bootstrap_die "无法获取 GitHub latest release（${REPO_SLUG}）"
  fi
  tag="$(printf '%s' "$payload" | python3 -c 'import sys, json; print(json.load(sys.stdin)["tag_name"])')" \
    || _bootstrap_die "无法解析 latest release"
  [ -n "$tag" ] || _bootstrap_die "latest release 为空"
  REPO_REF="$tag"
  apply_repo_url
}

read_saved_track_ref() {
  local env_file="${HY2_ENV_FILE:-/etc/hy2-aio/config.env}" value=""
  if [ -f "$env_file" ]; then
    value="$(awk -F= '/^HY2_TRACK_REF=/{gsub(/\r/,""); print $2; exit}' "$env_file" || true)"
  fi
  printf '%s' "$value"
}

read_saved_repo_slug() {
  local env_file="${HY2_ENV_FILE:-/etc/hy2-aio/config.env}" value=""
  if [ -f "$env_file" ]; then
    value="$(awk -F= '/^HY2_REPO=/{gsub(/\r/,""); print $2; exit}' "$env_file" || true)"
  fi
  printf '%s' "$value"
}

resolve_upgrade_source() {
  local requested="${HY2_REPO_REF:-}" saved_repo=""
  if [ -z "${HY2_REPO:-}" ]; then
    saved_repo="$(read_saved_repo_slug)"
  fi
  REPO_SLUG="${HY2_REPO:-${saved_repo:-$DEFAULT_REPO_SLUG}}"
  if [ -n "${HY2_REPO:-}" ] || [ -n "$saved_repo" ] || [ "$REPO_SLUG" != "$DEFAULT_REPO_SLUG" ]; then
    HY2_PERSIST_REPO="$REPO_SLUG"
    export HY2_PERSIST_REPO
  fi
  if [ -z "$requested" ]; then
    requested="$(read_saved_track_ref)"
  fi
  if [ -z "$requested" ] || [ "$requested" = "latest" ]; then
    resolve_latest_repo_ref
    REPO_TRACK="$REPO_REF"
    HY2_PERSIST_TRACK=latest
  else
    REPO_TRACK="$requested"
    REPO_REF="$requested"
    HY2_PERSIST_TRACK="$requested"
  fi
  pin_github_raw_to_commit
  export REPO_TRACK
  export HY2_PERSIST_TRACK
  export REPO_REF
  export REPO_URL
  log_upgrade_plan
  log_repo_source "模块来源"
}

# upgrade always fetches remote modules. Other commands use a checkout's lib/ when present.
choose_module_source() {
  local command="${1:-menu}"
  if [ "$command" = "upgrade" ]; then
    printf '%s\n' remote
    return
  fi
  if [ -f "${SCRIPT_DIR}/lib/core.sh" ]; then
    printf '%s\n' local
    return
  fi
  case "$command" in
    install|repair|help|-h|--help)
      printf '%s\n' remote
      ;;
    *)
      printf '%s\n' installed
      ;;
  esac
}

_try_parse_traffic_shorthand() {
  local raw="${1:-}" parsed unit value
  parsed="$(python3 - "$raw" <<'PYT' 2>/dev/null
import re, sys
raw = sys.argv[1].strip().lower()
if raw in ("0", "unlimited", "inf", "none", "无限"):
    print("unlimited\t0")
    raise SystemExit(0)
m = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)\s*(mb|gb|tb|m|g|t)?", raw)
if not m or float(m.group(1)) <= 0:
    raise SystemExit(1)
val, unit = m.group(1), (m.group(2) or "gb")
unit = {"m": "mb", "g": "gb", "t": "tb"}.get(unit, unit)
print(f"{unit}\t{val}")
PYT
)" || return 1
  unit="${parsed%%$'\t'*}"
  value="${parsed#*$'\t'}"
  if [ "$unit" = "unlimited" ]; then
    HY2_TOTAL_UNIT="unlimited"
    HY2_TOTAL_BYTES="0"
    unset HY2_TOTAL_VALUE HY2_TOTAL_TB 2>/dev/null || true
  else
    HY2_TOTAL_UNIT="$unit"
    HY2_TOTAL_VALUE="$value"
    unset HY2_TOTAL_BYTES HY2_TOTAL_TB 2>/dev/null || true
  fi
}

parse_traffic_shorthand() {
  local raw="${1:-}"
  _try_parse_traffic_shorthand "$raw" \
    || die "无效的套餐流量：${raw}（示例：500mb、100gb、1.5tb、unlimited）"
}

parse_install_args() {
  local arg val
  while [ "$#" -gt 0 ]; do
    arg="$1"
    case "$arg" in
      -y|--yes|--quick)
        HY2_NONINTERACTIVE=1
        ;;
      --ip=*)
        HY2_PUBLIC_IP="${arg#--ip=}"
        ;;
      --ip)
        shift
        [ "$#" -gt 0 ] || die "--ip 需要提供地址"
        HY2_PUBLIC_IP="$1"
        ;;
      --ipv6=*)
        HY2_PUBLIC_IPV6="${arg#--ipv6=}"
        ;;
      --ipv6)
        shift
        [ "$#" -gt 0 ] || die "--ipv6 需要提供地址"
        HY2_PUBLIC_IPV6="$1"
        ;;
      --domain=*)
        HY2_DOMAIN="${arg#--domain=}"
        ;;
      --domain)
        shift
        [ "$#" -gt 0 ] || die "--domain 需要提供域名"
        HY2_DOMAIN="$1"
        ;;
      --port=*)
        HY2_PORT="${arg#--port=}"
        ;;
      --port)
        shift
        [ "$#" -gt 0 ] || die "--port 需要提供端口号"
        HY2_PORT="$1"
        ;;
      --panel-port=*)
        HY2_PANEL_PORT="${arg#--panel-port=}"
        ;;
      --panel-port)
        shift
        [ "$#" -gt 0 ] || die "--panel-port 需要提供端口号"
        HY2_PANEL_PORT="$1"
        ;;
      --users=*)
        HY2_USERS="${arg#--users=}"
        ;;
      --users)
        shift
        [ "$#" -gt 0 ] || die "--users 需要提供账号数量"
        HY2_USERS="$1"
        ;;
      --traffic=*)
        parse_traffic_shorthand "${arg#--traffic=}"
        ;;
      --traffic)
        shift
        [ "$#" -gt 0 ] || die "--traffic 需要提供流量额度（如 1tb、500gb、unlimited）"
        parse_traffic_shorthand "$1"
        ;;
      --no-obfs)
        HY2_OBFS=0
        ;;
      --obfs)
        HY2_OBFS=1
        ;;
      --hop)
        HY2_PORT_HOP=1
        ;;
      --repo=*)
        HY2_REPO="${arg#--repo=}"
        REPO_SLUG="$HY2_REPO"
        ;;
      --repo)
        shift
        [ "$#" -gt 0 ] || die "--repo 需要提供 owner/repo"
        HY2_REPO="$1"
        REPO_SLUG="$1"
        ;;
      --ref=*)
        HY2_REPO_REF="${arg#--ref=}"
        REPO_REF="$HY2_REPO_REF"
        ;;
      --ref)
        shift
        [ "$#" -gt 0 ] || die "--ref 需要提供分支/标签/提交"
        HY2_REPO_REF="$1"
        REPO_REF="$1"
        ;;
      -h|--help)
        usage
        exit 0
        ;;
      *)
        die "未知安装参数：${arg}（查看用法：bash hy2.sh install --help）"
        ;;
    esac
    shift
  done
}

_normalize_public_ip() {
  python3 - "${1:-}" <<'PYV'
import ipaddress, sys
raw = sys.argv[1].strip()
if raw.startswith("[") and raw.endswith("]"):
    raw = raw[1:-1].strip()
value = ipaddress.ip_address(raw)
if value.is_loopback or value.is_unspecified or value.is_link_local or value.is_multicast:
    raise SystemExit(1)
print(value)
PYV
}

_normalize_public_ipv6() {
  python3 - "${1:-}" <<'PYV6'
import ipaddress, sys
raw = sys.argv[1].strip()
if raw.startswith("[") and raw.endswith("]"):
    raw = raw[1:-1].strip()
value = ipaddress.ip_address(raw)
if value.version != 6 or value.is_loopback or value.is_unspecified or value.is_link_local or value.is_multicast:
    raise SystemExit(1)
print(value)
PYV6
}

_default_sslip_for_ip() {
  python3 - "${1:-}" <<'PYD'
import ipaddress, sys
addr = ipaddress.ip_address(sys.argv[1])
if addr.version == 6:
    canon = str(addr)
    if canon.startswith(":"):
        canon = "0" + canon
    if canon.endswith(":"):
        canon = canon + "0"
    print(f"{canon.replace(':', '-')}.sslip.io")
else:
    print(f"{str(addr).replace('.', '-')}.sslip.io")
PYD
}

_normalize_domain_input() {
  local raw="${1:-}" unbracketed
  case "$raw" in
    \[*\])
      unbracketed="${raw#\[}"
      unbracketed="${unbracketed%\]}"
      case "$unbracketed" in
        *:*) raw="$unbracketed" ;;
      esac
      ;;
  esac
  if [[ "$raw" =~ ^[A-Za-z0-9.-]+$ ]]; then
    printf '%s' "$raw"
    return 0
  fi
  python3 - "$raw" <<'PYD' 2>/dev/null
import ipaddress, sys
print(ipaddress.ip_address(sys.argv[1]))
PYD
}

# 安装主流程
install_stack() {
  need_root install
  parse_install_args "$@"
  have_systemd || die "此脚本需要 systemd"
  [ -f /etc/os-release ] || die "无法识别系统"
  # shellcheck disable=SC1091
  source /etc/os-release
  detect_platform

  if [ -f "$ENV_FILE" ] && [ "${HY2_FORCE:-0}" != "1" ]; then
    # config.env 先落盘是故意的：安装半途而废时可续装。缺 hy2 命令 = 上次没装完
    if [ ! -x "$SELF_INSTALL" ]; then
      warn "检测到未完成的安装（缺少 hy2 命令），改为自动续装；如需全新安装请先：bash hy2.sh uninstall"
      repair_cmd
      restart_cmd
      log "续装完成：hy2 panel 查看面板账号，hy2 show 查看订阅"
      return
    fi
    die "HY2 AIO 已安装。查看状态：hy2 status；修复：hy2 repair；全新重装：hy2 uninstall 后再 bash hy2.sh install"
  fi

  echo
  log "[1/5] 安装基础依赖并检查运行环境…"
  install_packages_v12
  # 装完基础包就地核一遍「服务能不能跑」。deps_cmd fix 只会补当前功能真
  # 需要的缺件（端口跳跃未启用就不会去装 iptables/nft），小盘机上 large 档
  # 还会自动跳过。失败不中断安装：缺的通常是可选工具，服务本身能起。
  deps_cmd fix || warn "有依赖没补齐，见上方列表；修好后重跑 sudo hy2 deps fix"

  local detected_ip="" raw_input="" old_default_domain=""
  if [ -n "${HY2_PUBLIC_IP:-}" ]; then
    PUBLIC_IP="$HY2_PUBLIC_IP"
  else
    detected_ip="$(detect_public_ip || true)"
    PUBLIC_IP="$detected_ip"
  fi
  if [ -z "$PUBLIC_IP" ] && [ -t 0 ] && [ "${HY2_NONINTERACTIVE:-0}" != "1" ]; then
    while true; do
      read -r -p "未能自动检测公网 IP，请输入（IPv4 或 IPv6）: " raw_input || true
      if [ -n "$raw_input" ] && PUBLIC_IP="$(_normalize_public_ip "$raw_input" 2>/dev/null)"; then
        break
      fi
      warn "IP 格式无效，请重新输入（例：203.0.113.10 或 2001:db8::1）"
    done
  fi
  [ -n "$PUBLIC_IP" ] || die "必须提供公网 IP（IPv4 或 IPv6，可设 HY2_PUBLIC_IP 或 --ip）"
  PUBLIC_IP="$(_normalize_public_ip "$PUBLIC_IP" 2>/dev/null)" \
    || die "公网 IP 格式错误：$PUBLIC_IP"

  PUBLIC_IPV6=""
  if [[ "$PUBLIC_IP" != *:* ]]; then
    if [ -n "${HY2_PUBLIC_IPV6:-}" ]; then
      PUBLIC_IPV6="$(_normalize_public_ipv6 "$HY2_PUBLIC_IPV6" 2>/dev/null)" \
        || die "公网 IPv6 格式错误：$HY2_PUBLIC_IPV6"
    else
      PUBLIC_IPV6="$(detect_public_ipv6 2>/dev/null || true)"
      if [ -n "$PUBLIC_IPV6" ]; then
        PUBLIC_IPV6="$(_normalize_public_ipv6 "$PUBLIC_IPV6" 2>/dev/null || true)"
      fi
    fi
  fi

  HY2_PORT="${HY2_PORT:-8443}"
  [[ "$HY2_PORT" =~ ^[0-9]+$ ]] && [ "$HY2_PORT" -ge 1 ] && [ "$HY2_PORT" -le 65535 ] \
    || die "代理端口无效：${HY2_PORT}"
  PANEL_PORT="${HY2_PANEL_PORT:-443}"
  panel_port_is_valid "$PANEL_PORT" \
    || die "面板端口 ${PANEL_PORT} 无效或不安全；管理面板仅支持 HTTPS，禁止使用 80"
  STATS_PORT="${HY2_STATS_PORT:-9999}"
  XRAY_PORT="${XRAY_PORT:-$(resolve_xray_port "$HY2_PORT" "$PANEL_PORT")}"
  NETWORK_INTERFACE="${HY2_INTERFACE:-$(detect_iface)}"
  [ -n "$NETWORK_INTERFACE" ] || die "无法检测默认网卡"

  local default_domain
  default_domain="$(_default_sslip_for_ip "$PUBLIC_IP")"
  DOMAIN="${HY2_DOMAIN:-$default_domain}"
  DOMAIN="$(_normalize_domain_input "$DOMAIN")" || die "域名格式错误：$DOMAIN"

  local users_count="${HY2_USERS:-5}"
  [[ "$users_count" =~ ^[1-9][0-9]?$ ]] || die "用户数量必须是 1-99"

  HY2_NONINTERACTIVE=1 prompt_traffic_plan
  OBFS_ENABLED="$(HY2_NONINTERACTIVE=1 prompt_obfs_enabled)"

  # 端口跳跃默认关闭，老机器升级不受影响；需要时安装完执行 hy2 hop on。
  PORT_HOP_ENABLED=false
  PORT_HOP_RANGE=""
  PORT_HOP_INTERVAL=30
  case "$(printf '%s' "${HY2_PORT_HOP:-}" | tr '[:upper:]' '[:lower:]')" in
    1|true|yes|on)
      PORT_HOP_ENABLED=true
      PORT_HOP_RANGE="${HY2_PORT_HOP_RANGE:-$(default_hop_range)}"
      PORT_HOP_INTERVAL="${HY2_PORT_HOP_INTERVAL:-30}"
      validate_hop_range "$PORT_HOP_RANGE"
      validate_hop_interval "$PORT_HOP_INTERVAL"
      ;;
    ""|0|false|no|off) ;;
    *) die "HY2_PORT_HOP 须为 0/1 或 true/false" ;;
  esac

  if [ -t 0 ] && [ "${HY2_NONINTERACTIVE:-0}" != "1" ]; then
    local tweak="" new_val="" new_norm=""
    while true; do
      echo
      echo "============================================================"
      echo " HY2 AIO 快速安装确认（直接回车 = 按推荐默认一键安装）"
      echo "============================================================"
      if [ -n "${PUBLIC_IPV6:-}" ]; then
        echo "  1) 公网 IP     : ${PUBLIC_IP}  +  ${PUBLIC_IPV6}（双栈）"
      elif [[ "$PUBLIC_IP" == *:* ]]; then
        echo "  1) 公网 IP     : ${PUBLIC_IP}（纯 IPv6）"
      else
        echo "  1) 公网 IP     : ${PUBLIC_IP}（纯 IPv4）"
      fi
      echo "  2) 面板域名    : ${DOMAIN}"
      echo "  3) 代理端口    : HY2 ${HY2_PORT}/UDP · VLESS ${XRAY_PORT}/TCP"
      echo "  4) 面板端口    : ${PANEL_PORT}/HTTPS（网卡 ${NETWORK_INTERFACE}）"
      echo "  5) 初始账号    : ${users_count} 个"
      echo "  6) 套餐流量    : ${TRAFFIC_PLAN_LABEL}"
      if [ "$OBFS_ENABLED" = "true" ]; then
        echo "  7) 流量伪装    : 开启 (Salamander)"
      else
        echo "  7) 流量伪装    : 关闭"
      fi
      if [ "$PORT_HOP_ENABLED" = "true" ]; then
        echo "  8) 端口跳跃    : 开启 (${PORT_HOP_RANGE}/UDP)"
      else
        echo "  8) 端口跳跃    : 关闭（装后可 hy2 hop on）"
      fi
      echo "============================================================"
      read -r -p "按回车开始安装（输入 1-8 修改对应项，输入 q 取消）: " tweak || tweak=""
      tweak="$(printf '%s' "$tweak" | tr '[:upper:]' '[:lower:]')"
      case "$tweak" in
        ""|y|yes)
          break
          ;;
        q|n|no)
          die "已取消安装"
          ;;
        1)
          old_default_domain="$default_domain"
          read -r -p "公网 IP（IPv4 或 IPv6）[回车保持 ${PUBLIC_IP}]: " raw_input || raw_input=""
          if [ -n "$raw_input" ]; then
            if new_norm="$(_normalize_public_ip "$raw_input" 2>/dev/null)"; then
              PUBLIC_IP="$new_norm"
              default_domain="$(_default_sslip_for_ip "$PUBLIC_IP")"
              if [ "$DOMAIN" = "$old_default_domain" ]; then
                DOMAIN="$default_domain"
              fi
            else
              warn "IP 格式无效，保留 ${PUBLIC_IP}"
              continue
            fi
          fi
          if [[ "$PUBLIC_IP" == *:* ]]; then
            PUBLIC_IPV6=""
          else
            read -r -p "附加公网 IPv6（输入 off 清除，回车保持 [${PUBLIC_IPV6:-无}]）: " raw_input || raw_input=""
            case "$(printf '%s' "$raw_input" | tr '[:upper:]' '[:lower:]')" in
              "") ;;
              off|none|clear) PUBLIC_IPV6="" ;;
              *)
                if new_norm="$(_normalize_public_ipv6 "$raw_input" 2>/dev/null)"; then
                  PUBLIC_IPV6="$new_norm"
                else
                  warn "IPv6 格式无效，保留 [${PUBLIC_IPV6:-无}]"
                fi
                ;;
            esac
          fi
          ;;
        2)
          read -r -p "面板/订阅域名（留空恢复 ${default_domain}）: " raw_input || raw_input=""
          new_val="${raw_input:-$default_domain}"
          if new_norm="$(_normalize_domain_input "$new_val")"; then
            DOMAIN="$new_norm"
          else
            warn "域名格式错误，保留 ${DOMAIN}"
          fi
          ;;
        3)
          read -r -p "HY2 代理 UDP 端口 [${HY2_PORT}]: " raw_input || raw_input=""
          if [ -n "$raw_input" ]; then
            if [[ "$raw_input" =~ ^[0-9]+$ ]] && [ "$raw_input" -ge 1 ] && [ "$raw_input" -le 65535 ]; then
              HY2_PORT="$raw_input"
              XRAY_PORT="$(resolve_xray_port "$HY2_PORT" "$PANEL_PORT")"
              if [ "$PORT_HOP_ENABLED" = "true" ]; then
                PORT_HOP_RANGE="$(default_hop_range)"
              fi
            else
              warn "端口必须是 1-65535 的整数"
            fi
          fi
          ;;
        4)
          read -r -p "面板 HTTPS 端口 [${PANEL_PORT}]: " raw_input || raw_input=""
          if [ -n "$raw_input" ]; then
            if panel_port_is_valid "$raw_input" 2>/dev/null; then
              PANEL_PORT="$raw_input"
              XRAY_PORT="$(resolve_xray_port "$HY2_PORT" "$PANEL_PORT")"
            else
              warn "面板端口无效（仅支持 1-65535 且禁止 80）"
            fi
          fi
          ;;
        5)
          read -r -p "要创建几个用户 [${users_count}]: " raw_input || raw_input=""
          if [ -n "$raw_input" ]; then
            if [[ "$raw_input" =~ ^[1-9][0-9]?$ ]]; then
              users_count="$raw_input"
            else
              warn "用户数量必须是 1-99"
            fi
          fi
          ;;
        6)
          read -r -p "套餐流量（如 200gb / 1.5tb / 500mb / unlimited，回车保持 ${TRAFFIC_PLAN_LABEL}）: " raw_input || raw_input=""
          if [ -n "$raw_input" ]; then
            if _try_parse_traffic_shorthand "$raw_input"; then
              HY2_NONINTERACTIVE=1 prompt_traffic_plan
            else
              warn "无效的套餐流量：${raw_input}（示例：200gb、1.5tb、500mb、unlimited）"
            fi
          fi
          ;;
        7)
          if [ "$OBFS_ENABLED" = "true" ]; then
            OBFS_ENABLED=false
            log "已切换流量伪装：关闭"
          else
            OBFS_ENABLED=true
            log "已切换流量伪装：开启 (Salamander)"
          fi
          ;;
        8)
          if [ "$PORT_HOP_ENABLED" = "true" ]; then
            PORT_HOP_ENABLED=false
            PORT_HOP_RANGE=""
            log "已切换端口跳跃：关闭"
          else
            PORT_HOP_ENABLED=true
            PORT_HOP_RANGE="${HY2_PORT_HOP_RANGE:-$(default_hop_range)}"
            log "已切换端口跳跃：开启 (${PORT_HOP_RANGE}/UDP)"
          fi
          ;;
        *)
          warn "请输入 1-8、回车开始安装，或 q 取消"
          ;;
      esac
    done
  fi

  panel_port_is_valid "$PANEL_PORT" \
    || die "面板端口 ${PANEL_PORT} 无效或不安全；管理面板仅支持 HTTPS，禁止使用 80"
  validate_port_layout "$PANEL_PORT" "$STATS_PORT"
  validate_xray_port_layout "$XRAY_PORT" "$PANEL_PORT" "$STATS_PORT"
  ensure_install_ports_available "$HY2_PORT" "$PANEL_PORT" "$STATS_PORT" "$XRAY_PORT"

  PANEL_USER="${HY2_PANEL_USER:-admin}"
  PANEL_PASS="${HY2_PANEL_PASS:-$(rand_hex 12)}"
  PANEL_PATH="${HY2_PANEL_PATH:-hy2-$(rand_hex 12)}"
  OBFS_PASSWORD="$(rand_hex 16)"
  API_SECRET="$(rand_hex 24)"
  SNI="${HY2_SNI:-www.amazon.sg}"
  BACKUP_RETENTION_DAYS="${HY2_BACKUP_DAYS:-14}"
  RATE_LIMIT_SUBSCRIPTION="${HY2_RATE_LIMIT_SUBSCRIPTION:-30}"
  RATE_LIMIT_API="${HY2_RATE_LIMIT_API:-120}"
  SPEED_TEST="${HY2_SPEED_TEST:-false}"
  QUIC_KEEP_ALIVE_PERIOD="${HY2_QUIC_KEEP_ALIVE_PERIOD:-5s}"
  QUIC_MAX_IDLE_TIMEOUT="${HY2_QUIC_MAX_IDLE_TIMEOUT:-120s}"
  # IP / sslip 证书无法校验真实 SNI，默认 disable；真实域名可设 HY2_SNI_GUARD=strict
  if [ -n "${HY2_SNI_GUARD:-}" ]; then
    SNI_GUARD="$HY2_SNI_GUARD"
  elif [[ "$DOMAIN" == *sslip.io ]] || [[ "$DOMAIN" == "$PUBLIC_IP" ]]; then
    SNI_GUARD="disable"
  else
    SNI_GUARD="strict"
  fi
  if [ -n "${HY2_CLIENT_INSECURE:-}" ]; then
    CLIENT_INSECURE="$HY2_CLIENT_INSECURE"
  elif [[ "$DOMAIN" == *sslip.io ]] || [[ "$DOMAIN" == "$PUBLIC_IP" ]]; then
    CLIENT_INSECURE="true"
  else
    CLIENT_INSECURE="false"
  fi

  python3 - "$PUBLIC_IP" <<'PYV' >/dev/null 2>&1 || die "公网 IP 格式错误：$PUBLIC_IP"
import ipaddress, sys
value = ipaddress.ip_address(sys.argv[1])
assert value.version in (4, 6)
PYV
  [[ "$NETWORK_INTERFACE" =~ ^[A-Za-z0-9_.:-]+$ ]] || die "网卡名称格式错误"
  DOMAIN="$(_normalize_domain_input "$DOMAIN")" || die "域名格式错误：$DOMAIN"
  [[ "$PANEL_USER" =~ ^[A-Za-z0-9_-]{1,32}$ ]] || die "面板用户名格式错误"
  [[ "$PANEL_PATH" =~ ^[A-Za-z0-9_-]{4,80}$ ]] || die "面板路径格式错误"
  if [ "${#PANEL_PASS}" -lt 8 ] || [ "${#PANEL_PASS}" -gt 128 ]; then
    die "面板密码长度须为 8-128"
  fi
  case "$PANEL_PASS" in
    *$'\n'*|*$'\r'*|*=*) die "面板密码不能包含换行或等号" ;;
  esac
  [[ "$SNI" =~ ^[A-Za-z0-9.-]+$ ]] || die "SNI 格式错误"
  validate_total_bytes "$TOTAL_BYTES"
  [[ "$BACKUP_RETENTION_DAYS" =~ ^[1-9][0-9]{0,3}$ ]] \
    && [ "$BACKUP_RETENTION_DAYS" -le 3650 ] \
    || die "备份保留天数必须是 1-3650 的整数"
  [[ "$RATE_LIMIT_SUBSCRIPTION" =~ ^[0-9]+$ ]] || die "订阅限流必须是整数"
  [[ "$RATE_LIMIT_API" =~ ^[0-9]+$ ]] || die "面板 API 限流必须是整数"
  case "$SPEED_TEST" in
    true|false) ;;
    *) die "SPEED_TEST 只能是 true 或 false" ;;
  esac
  case "$BACKUP_RETENTION_DAYS$RATE_LIMIT_SUBSCRIPTION$RATE_LIMIT_API$SPEED_TEST" in
    *$'\n'*|*$'\r'*) die "配置值不能包含换行" ;;
  esac

  echo
  log "[2/5] 写入配置并优化内核（Swap / BBR / UDP 缓冲）…"

  # 先写 config.env：后面任何一步失败，都可以 bash hy2.sh repair 续装
  ensure_hysteria_user
  ensure_hy2_aio_user

  install -d -o root -g hy2-aio -m 0770 "$CONFIG_DIR"
  install -d -o hy2-aio -g hy2-aio -m 0750 "$STATE_DIR" "$STATE_DIR/backups"
  install -d -o root -g root -m 0755 "$APP_DIR"

  cat > "$ENV_FILE" <<EOF
AIO_VERSION=$AIO_VERSION
PUBLIC_IP=$PUBLIC_IP
${PUBLIC_IPV6:+PUBLIC_IPV6=$PUBLIC_IPV6
}HY2_PORT=$HY2_PORT
XRAY_PORT=$XRAY_PORT
PANEL_PORT=$PANEL_PORT
STATS_PORT=$STATS_PORT
DOMAIN=$DOMAIN
NETWORK_INTERFACE=$NETWORK_INTERFACE
TOTAL_BYTES=$TOTAL_BYTES
OBFS_PASSWORD=$OBFS_PASSWORD
OBFS_ENABLED=$OBFS_ENABLED
API_SECRET=$API_SECRET
PANEL_PATH=$PANEL_PATH
PANEL_USER=$PANEL_USER
PANEL_PASS=$PANEL_PASS
SNI=$SNI
BACKUP_RETENTION_DAYS=$BACKUP_RETENTION_DAYS
RATE_LIMIT_SUBSCRIPTION=$RATE_LIMIT_SUBSCRIPTION
RATE_LIMIT_API=$RATE_LIMIT_API
SPEED_TEST=$SPEED_TEST
QUIC_KEEP_ALIVE_PERIOD=$QUIC_KEEP_ALIVE_PERIOD
QUIC_MAX_IDLE_TIMEOUT=$QUIC_MAX_IDLE_TIMEOUT
SNI_GUARD=$SNI_GUARD
CLIENT_INSECURE=$CLIENT_INSECURE
PORT_HOP_ENABLED=$PORT_HOP_ENABLED
PORT_HOP_RANGE=$PORT_HOP_RANGE
PORT_HOP_INTERVAL=$PORT_HOP_INTERVAL
EOF
  if [ -n "${HY2_FETCH_MODULES_SHA:-}" ]; then
    printf 'HY2_MODULES_SHA=%s\n' "$HY2_FETCH_MODULES_SHA" >> "$ENV_FILE"
  fi
  if is_commit_sha "${HY2_FETCH_COMMIT:-}"; then
    printf 'HY2_REPO_SHA=%s\n' "$HY2_FETCH_COMMIT" >> "$ENV_FILE"
  fi
  if [ -n "${HY2_REPO:-}" ] || [ "${REPO_SLUG:-$DEFAULT_REPO_SLUG}" != "$DEFAULT_REPO_SLUG" ]; then
    printf 'HY2_REPO=%s\n' "${REPO_SLUG:-$HY2_REPO}" >> "$ENV_FILE"
  fi
  case "${REPO_TRACK:-${REPO_REF:-}}" in
    main) printf 'HY2_TRACK_REF=main\n' >> "$ENV_FILE" ;;
  esac
  chown root:hy2-aio "$ENV_FILE"
  chmod 0640 "$ENV_FILE"

  configure_swap_and_kernel
  log "[3/5] 下载并安装 Hysteria2 / Xray / Caddy…"
  install_hysteria
  install_xray
  ensure_reality_env
  install_caddy_v12

  configure_firewall_v12

  log "[4/5] 生成用户、证书与管理面板…"
  generate_users "$users_count"
  ensure_mode_file
  create_certificate
  write_rebuild_helper
  write_xray_rebuild_helper
  "$REBUILD_FILE"
  chown hysteria:hysteria "$HYSTERIA_CONFIG"
  chmod 0660 "$HYSTERIA_CONFIG"
  "$XRAY_REBUILD_FILE"
  chown hy2-aio:hy2-aio "$XRAY_CONFIG"
  chmod 0640 "$XRAY_CONFIG"

  write_backend
  write_panel
  write_systemd
  write_caddy
  write_access_file
  ensure_hysteria_config_perms

  # 安装模块到系统目录
  local modules_dir="/usr/local/lib/hy2-aio/modules"
  [ -f "${SCRIPT_DIR}/lib/core.sh" ] || die "找不到模块源：${SCRIPT_DIR}/lib/core.sh"
  mkdir -p "$modules_dir/lib" "$modules_dir/bin"
  cp -a "${SCRIPT_DIR}/lib/"* "$modules_dir/lib/"
  cp -a "${SCRIPT_DIR}/bin/"* "$modules_dir/bin/"
  if [ -d "${SCRIPT_DIR}/assets" ]; then
    mkdir -p "$modules_dir/assets"
    cp -a "${SCRIPT_DIR}/assets/." "$modules_dir/assets/"
  fi
  if [ -d "${SCRIPT_DIR}/web" ]; then
    mkdir -p "$modules_dir/web"
    cp -a "${SCRIPT_DIR}/web/." "$modules_dir/web/"
  fi
  if [ -d "${SCRIPT_DIR}/app" ]; then
    mkdir -p "$modules_dir/app"
    cp -a "${SCRIPT_DIR}/app/." "$modules_dir/app/"
  fi

  install_relay_assets "$modules_dir"

  # 先装 CLI：后面服务启动失败时 hy2 仍可用（同 repair 的顺序约定）
  install_hy2_cli "${modules_dir}/bin/hy2.sh"

  log "[5/5] 启动服务并检测 HTTPS 可用性…"
  systemctl daemon-reload
  systemctl enable hysteria-server.service hy2-xray.service hy2-aio.service hy2-aio-reload-hysteria.path hy2-aio-reload-xray.path caddy.service >/dev/null
  systemctl restart hysteria-server.service
  sleep 2
  systemctl restart hy2-aio.service
  restart_hy2_xray_or_die
  systemctl start hy2-aio-reload-hysteria.path
  systemctl start hy2-aio-reload-xray.path
  systemctl restart caddy.service
  sleep 3
  wait_services

  api_post sync >/dev/null || true

  write_access_file
  test_https
  # Caddy 刚签下 Let's Encrypt 证书后立即同步给 Hysteria 并重启，避免首装一直挂着自签证书
  if reuse_caddy_certificate 2>/dev/null; then
    systemctl restart hysteria-server.service || true
  fi

  local port_suffix="" first_sub=""
  [ "${PANEL_PORT:-443}" != "443" ] && port_suffix=":${PANEL_PORT}"
  first_sub="$(python3 - "$USERS_FILE" "$(url_host "$DOMAIN")" "$port_suffix" <<'PYS' 2>/dev/null || true
import json, sys
users = json.load(open(sys.argv[1], encoding="utf-8"))
for name in sorted(users):
    tok = str((users[name] or {}).get("token") or "").strip()
    if tok:
        print(f"{name}\thttps://{sys.argv[2]}{sys.argv[3]}/s/{tok}")
        break
PYS
)"

  echo
  print_welcome_banner
  echo "============================================================"
  echo " 安装完成"
  echo "============================================================"
  echo "面板地址：https://$(url_host "$DOMAIN")${port_suffix}/${PANEL_PATH}/"
  echo "面板账号：${PANEL_USER}"
  echo "面板密码：${PANEL_PASS}"
  if [ -n "$first_sub" ]; then
    echo "首个订阅（${first_sub%%$'\t'*}）：${first_sub#*$'\t'}"
  fi
  echo "以后查看面板账号：hy2 panel"
  echo "账号/订阅：hy2 show"
  echo "            或打开上面的面板复制订阅"
  echo
  echo "以后常用（需 root；有 sudo 可加 sudo）："
  echo "  hy2           # 菜单"
  echo "  hy2 panel     # 查看面板账号和密码"
  echo "  hy2 show      # 看账号和订阅"
  echo "  hy2 obfs off  # 断线频繁时可关伪装"
  echo "  hy2 upgrade && hy2 restart  # 升级到最新版并重启"
  echo
  echo "云控制台防火墙请放行：TCP 80、TCP ${PANEL_PORT}、UDP ${HY2_PORT}、TCP ${XRAY_PORT}"
  if [[ "$PUBLIC_IP" == *:* ]] || [ -n "${PUBLIC_IPV6:-}" ]; then
    echo "当前已启用 IPv6，请在云安全组确认上述端口已对 ::/0 放行"
  fi
  if [ "${PORT_HOP_ENABLED:-false}" = "true" ]; then
    echo "端口跳跃已开启，还需额外放行：UDP ${PORT_HOP_RANGE}"
    echo "自检：hy2 hop check；关闭：hy2 hop off"
  fi
  echo "============================================================"
}

wait_services() {
  local service
  for service in hysteria-server.service hy2-xray.service hy2-aio.service caddy.service; do
    systemctl is-active --quiet "$service" || {
      journalctl -u "$service" --no-pager -n 80 >&2 || true
      die "服务启动失败：$service"
    }
  done
}

test_https() {
  local panel_url="https://$(url_host "$DOMAIN"):${PANEL_PORT}/${PANEL_PATH}/" code=""
  log "等待 HTTPS 证书与面板可用"
  for _ in $(seq 1 24); do
    code="$(curl -fsS -u "${PANEL_USER}:${PANEL_PASS}" \
      -o /dev/null -w '%{http_code}' \
      --connect-timeout 5 --max-time 12 "$panel_url" 2>/dev/null || true)"
    [ "$code" = "200" ] && break
    sleep 5
  done

  if [ "$code" != "200" ]; then
    warn "面板 HTTPS 暂未成功。请确认云控制台已放行 TCP 80、TCP ${PANEL_PORT}、UDP ${HY2_PORT}、TCP ${XRAY_PORT}。"
    if [ "${PORT_HOP_ENABLED:-false}" = "true" ]; then
      warn "端口跳跃已开启，云安全组还需放行 UDP ${PORT_HOP_RANGE}。"
    fi
    warn "Caddy 日志：journalctl -u caddy -n 100 --no-pager"
  else
    log "HTTPS 面板测试成功：HTTP 200"
  fi
}

auto_cmd() {
  need_root auto

  if [ ! -f "$SERVICE_FILE" ]; then
    install_stack
    return
  fi

  local problems=()
  [ -f "$ENV_FILE" ] || problems+=("缺少 $ENV_FILE")
  [ -f "$APP_FILE" ] || problems+=("缺少 $APP_FILE")
  systemctl is-active --quiet hy2-aio.service || problems+=("hy2-aio.service 未运行")

  if [ "${#problems[@]}" -eq 0 ]; then
    log "HY2 AIO 运行正常"
    return
  fi

  echo "检测到问题："
  printf '  - %s\n' "${problems[@]}"
  echo "0. 修复"
  echo "1. 跳过"
  [ -t 0 ] || { warn "请使用 ssh -t 选择修复"; return 1; }
  local choice
  read -r -p "请选择 [0/1]: " choice || choice="1"
  [ "$choice" = "0" ] && repair_cmd || log "跳过修复"
}

usage() {
  cat <<EOF
HY2 AIO v${AIO_VERSION}

用法：
  bash hy2.sh install          # 交互式一屏确认安装（回车即按默认值装完）
  bash hy2.sh install -y       # 全自动安装（无需人工按键）
  bash hy2.sh install --domain panel.example.com --users 3 --traffic 2tb
  bash hy2.sh repair           # 按本脚本钉死的版本拉取并修复
  bash hy2.sh upgrade          # 拉 GitHub 最新版并修复
  hy2                          # 打开交互菜单
  hy2 upgrade                  # 同上（装好后推荐）

install 快捷参数：
  -y, --yes, --quick           # 全自动安装（免确认）
  --ip <IP>                    # 指定公网 IPv4 / IPv6
  --ipv6 <IPv6>                # 指定双栈附加 IPv6
  --domain <域名>              # 自定义面板/订阅域名
  --port <端口>                # Hysteria UDP 端口（默认 8443）
  --panel-port <端口>          # 面板 HTTPS 端口（默认 443）
  --users <数量>               # 初始用户数（1-99，默认 5）
  --traffic <额度>             # 套餐流量（如 500mb / 100gb / 1.5tb / unlimited）
  --obfs / --no-obfs           # 开启/关闭 Salamander 混淆（默认开）
  --hop                        # 安装时直接开启端口跳跃
  --repo <owner/repo>          # 指定 GitHub 仓库（fork 适用）
  --ref <分支/tag>             # 指定分支或版本 tag

说明：管理命令需要 root。已是 root 直接 hy2；有 sudo 可写 sudo hy2。

菜单模式：
  hy2                          # 打开菜单

命令模式：
  hy2 status                   # 查看状态
  hy2 show                     # 显示账号
  hy2 panel                    # 查看面板账号和密码
  hy2 sync                     # 同步数据
  hy2 mode                     # 速率模式菜单
  hy2 mode show                # 显示当前模式
  hy2 users                    # 用户列表
  hy2 add-user <用户名>        # 添加用户
  hy2 remove-user <用户名>     # 删除用户
  hy2 rotate-user <用户名>     # 轮换密钥
  hy2 note <用户名> [备注]     # 设置设备备注（留空清除）
  hy2 disable <用户名>         # 禁用用户
  hy2 enable <用户名>          # 启用用户
  hy2 on                       # 开启 Hysteria（需至少一个已启用用户）
  hy2 off                      # 关闭 Hysteria（停监听，不删用户）
  hy2 backup                   # 备份
  hy2 rollback                 # 回滚最近快照
  hy2 logs [行数]              # 查看日志
  hy2 restart                  # 重启 Hysteria + Xray + 面板后端 + Caddy
  hy2 cert                     # 重新申请面板/订阅 HTTPS 证书（安装后证书没签下来用）
  hy2 update                   # 更新 Hysteria 内核
  hy2 update-xray              # 更新 Xray 内核
  hy2 upgrade                  # 升级 HY2 AIO 到最新 Release
  hy2 repair                   # 用当前已装模块修复
  hy2 uninstall                # 完全卸载（服务、组件、配置、数据全清，可直接重装）
  hy2 obfs show                # 查看混淆状态
  hy2 obfs on|off              # 开启/关闭 Salamander 混淆
  hy2 hop show                 # 查看端口跳跃状态
  hy2 hop on|off               # 开启/关闭端口跳跃（会重启 Hysteria）
  hy2 hop check                # 自检：防火墙工具、CAP_NET_ADMIN、监听与重定向规则
  hy2 hop range 8443-9443      # 设置范围（必须从 HY2_PORT 开始，跨度 ≤2000）
  hy2 port show                # 查看 HY2 / VLESS 当前端口
  hy2 port hy2 8443-9443       # 改 HY2 端口（范围=开启端口跳跃）
  hy2 port vless 2083          # 改 VLESS 端口（端口被干扰时换口）
  hy2 hop interval 30          # 设置跳跃间隔（5-3600 秒）
  hy2 ipv6 show|auto|off|<IPv6> # 查看或开关双栈 IPv6 支持
  hy2 deps                     # 运行环境自检（缺哪些命令）
  hy2 deps fix                 # 缺什么按发行版自动装什么
  hy2 help|-h|--help|-help

无人值守安装：
  sudo HY2_NONINTERACTIVE=1 HY2_USERS=5 HY2_TOTAL_TB=1 bash hy2.sh install

可选环境变量：
  HY2_PUBLIC_IP       手动指定公网 IP（IPv4 或 IPv6）
  HY2_PUBLIC_IPV6     手动指定双栈附加公网 IPv6（主 IP 为 IPv4 时生效）
  HY2_INTERFACE       手动指定网卡
  HY2_DOMAIN          自定义域名（必须已解析到服务器）
  HY2_USERS           用户数量，默认 5
  HY2_TOTAL_UNIT      流量单位：mb|gb|tb|unlimited（默认交互选择，回车=tb）
  HY2_TOTAL_VALUE     流量数值（配合 HY2_TOTAL_UNIT，可小数），默认 1
  HY2_TOTAL_TB        兼容旧变量：十进制 TB
  HY2_TOTAL_BYTES     直接指定字节数；0 = 无限流量
  HY2_PANEL_USER      面板用户名，默认 admin
  HY2_PANEL_PASS      面板密码
  HY2_PANEL_PATH      面板随机路径
  HY2_SNI             客户端 SNI，默认 www.amazon.sg
  HY2_PORT            Hysteria UDP 端口，安装向导默认 8443
  XRAY_PORT           VLESS+Reality TCP 端口，默认与 HY2_PORT 相同
  HY2_OBFS            Salamander 混淆 0/1，默认 1（开）
  HY2_PORT_HOP        安装时启用端口跳跃 0/1，默认 0（关）
  HY2_PORT_HOP_RANGE  端口跳跃范围，默认 HY2_PORT 至 HY2_PORT+1000
  HY2_PORT_HOP_INTERVAL 跳跃间隔秒数，默认 30（范围 5-3600）
  HY2_SPEED_TEST      开启 Hysteria speedTest（默认 false）
  HY2_SNI_GUARD       SNI 校验：disable|strict（真实域名默认 strict）
  HY2_CLIENT_INSECURE 客户端 skip-cert-verify（真实域名默认 false）
  HY2_BACKUP_DAYS     备份保留天数，默认 14
  HY2_RATE_LIMIT_SUBSCRIPTION  订阅 /s/ 每 IP 每分钟次数，默认 30
  HY2_RATE_LIMIT_API  面板 API 每 IP 每分钟次数，默认 120
  HY2_REPO            GitHub 仓库 slug，默认 serendip215-cell/hy2-allin-one
  HY2_REPO_URL        模块下载地址（覆盖 raw 默认；fork 请优先用 HY2_REPO）
  HY2_REPO_REF        Git 分支/tag/commit；upgrade 空值=已记住的轨道或 latest
  HY2_YES             设为 1 跳过卸载确认
  HY2_PURGE           已废弃（卸载默认即完全删除，保留此变量仅为兼容）
  HYSTERIA_VERSION    钉死的 Hysteria 版本，默认 v2.14.0
  XRAY_VERSION        钉死的 Xray-core 版本，默认 v26.3.27
  CADDY_VERSION       钉死的 Caddy 版本（非 apt 回退），默认 v2.11.4
EOF
}

# 主入口
main() {
  local command="${1:-menu}"
  local module_source tmp_dir

  # 安装阶段若带 --repo / --ref，需在下载远程模块前写入 REPO_SLUG / REPO_REF
  if [ "$command" = "install" ]; then
    local _prev="" _a=""
    for _a in "$@"; do
      if [ "$_prev" = "--repo" ]; then
        HY2_REPO="$_a"; REPO_SLUG="$_a"; _prev=""; continue
      elif [ "$_prev" = "--ref" ]; then
        HY2_REPO_REF="$_a"; REPO_REF="$_a"; _prev=""; continue
      fi
      case "$_a" in
        --repo) _prev="--repo" ;;
        --ref) _prev="--ref" ;;
        --repo=*) HY2_REPO="${_a#--repo=}"; REPO_SLUG="$HY2_REPO" ;;
        --ref=*) HY2_REPO_REF="${_a#--ref=}"; REPO_REF="$HY2_REPO_REF" ;;
      esac
    done
  fi

  # upgrade 始终按仓库参数链拉取；开发树的 lib/ 只用于 install/repair/日常命令。
  module_source="$(choose_module_source "$command")"
  case "$module_source" in
    remote)
      if [ "$command" = "upgrade" ]; then
        resolve_upgrade_source
        if upgrade_already_current "${HY2_ENV_FILE:-/etc/hy2-aio/config.env}" "${REPO_TRACK:-$REPO_REF}"; then
          _bootstrap_log "已是 $(normalize_aio_version "${REPO_TRACK:-$REPO_REF}")，提交未变化，无需升级"
          _bootstrap_log "上次哈希：$(hash_label "$(read_env_value HY2_MODULES_SHA)" "$(read_env_value HY2_REPO_SHA)")"
          _bootstrap_log "本次哈希：$(hash_label "$(read_env_value HY2_MODULES_SHA)" "${HY2_FETCH_COMMIT:-}")"
          return 0
        fi
      else
        apply_repo_url
        if [ "$command" = "repair" ]; then
          if [ -z "${HY2_PERSIST_TRACK:-}" ]; then
            case "${HY2_REPO_REF:-}" in
              ""|latest) ;;
              v[0-9]*|[0-9]*) ;;
              *)
                HY2_PERSIST_TRACK="$HY2_REPO_REF"
                export HY2_PERSIST_TRACK
                ;;
            esac
          fi
          if [ -z "${HY2_PERSIST_REPO:-}" ] && [ -n "${HY2_REPO:-}" ]; then
            HY2_PERSIST_REPO="$HY2_REPO"
            export HY2_PERSIST_REPO
          fi
          REPO_TRACK="${REPO_TRACK:-${HY2_PERSIST_TRACK:-$REPO_REF}}"
          log_upgrade_plan
        fi
        pin_github_raw_to_commit
        log_repo_source "模块来源"
      fi
      tmp_dir="$(mktemp -d)"
      fetch_modules "$tmp_dir"
      SCRIPT_DIR="$tmp_dir"
      load_local_modules
      ;;
    local)
      load_local_modules
      ;;
    *)
      if [ -f "/usr/local/lib/hy2-aio/modules/lib/core.sh" ]; then
        load_installed_modules
      else
        _bootstrap_die "模块未安装。请运行：sudo bash hy2.sh install   或先 git clone 完整仓库再 repair"
      fi
      ;;
  esac

  # 解析命令（入口特有命令在此处理，其余统一走 lib/cli.sh 的 dispatch_cli_command）
  case "$command" in
    install)    shift; install_stack "$@" ;;
    repair)     repair_cmd "${2:-${HY2_UPGRADE_BANNER:-0}}" ;;
    upgrade)    repair_cmd 1 ;;   # 升级要连带把内核升到内置默认版本
    *)          dispatch_cli_command "$@" ;;
  esac
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  main "$@"
fi
