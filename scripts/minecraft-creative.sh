#!/usr/bin/env bash
# Turn a Minecraft world's creative server on or off. The play (survival) server is always on; creative
# runs on demand to save memory (2.5Gi per server on 14Gi workers).
#
#   scripts/minecraft-creative.sh <world> on|off|status     e.g. scripts/minecraft-creative.sh world1 on
#
# The creative Deployment has no `replicas` in git (k8s-talos/apps/games/minecraft/base/deployment-creative.yaml),
# so Flux leaves the replica count alone and this scale is the only switch.
set -euo pipefail

world="${1:-}"
action="${2:-status}"
if [[ -z "$world" || ! "$action" =~ ^(on|off|status)$ ]]; then
  echo "usage: $0 <world> on|off|status   (e.g. world1 on)" >&2
  exit 2
fi

export KUBECONFIG="${KUBECONFIG:-$HOME/.kube/talos-config}"
ns=games
deploy="minecraft-creative-$world"

kubectl -n "$ns" get deploy "$deploy" >/dev/null

case "$action" in
  on)
    kubectl -n "$ns" scale "deploy/$deploy" --replicas=1
    # first start may download the server jar: allow time
    kubectl -n "$ns" rollout status "deploy/$deploy" --timeout=10m
    echo "creative $world is up on port 25566"
    ;;
  off)
    # the server saves the world on SIGTERM (terminationGracePeriodSeconds: 60)
    kubectl -n "$ns" scale "deploy/$deploy" --replicas=0
    kubectl -n "$ns" wait --for=delete pod -l "app=minecraft-creative,world=$world" --timeout=3m
    echo "creative $world is off"
    ;;
  status)
    kubectl -n "$ns" get deploy "$deploy" -o jsonpath='{.metadata.name}: {.status.readyReplicas}/{.spec.replicas} ready{"\n"}'
    ;;
esac
