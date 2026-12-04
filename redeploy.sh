#!/usr/bin/env bash
# KFlow 一键重新部署脚本
# - 可选拉取最新代码
# - 安装依赖、检查配置、备份数据库并执行迁移
# - 停止本项目旧进程
# - 使用 setsid 脱离终端，在后台启动 Web、显影、心映和小 K worker
# - 默认监听 0.0.0.0，使服务可通过服务器网卡/反向代理访问
set -Eeuo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RUNTIME_DIR="${RUNTIME_DIR:-/tmp/kflow-homepage}"
SERVER_LOG="${SERVER_LOG:-${RUNTIME_DIR}/server.log}"
WORKER_LOG="${WORKER_LOG:-${RUNTIME_DIR}/imaging-worker.log}"
COMMUNITY_AI_LOG="${COMMUNITY_AI_LOG:-${RUNTIME_DIR}/community-ai.log}"
PERSONALITY_LOG="${PERSONALITY_LOG:-${RUNTIME_DIR}/personality-worker.log}"
SERVER_PID_FILE="${SERVER_PID_FILE:-${RUNTIME_DIR}/server.pid}"
WORKER_PID_FILE="${WORKER_PID_FILE:-${RUNTIME_DIR}/imaging-worker.pid}"
COMMUNITY_AI_PID_FILE="${COMMUNITY_AI_PID_FILE:-${RUNTIME_DIR}/community-ai.pid}"
PERSONALITY_PID_FILE="${PERSONALITY_PID_FILE:-${RUNTIME_DIR}/personality-worker.pid}"
LOCK_FILE="${LOCK_FILE:-${RUNTIME_DIR}/redeploy.lock}"
BIND_HOST="${HOST:-0.0.0.0}"
WORKER_INTERVAL="${WORKER_INTERVAL:-2}"
START_TIMEOUT="${START_TIMEOUT:-20}"
PULL_LATEST=0

usage() {
  cat <<'USAGE'
用法：
  ./redeploy.sh             使用当前工作区代码重新部署
  ./redeploy.sh --pull      先执行 git pull --ff-only，再重新部署
  ./redeploy.sh --help      显示帮助

可选环境变量：
  GUNICORN_BIND=127.0.0.1:9000  Web 监听地址；默认回环，由同机 Caddy 反代
  GUNICORN_WORKERS=3        进程数（gthread，每个进程 4 线程）
  PORT=9000                 服务端口；未设置时读取 Django/.env 配置
  PUBLIC_URL=https://域名/  部署后额外执行公网健康检查
  WORKER_INTERVAL=2         显影与心映任务轮询间隔（秒）
  START_TIMEOUT=20          启动健康检查超时（秒）
USAGE
}

for arg in "$@"; do
  case "$arg" in
    --pull) PULL_LATEST=1 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "[ERROR] 未知参数：$arg" >&2; usage >&2; exit 2 ;;
  esac
done

mkdir -p "$RUNTIME_DIR"
cd "$PROJECT_DIR"

# 防止两个重新部署任务同时操作同一服务。
exec 9>"$LOCK_FILE"
if ! flock -n 9; then
  echo "[ERROR] 已有重新部署任务正在运行：$LOCK_FILE" >&2
  exit 1
fi

if [[ -x "$PROJECT_DIR/.venv/bin/python" ]]; then
  PYTHON="$PROJECT_DIR/.venv/bin/python"
  PIP="$PROJECT_DIR/.venv/bin/pip"
elif command -v python3 >/dev/null 2>&1; then
  PYTHON="$(command -v python3)"
  PIP="$PYTHON -m pip"
else
  echo "[ERROR] 未找到 Python。" >&2
  exit 1
fi

if [[ ! -f manage.py ]]; then
  echo "[ERROR] $PROJECT_DIR/manage.py 不存在。" >&2
  exit 1
fi

export HOST="$BIND_HOST"
if [[ -z "${PORT:-}" ]]; then
  PORT="$($PYTHON -c 'import os; os.environ.setdefault("DJANGO_SETTINGS_MODULE", "kflow.settings"); from django.conf import settings; print(settings.SERVER_PORT)')"
fi
if [[ ! "$PORT" =~ ^[0-9]+$ ]] || (( PORT < 1 || PORT > 65535 )); then
  echo "[ERROR] 无效端口：$PORT" >&2
  exit 1
