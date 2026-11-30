#!/usr/bin/env bash
# Overwrite a Minecraft world's creative copy with its play (survival) copy. One way only.
#
#   scripts/minecraft-sync.sh <world>     e.g. scripts/minecraft-sync.sh world1
#
# How: write a flag file in the play folder of the world's PVC and restart the pod. Both servers save
# and stop, the "sync" init container (k8s-talos/apps/games/minecraft/base/deployment.yaml) replaces
# creative/world with a copy of play/world, then both servers start again (~1-2 min).
# Players on either server of that world are disconnected; other worlds are not touched.
set -euo pipefail

world="${1:-}"
if [[ -z "$world" ]]; then
  echo "usage: $0 <world>   (e.g. world1)" >&2
  exit 2
fi

export KUBECONFIG="${KUBECONFIG:-$HOME/.kube/talos-config}"
ns=games
deploy="minecraft-$world"

kubectl -n "$ns" get deploy "$deploy" >/dev/null

read -r -p "Overwrite the CREATIVE world of $world with its play world (both servers restart)? [y/N] " answer
[[ "$answer" == [yY] ]] || { echo "aborted"; exit 1; }

# /data in the play container is the PVC's play/ folder.
kubectl -n "$ns" exec "deploy/$deploy" -c play -- touch /data/.sync-requested
kubectl -n "$ns" rollout restart "deploy/$deploy"
kubectl -n "$ns" rollout status "deploy/$deploy" --timeout=10m

pod="$(kubectl -n "$ns" get pod -l "app=minecraft,world=$world" -o jsonpath='{.items[0].metadata.name}')"
echo "--- sync log ($pod)"
kubectl -n "$ns" logs "$pod" -c sync
