#!/bin/bash
# Apagado limpio del stack vtec_sdv: SIGINT -> SIGTERM -> SIGKILL
# Uso: ./stop_vtec.sh

CAN_IF="can2"
SESSION_PREFIX="vtec_sdv"
INT_WAIT=10   # segundos de espera tras SIGINT
TERM_WAIT=5   # segundos de espera tras SIGTERM

# Si se cierra la terminal a medias, el apagado continúa
trap '' HUP

log() { echo "[stop] $*" 2>/dev/null; }

# PID dado + todos sus descendientes
tree() {
  local child
  echo "$1"
  for child in $(pgrep -P "$1"); do tree "$child"; done
}

# De una lista de PIDs, devuelve los que siguen vivos (ignora zombies)
alive() {
  local p s
  for p in "$@"; do
    s=$(ps -o stat= -p "$p" 2>/dev/null)
    [[ -n "$s" && "$s" != Z* ]] && echo "$p"
  done
}

# Espera hasta $1 segundos a que terminen los PIDs restantes
wait_pids() {
  local end=$((SECONDS + $1)); shift
  while (( SECONDS < end )); do
    [[ -z "$(alive "$@")" ]] && return 0
    sleep 0.5
  done
  [[ -z "$(alive "$@")" ]]
}

# Escala la señal para los PIDs que no hayan salido
escalate() {
  local left
  wait_pids "$INT_WAIT" "$@" && return 0
  left=$(alive "$@")
  log "  SIGTERM a: $(echo $left)"
  kill -TERM $left 2>/dev/null
  wait_pids "$TERM_WAIT" $left && return 0
  left=$(alive $left)
  log "  SIGKILL a: $(echo $left)"
  kill -KILL $left 2>/dev/null
}

sessions() {
  tmux list-sessions -F '#{session_name}' 2>/dev/null | grep "^${SESSION_PREFIX}"
}

# Detiene los paneles cuyo árbol de procesos coincide con la regex $2
stop_stage() {
  local name="$1" regex="$2" s pane pid kids pids=()
  log "Deteniendo: $name"
  for s in $(sessions); do
    while read -r pane pid; do
      [[ "$pane" == "${TMUX_PANE:-}" ]] && continue   # no interrumpirse a sí mismo
      kids=$(for c in $(pgrep -P "$pid"); do tree "$c"; done)
      [[ -z "$kids" ]] && continue
      if ps -o args= -p "$(echo $kids | tr ' ' ',')" | grep -Eq -- "$regex"; then
        tmux send-keys -t "$pane" C-c                 # igual que Ctrl+C manual
        pids+=($kids)
      fi
    done < <(tmux list-panes -s -t "$s" -F '#{pane_id} #{pane_pid}')
  done
  (( ${#pids[@]} )) && escalate "${pids[@]}"
}

# Pedir sudo desde el inicio para no bloquearse al final
sudo -v

# 1. Quien genera comandos
stop_stage "service calls"        "ros2 service call"
stop_stage "waypoint publisher"   "waypoint_publisher_node"
stop_stage "control"              "control_launch\.py"
stop_stage "velocity"             "velocity_node"

# 2. Puente CAN (después de control)
stop_stage "CAN"                  "sdv_can_node"

# 3. Percepción, localización y sensores
stop_stage "clustering"           "pointcloud_clustering"
stop_stage "localización"         "localization\.launch\.py"
stop_stage "sensores"             "lidar_imu\.launch\.py"
stop_stage "jtop"                 "jtop"

# 4. Huérfanos (de esta corrida o de anteriores). No incluye jtop
#    para no matar su servicio del sistema.
ORPHAN_REGEX='ros2 (launch|run|service call)|/opt/ros/humble/lib/|workspace/install/'
orphans=$(pgrep -u "$(id -u)" -f -- "$ORPHAN_REGEX" | grep -vx "$$")
if [[ -n "$orphans" ]]; then
  log "Procesos ROS restantes:"
  ps -o pid=,args= -p "$(echo $orphans | tr ' ' ',')" | cut -c1-150
  all=$(for p in $orphans; do tree "$p"; done | sort -u | grep -vx "$$")
  kill -INT $all 2>/dev/null
  escalate $all
fi

# 5. Limpiar el daemon de ROS 2
command -v ros2 >/dev/null || source /opt/ros/humble/setup.bash 2>/dev/null
command -v ros2 >/dev/null && timeout 10 ros2 daemon stop

# 6. Bajar CAN
log "Bajando $CAN_IF"
sudo ip link set down "$CAN_IF"

# 7. Quitar atajos y cerrar tmux (al final, por si se ejecuta desde un panel)
tmux unbind-key -n C-a 2>/dev/null
tmux unbind-key -n C-s 2>/dev/null
log "Listo. Cerrando tmux."
for s in $(sessions); do tmux kill-session -t "$s"; done