fi
export PORT

# gunicorn 默认只监听回环，由同机 Caddy 反代；想直连调试再显式覆盖。
export GUNICORN_BIND="${GUNICORN_BIND:-127.0.0.1:${PORT}}"

log() {
  printf '[%s] %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*"
}

install_rankings_schedule() {
  if [[ ! -f "$PROJECT_DIR/scripts/setup_cron.sh" ]]; then
    log "[WARN] 未找到榜单定时任务脚本，跳过安装。"
    return 0
  fi
  if ! command -v crontab >/dev/null 2>&1; then
    log "[WARN] 当前环境没有 crontab，无法安装榜单每日抓取任务。"
    return 0
  fi
  log "安装/更新榜单定时任务（每日抓取、每小时热度重算）..."
  bash "$PROJECT_DIR/scripts/setup_cron.sh"
}

seed_reference_content() {
  log "同步成就与学习内容..."
  "$PYTHON" manage.py seed_achievements
  "$PYTHON" manage.py seed_learn
  "$PYTHON" manage.py seed_feeds
  # 具身智能信源 + 社区版块必须随部署幂等落地，否则 fetch_feeds 没有 lrc- 源
  # 可抓，专题页的行业动态永远是调研快照。此处只 seed，不抓取（抓取在 Web 起来后）。
  log "配置具身智能信源与社区版块..."
  "$PYTHON" manage.py seed_lrobotcup_sources
  "$PYTHON" manage.py seed_lrobotcup
}

process_belongs() {
  local pid="$1"
  local command_pattern="$2"
  local cwd args
  [[ "$pid" =~ ^[0-9]+$ ]] || return 1
  cwd="$(readlink -f "/proc/$pid/cwd" 2>/dev/null || true)"
  [[ "$cwd" == "$PROJECT_DIR" ]] || return 1
  args="$(tr '\0' ' ' < "/proc/$pid/cmdline" 2>/dev/null || true)"
  [[ "$args" == *"$command_pattern"* ]]
}

project_pids() {
  local command_pattern="$1"
  local pid
  while read -r pid; do
    [[ -n "$pid" && "$pid" != "$$" ]] || continue
    process_belongs "$pid" "$command_pattern" || continue
    printf '%s\n' "$pid"
  done < <(pgrep -f 'manage\.py|[ /]gunicorn' 2>/dev/null || true)
}

