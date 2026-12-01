#!/usr/bin/env bash
# Overwrite a Minecraft world's creative copy with its play (survival) copy. One way only.
#
#   scripts/minecraft-sync.sh <world>     e.g. scripts/minecraft-sync.sh world1
#
# How: the play server keeps running but stops writing (save-off + save-all flush), a flag file is written
# in its folder, and the creative server is (re)started: its "sync" init container
# (k8s-talos/apps/games/minecraft/base/deployment-creative.yaml) replaces creative/world with a copy of
# play/world. Then saving is turned back on and creative is left as it was before (on or off).
# Players on creative are disconnected; play players stay connected.
set -euo pipefail

world="${1:-}"
if [[ -z "$world" ]]; then
  echo "usage: $0 <world>   (e.g. world1)" >&2
  exit 2
fi

export KUBECONFIG="${KUBECONFIG:-$HOME/.kube/talos-config}"
ns=games
play="minecraft-$world"
creative="minecraft-creative-$world"
selector="app=minecraft-creative,world=$world"

kubectl -n "$ns" get deploy "$play" "$creative" >/dev/null

read -r -p "Overwrite the CREATIVE world of $world with its play world? [y/N] " answer
[[ "$answer" == [yY] ]] || { echo "aborted"; exit 1; }

was="$(kubectl -n "$ns" get deploy "$creative" -o jsonpath='{.spec.replicas}')"

rcon() { kubectl -n "$ns" exec "deploy/$play" -c play -- rcon-cli "$@"; }
trap 'rcon save-on >/dev/null || echo "WARNING: save-on failed, run: kubectl -n $ns exec deploy/$play -c play -- rcon-cli save-on" >&2' EXIT

rcon save-off
rcon "save-all flush"
# /data in the play container is the PVC's play/ folder.
kubectl -n "$ns" exec "deploy/$play" -c play -- touch /data/.sync-requested

kubectl -n "$ns" scale "deploy/$creative" --replicas=0
kubectl -n "$ns" wait --for=delete pod -l "$selector" --timeout=3m
kubectl -n "$ns" scale "deploy/$creative" --replicas=1
# the copy is done once the pod is past its init container; readiness also waits for the server
kubectl -n "$ns" rollout status "deploy/$creative" --timeout=10m

pod="$(kubectl -n "$ns" get pod -l "$selector" -o jsonpath='{.items[0].metadata.name}')"
echo "--- sync log ($pod)"
kubectl -n "$ns" logs "$pod" -c sync

if [[ "$was" == "0" ]]; then
  echo "creative was off before the sync: turning it off again"
  kubectl -n "$ns" scale "deploy/$creative" --replicas=0
fi
