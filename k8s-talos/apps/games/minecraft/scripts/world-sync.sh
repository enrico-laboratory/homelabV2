#!/bin/bash
# Shared by the play pod's "seed" init container and its "backup" sidecar (itzg/minecraft-server image:
# bash + rsync + rcon-cli). Mounts: /data = PVC root (play/, creative/, .world), /worlds = NAS dataset
# tank-fast/minecraft-worlds (read-write). Env WORLD comes from the Secret minecraft-world.
#
#   world-sync.sh seed    init: copy the world's settings (<world>/server.env, must set VERSION) into play/
#                         and creative/ as .server.env, read by the server containers at every start; if
#                         the PVC holds another world (or none), save that one to the NAS, then copy $WORLD
#                         from the NAS into play/ and creative/ (no level.dat = new world, generated);
#                         <world>/.restore-requested (minecraft.sh restore) forces that copy for the same
#                         world, after saving creative/world to <world>/.creative-<date>
#   world-sync.sh loop    sidecar: copy play/world to the NAS every BACKUP_INTERVAL seconds, and once more
#                         on SIGTERM (a native sidecar is stopped after the server, which saves on SIGTERM)
#   world-sync.sh now     one copy now, with save-off/save-on (scripts/minecraft.sh backup)
set -euo pipefail

log() { echo "$(date '+%F %T') $*"; }

# Copy a world folder to /worlds/<name>/world. rsync goes into .world.next (the previous copy, so only
# changed files are written), then the folders are swapped: /worlds/<name>/world is always a whole world.
to_nas() {
  local src="$1" name="$2" dst="/worlds/$2"
  if [[ ! -f "$src/level.dat" ]]; then log "skip: no level.dat in $src"; return 0; fi
  mkdir -p "$dst"
  # an interrupted swap leaves .world.prev and no world: put it back first
  if [[ ! -d "$dst/world" && -d "$dst/.world.prev" ]]; then mv "$dst/.world.prev" "$dst/world"; fi
  rm -rf "$dst/.world.prev"
  rsync -a --delete --exclude session.lock "$src/" "$dst/.world.next/"
  if [[ -d "$dst/world" ]]; then mv "$dst/world" "$dst/.world.prev"; fi
  mv "$dst/.world.next" "$dst/world"
  if [[ -d "$dst/.world.prev" ]]; then mv "$dst/.world.prev" "$dst/.world.next"; fi
  log "saved $src -> $dst/world ($(du -sh --apparent-size "$dst/world" | cut -f1))"
}

rcon() { rcon-cli --config /data/play/.rcon-cli.yaml "$@"; }

# Copy while the server runs: stop autosave, flush, copy, autosave back on.
live_copy() {
  if ! rcon list >/dev/null 2>&1; then log "server not reachable over rcon, no copy"; return 0; fi
  rcon save-off >/dev/null
  local rc=0
  { rcon "save-all flush" >/dev/null && to_nas /data/play/world "$WORLD"; } || rc=$?
  rcon save-on >/dev/null || log "WARNING: save-on failed"
  if [[ "$rc" != 0 ]]; then log "copy failed ($rc)"; fi
  return 0
}

case "${1:-}" in
  seed)
    : "${WORLD:?}"
    settings="/worlds/$WORLD/server.env"
    # Without VERSION the image would take the latest Minecraft and upgrade the world for good: refuse.
    if ! grep -qE '^VERSION=.+' "$settings" 2>/dev/null; then
      log "ERROR: $settings is missing or has no VERSION= line (scripts/minecraft.sh config $WORLD)"
      exit 1
    fi
    mkdir -p /data/play /data/creative
    for d in play creative; do install -m 0644 -o 1000 -g 1000 "$settings" "/data/$d/.server.env"; done
    log "settings of $WORLD: $(grep -cvE '^[[:space:]]*(#|$)' "$settings") lines ($(grep -E '^VERSION=' "$settings"))"
    current="$(cat /data/.world 2>/dev/null || true)"
    restore="/worlds/$WORLD/.restore-requested" # left by scripts/minecraft.sh restore
    if [[ -f "$restore" ]]; then
      log "restore requested: replacing the PVC copy of $WORLD with its NAS world"
      # creative/ is about to be emptied and is never backed up: keep it on the NAS
      if [[ -f /data/creative/world/level.dat ]]; then
        kept="/worlds/$WORLD/.creative-$(date +%F-%H%M)"
        rsync -a --exclude session.lock /data/creative/world/ "$kept/"
        log "creative world saved to $kept"
      fi
      # never save the PVC copy over the world just restored
      if [[ "$current" == "$WORLD" ]]; then current=""; fi
    elif [[ "$current" == "$WORLD" ]]; then
      log "world $WORLD already on the PVC"; exit 0
    fi
    if [[ -n "$current" ]]; then
      log "PVC holds $current, switching to $WORLD: saving $current first"
      to_nas /data/play/world "$current"
    fi
    rm -rf /data/play/world /data/creative/world
    if [[ -f "/worlds/$WORLD/world/level.dat" ]]; then
      log "copying $WORLD from the NAS"
      # 10 MB/s: the PVC is on kube-pool, and a full-speed burst there stalls etcd on the same host
      # (ZFS throttles every pool). creative/ is filled by its own sync init when creative starts.
      rsync -a --bwlimit=10m --exclude session.lock "/worlds/$WORLD/world/" /data/play/world/
    else
      log "no world on the NAS for $WORLD: the server generates a new one"
    fi
    chown -R 1000:1000 /data/play /data/creative
    echo "$WORLD" > /data/.world
    rm -f "$restore"
    log "seed done"
    ;;
  loop)
    : "${WORLD:?}"
    interval="${BACKUP_INTERVAL:-3600}"
    stop=0
    trap 'stop=1' TERM
    log "backup of $WORLD every ${interval}s and on stop"
    while [[ "$stop" == 0 ]]; do
      sleep "$interval" & wait $! || true
      [[ "$stop" == 0 ]] && live_copy
    done
    # SIGTERM: the server container has already exited and saved the world
    log "stopping: final copy"
    to_nas /data/play/world "$WORLD"
    ;;
  now)
    : "${WORLD:?}"
    live_copy
    ;;
  *)
    echo "usage: $0 seed|loop|now" >&2; exit 2 ;;
esac