stop_group() {
  local label="$1"
  local command_pattern="$2"
  local pid_file="$3"
  local -a pids=()
  local pid

  if [[ -s "$pid_file" ]]; then
    pid="$(cat "$pid_file" 2>/dev/null || true)"
    if kill -0 "$pid" 2>/dev/null && process_belongs "$pid" "$command_pattern"; then
      pids+=("$pid")
    fi
  fi
  while read -r pid; do
    [[ -n "$pid" ]] || continue
    if [[ ! " ${pids[*]:-} " =~ " $pid " ]]; then
      pids+=("$pid")
    fi
  done < <(project_pids "$command_pattern")

  if (( ${#pids[@]} == 0 )); then
    rm -f "$pid_file"
    log "$label：没有旧进程。"
    return
  fi

  log "$label：停止旧进程 ${pids[*]}..."
  kill "${pids[@]}" 2>/dev/null || true
  for ((i=0; i<10; i++)); do
    local alive=0
    for pid in "${pids[@]}"; do
      if kill -0 "$pid" 2>/dev/null; then alive=1; fi
    done
    (( alive == 0 )) && break
    sleep 1
  done
  for pid in "${pids[@]}"; do
    if kill -0 "$pid" 2>/dev/null; then
      log "$label：进程 $pid 未正常退出，强制终止。"
      kill -KILL "$pid" 2>/dev/null || true
    fi
  done
  rm -f "$pid_file"
}

wait_for_pid() {
  local command_pattern="$1"
  local pid_file="$2"
  local pid
  for ((i=0; i<50; i++)); do
    pid="$(project_pids "$command_pattern" | head -n 1 || true)"
    if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null; then
      printf '%s\n' "$pid" > "$pid_file"
      return 0
    fi
    sleep 0.1
  done
  return 1
}

on_error() {
  local status=$?
  echo >&2
  echo "[ERROR] 重新部署失败（退出码 $status）。" >&2
  echo "--- Web 日志：$SERVER_LOG ---" >&2
  tail -n 80 "$SERVER_LOG" 2>/dev/null >&2 || true
  echo "--- Worker 日志：$WORKER_LOG ---" >&2
  tail -n 80 "$WORKER_LOG" 2>/dev/null >&2 || true
  echo "--- 小 K 日志：$COMMUNITY_AI_LOG ---" >&2
  tail -n 40 "$COMMUNITY_AI_LOG" 2>/dev/null >&2 || true
  echo "--- 心映 worker 日志：$PERSONALITY_LOG ---" >&2
  tail -n 80 "$PERSONALITY_LOG" 2>/dev/null >&2 || true
  exit "$status"
}
trap on_error ERR

if (( PULL_LATEST == 1 )); then
  log "拉取最新代码（git pull --ff-only）..."
  git pull --ff-only
fi

log "安装/校验 Python 依赖..."
if [[ "$PIP" == *' '* ]]; then
  $PYTHON -m pip install -r requirements.txt
else
  "$PIP" install -r requirements.txt
fi

log "构建 Tailwind + daisyUI 样式..."
if [[ -x scripts/build-css.sh ]]; then
  ./scripts/build-css.sh
else
  echo "[WARN] 未找到 scripts/build-css.sh，跳过样式构建" >&2
fi

log "执行 Django 系统检查..."
"$PYTHON" manage.py check

if [[ -f data/homepage.db ]]; then
  BACKUP_PATH="data/homepage.db.backup-django-$(date +%Y%m%d%H%M%S)"
  log "备份数据库到 $BACKUP_PATH..."
  "$PYTHON" manage.py backup_database --destination "$BACKUP_PATH"
fi

log "执行数据库迁移..."
"$PYTHON" manage.py migrate --fake-initial --noinput
install_rankings_schedule

log "检查 Arena 榜单首次同步..."
if ! "$PYTHON" manage.py crawl_external --source arena --if-missing; then
  log "Arena 榜单初始化未完成，请查看输出。"
fi

# 先停止 worker，再停止 Web，避免部署期间继续领取新任务。
stop_group "心映 worker" "manage.py process_personality_jobs" "$PERSONALITY_PID_FILE"
stop_group "小 K AI 回复进程" "manage.py process_community_ai_jobs" "$COMMUNITY_AI_PID_FILE"
stop_group "显影 worker" "manage.py process_imaging_jobs" "$WORKER_PID_FILE"
stop_group "Web 服务（旧 runserver）" "manage.py runserver" "$SERVER_PID_FILE"
stop_group "Web 服务" "gunicorn" "$SERVER_PID_FILE"

# 种子数据必须等所有写库进程停下再跑。
# SQLite 同一时刻只允许一个写者，而 seed_achievements 是 60+ 次独立的
# update_or_create；线上 gunicorn + 三个 worker + 统计中间件同时在写，
# 每次抢锁都可能耗掉 30 秒 busy timeout，最后直接 database is locked。
# 顺序反了就会让部署停在半路（set -e 直接退出，旧进程还活着）。
seed_reference_content

: > "$SERVER_LOG"
: > "$WORKER_LOG"
: > "$COMMUNITY_AI_LOG"
: > "$PERSONALITY_LOG"

log "后台启动显影 worker..."
setsid -f "$PYTHON" manage.py process_imaging_jobs --interval "$WORKER_INTERVAL" \
  9>&- >> "$WORKER_LOG" 2>&1 < /dev/null
wait_for_pid "manage.py process_imaging_jobs" "$WORKER_PID_FILE"

log "后台启动小 K AI 回复进程..."
setsid -f "$PYTHON" manage.py process_community_ai_jobs --interval 2 \
  9>&- >> "$COMMUNITY_AI_LOG" 2>&1 < /dev/null
wait_for_pid "manage.py process_community_ai_jobs" "$COMMUNITY_AI_PID_FILE"

log "后台启动心映 worker..."
setsid -f "$PYTHON" manage.py process_personality_jobs --interval "$WORKER_INTERVAL" \
  9>&- >> "$PERSONALITY_LOG" 2>&1 < /dev/null
wait_for_pid "manage.py process_personality_jobs" "$PERSONALITY_PID_FILE"

log "后台启动 Web 服务（gunicorn）：http://${GUNICORN_BIND} ..."
setsid -f "$PYTHON" -m gunicorn -c deploy/gunicorn.conf.py kflow.wsgi:application \
  9>&- >> "$SERVER_LOG" 2>&1 < /dev/null
if ! wait_for_pid "gunicorn" "$SERVER_PID_FILE"; then
  echo "[ERROR] gunicorn 未能启动。先确认依赖已装：$PYTHON -m pip install gunicorn" >&2
  exit 1
fi

log "等待本地 HTTP 健康检查..."
LOCAL_URL="http://127.0.0.1:${PORT}/"
healthy=0
for ((i=0; i<START_TIMEOUT; i++)); do
  if curl -fsS --max-time 3 "$LOCAL_URL" >/dev/null 2>&1; then
    healthy=1
    break
  fi
  sleep 1
done
if (( healthy == 0 )); then
  echo "[ERROR] 本地健康检查失败：$LOCAL_URL" >&2
  return_code=1
  false
fi

SERVER_PID="$(cat "$SERVER_PID_FILE")"
WORKER_PID="$(cat "$WORKER_PID_FILE")"
COMMUNITY_AI_PID="$(cat "$COMMUNITY_AI_PID_FILE")"
PERSONALITY_PID="$(cat "$PERSONALITY_PID_FILE")"
for worker_pid in "$WORKER_PID" "$COMMUNITY_AI_PID" "$PERSONALITY_PID"; do
  kill -0 "$worker_pid" 2>/dev/null
done

log "本地健康检查通过：$LOCAL_URL"
if [[ -n "${PUBLIC_URL:-}" ]]; then
  log "检查公网地址：$PUBLIC_URL"
  curl -fsS --max-time 15 "$PUBLIC_URL" >/dev/null
  log "公网健康检查通过：$PUBLIC_URL"
else
  log "未设置 PUBLIC_URL，跳过公网 HTTP 检查。"
fi

# 部署后立即抓一次 AI 电讯，避免等到下一个整点/半点 cron 才有内容（失败不影响部署结果）。
FEED_FETCH_LOG="${FEED_FETCH_LOG:-/tmp/kflow-vibecoding/fetch-feeds.log}"
mkdir -p "$(dirname "$FEED_FETCH_LOG")"
log "立即抓取一次 AI 电讯（含具身智能信源）…"
if "$PYTHON" manage.py fetch_feeds --prune-days 0 >>"$FEED_FETCH_LOG" 2>&1; then
  log "AI 电讯已刷新（日志：$FEED_FETCH_LOG）"
else
  log "[WARN] 首次抓取有信源失败，30 分钟内的定时任务会自动重试。"
fi

# 自检具身智能抓取链路（只读）；失败只告警，不让整个部署回滚（单源网络抖动常见）。
log "自检具身智能抓取链路…"
if "$PYTHON" manage.py verify_lrobotcup_feeds --strict; then
  log "具身智能抓取链路自检通过。"
else
  log "[WARN] 具身智能抓取链路尚未就绪（多为上游网络抖动）；"
  log "       可运行 bash scripts/setup_lrobotcup_feeds.sh --verify-only 复查，"
  log "       30 分钟定时任务会自动重试抓取。"
fi

trap - ERR
cat <<DONE

========================================
 KFlow 重新部署成功
 Web PID:       $SERVER_PID
 显影 worker:   $WORKER_PID
 小 K AI PID:   $COMMUNITY_AI_PID
 心映 worker:   $PERSONALITY_PID
 监听地址:      ${BIND_HOST}:${PORT}
 本地检查:      $LOCAL_URL
 Web 日志:      $SERVER_LOG
 显影日志:      $WORKER_LOG
 小 K AI 日志:  $COMMUNITY_AI_LOG
 心映日志:      $PERSONALITY_LOG
----------------------------------------
 查看日志:
   tail -f "$SERVER_LOG"
   tail -f "$WORKER_LOG"
   tail -f "$PERSONALITY_LOG"
 再次部署:
   PUBLIC_URL=https://你的域名/ ./redeploy.sh --pull
========================================
DONE
