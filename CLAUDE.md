# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

Infrastructure-as-code repository for managing a self-hosted Kubernetes/virtualization homelab with Proxmox, networking, and monitoring infrastructure.

## Running Ansible Playbooks

All playbooks are run from `ansible/` using the Makefile:

```bash
cd ansible
make <target>
# e.g.:
make compose_apps               # Deploy docker-compose apps on ops (Traefik, monitoring, pihole, etc.)
make dns_config                 # Configure DNS records via Ansible
make nas_config                 # NAS datasets, NFS exports, SMB shares, sanoid
make update_hosts               # apt upgrade + reboot of nas, pve and ops (see Host updates)
make ops                        # Ops-level tasks
make ops_backup                 # Nightly restic of ops's compose data (Home Assistant, Zigbee2MQTT) to truenas-backup
make router                     # ops as router (parallel mode; cutover: args="-e router_cutover=true")
```

To run any arbitrary playbook:
```bash
cd ansible
make run play=<playbook_name_without_extension>
```

The Makefile automatically sets `SOPS_AGE_KEY_FILE=~/.config/sops/age/keys.txt`.

## Terraform (DNS & Proxmox)

```bash
# DNS records (Cloudflare)
cd dns
terraform plan && terraform apply

# Proxmox VMs other than the Talos nodes (nas, win-11) and the CSI user/token
cd pve_tf
terraform plan && terraform apply
```

Terraform variables are stored encrypted as `terraform.tfvars.enc` / `auth.enc.yaml` (SOPS-encrypted). Decrypt before use:
```bash
export SOPS_AGE_KEY_FILE=~/.sops/age_key.txt
sops --decrypt dns/terraform.tfvars.enc > /tmp/terraform.tfvars   # never commit decrypted
```

## Kubernetes: the Talos cluster (talos_tf/, k8s-talos/)

The homelab runs one Kubernetes cluster, Talos Linux on Proxmox (control plane `talos-121`, workers `talos-131/132`, GPU worker `talos-133`). It replaced the former k3s/ArgoCD cluster in November 2026 (migration log: `logs/2026-11-19-k3s-to-talos-migration-plan.md` in the notes repo).

- **Provisioning**: Terraform, `talos_tf/` (VMs, machine config, bootstrap, Cilium, Flux; own state). Run it via `cd talos_tf && make tf-plan|tf-apply` (secrets from `auth.enc.yaml`, see `auth.example.yaml`). `make configs` writes `~/.talos/config` and `~/.kube/talos-config`.
- **GitOps**: Flux, bootstrapped by Terraform (`flux_bootstrap_git`). Change things by committing to `k8s-talos/`, never with `kubectl`. Use the `flux` CLI to inspect and reconcile (`flux get all -A`, `flux reconcile kustomization infrastructure --with-source`). Notes: `knowledge/flux.md` in the notes repo.
- **kubectl**: always `--kubeconfig ~/.kube/talos-config` (or `KUBECONFIG=~/.kube/talos-config`); `~/.kube/config` is the old k3s cluster, which no longer exists.

### Manifest layout

```
k8s-talos/
├── clusters/talos/          # Flux entrypoint: one Kustomization per layer and per app group
│   ├── infrastructure.yaml  # -> infrastructure/
│   ├── infrastructure-config.yaml
│   └── apps-<group>.yaml    # -> apps/<group>/ (mediaserver, cloud, ai, cloudflare)
├── infrastructure/          # Platform (Cilium config, gateway, cert-manager, Proxmox CSI, monitoring, Tuppr, NVIDIA…)
├── infrastructure-config/   # Resources that need the platform CRDs (ClusterIssuer, Tuppr upgrade CRs…)
└── apps/<group>/<app>/      # One folder per app, each with its own kustomization.yaml
```

Each group owns its `namespace.yaml` and lists its apps in `apps/<group>/kustomization.yaml`; each app `kustomization.yaml` sets `namespace:`. `apps/custos/` (custos, the music projects app; its release and restore steps are in the custos repo's README) keeps its data safe on purpose: the `custos` namespace and the Postgres PVC carry `kustomize.toolkit.fluxcd.io/prune: disabled` and the PVC uses the `proxmox-zfs-nvme-retain` class; bump its image tag in `apps/custos/custos/deployment.yaml` and `custos-calendar/cronjob.yaml` together. Helm apps use a `HelmRepository` + `HelmRelease` pair (see `k8s-talos/apps/cloud/nextcloud/helmrelease.yaml`). Services are ClusterIP; nothing uses `type: LoadBalancer` except the Gateway (`.202`), Prometheus (`.200`) and Minecraft (raw TCP, `.203`).

### Minecraft (apps/games/minecraft)

One server for the **active** world; every world lives on the NAS. Dataset `tank-fast/minecraft-worlds/<world>/` (`world/` + `server.env`, real names allowed there), sanoid snapshots, replicated to truenas-backup (`truenas_replications`). The active world is the SOPS Secret `minecraft-world` (`WORLD` only; encrypted so world names stay out of the public repo, commit messages never name them; never `envFrom` it into the server containers: the itzg image has its own `WORLD` variable). Per-world settings: `<world>/server.env` on the NAS, itzg variable names, `VERSION` required (`DIFFICULTY`, `MOTD`, `SEED`...; quote values with spaces). The Deployment env is the shared template; the seed copies `server.env` to `play/.server.env` and `creative/.server.env` at every start, and each server container starts through a wrapper (`. /data/.server.env`, then the pinned ports and, for creative, `MODE=creative`, then `exec /image/scripts/start`, the image's entrypoint). The seed refuses a world whose `server.env` has no `VERSION` (the image would otherwise upgrade it to the latest release). Nothing personal in the template: it is in the public repo. Everything goes through `scripts/minecraft.sh`: `on|off` (play, 25565), `creative on|off` (25566), `sync`, `backup`, `restore [copy]` (puts back an earlier copy of the active world: its latest backup `world/`, the one before `.world.next`, a kept `.restore-*`/`.before-restore-*` folder or a dataset snapshot `@<name>`; sets the copy aside before stopping the server, because the final copy on stop overwrites `world/`, keeps the replaced world in `<world>/.before-restore-<date>` and leaves `<world>/.restore-requested`, which makes the seed re-copy the world even though `.world` matches and save `creative/world` to `<world>/.creative-<date>` first), `worlds`, `config [world]` (edits a local copy of `server.env` in $EDITOR, refuses to save without `VERSION`, writes it back, offers a restart; not sudoedit: it refuses the user-writable world folders), `switch [world]`, `new <world> [version]` (writes `server.env` from a template), `delete [world]` (removes a non-active world's NAS folder after typing its name; its copies in the dataset snapshots and the replica expire with them, since all worlds share one dataset); `switch`/`new` stop the server, `sops --set` the Secret, commit only that file, push and reconcile `apps-games`. Both Deployments (`itzg/minecraft-server`, `-java25` variant: Minecraft 26.x needs Java 25, and every version the worlds use, 1.15.2 to 26.3, was tested on it on 2026-12-06; 2.5Gi each) are **on demand**: no `replicas` in git on purpose, so Flux leaves the script's `kubectl scale` alone (a fresh Deployment starts at 1). One RWO PVC `minecraft` (`play/`, `creative/`, `.world`); creative is pinned to the play pod's node by podAffinity, so it only runs while play does. Play pod (`scripts/world-sync.sh` from a configMapGenerator, run with the server image for bash/rsync/rcon-cli; NAS mounted read-write): init `seed` notices a switch through `.world` != `WORLD`, saves the old world to the NAS, then copies `WORLD` into `play/` with `rsync --bwlimit=10m` (no `level.dat` on the NAS = the server generates a new world; `creative/` is filled by creative's `sync` init); native sidecar `backup` copies `play/world` to the NAS hourly (save-off/flush/save-on) and once more on stop (it stops after the server; grace 300s). The copy is rsync into `<world>/.world.next` then a folder swap, so `<world>/world` is always whole. Creative's `sync` init (server image, `rsync --bwlimit=10m`: a full-speed copy on `kube-pool` stalls etcd, see NAS & Storage) replaces `creative/world` with `play/world` when `play/.sync-requested` exists (`minecraft.sh sync`) or creative has no world yet; one way by design, never copy creative back, creative is not backed up. Both Services share `192.168.100.203` (`lbipam.cilium.io/sharing-key`), `mc.enricoruggieri.com`. The old NTFS zvol `tank-fast/minecraft` (MultiMC instances) and its replica were deleted on 2026-12-09, after every world in it had been copied into the dataset.

### HTTPRoute pattern

There are no `Ingress` resources. Every app gets an `httproute.yaml` attached to the shared Gateway; TLS is terminated there with the wildcard certificate, so no per-app certificate or cert-manager annotation is needed:

```yaml
apiVersion: gateway.networking.k8s.io/v1
kind: HTTPRoute
metadata:
  name: <app>
  namespace: <namespace>
  annotations:                                  # dashboard tile, see "Dashboard"
    gethomepage.dev/enabled: "true"             # "false" when there is no web UI
    gethomepage.dev/name: <App>
    gethomepage.dev/description: <a few words>
    gethomepage.dev/group: <group>
    gethomepage.dev/icon: <app>.png
    gethomepage.dev/siteMonitor: https://<app>.enricoruggieri.com
    gethomepage.dev/external: "true"
spec:
  parentRefs:
  - name: main
    namespace: gateway
    sectionName: https
  hostnames:
  - <app>.enricoruggieri.com
  rules:
  - backendRefs:
    - name: <service>
      port: <port>
```

Long requests (uploads, websockets with long idle) need `rules[].timeouts.request` (Nextcloud and OnlyOffice use `3600s`). A new hostname also needs a CNAME to `ops.enricoruggieri.com` in `private_cname` of the encrypted `dns/terraform.tfvars.enc` (then `cd dns && make plan`/`make apply`), and an entry in `talos_hostnames` in `ansible/playbooks/compose_apps.yaml`, then `make compose_apps`, so Traefik passes it through.

### Dashboard (Homepage)

`https://home.enricoruggieri.com` (LAN only, no login) lists every web UI. Homepage runs on `ops` (compose stack `homepage`, templates in `ansible/playbooks/roles/compose_apps/templates/homepage/`) and builds the tiles from where each app is defined:

- **Cluster apps**: `gethomepage.dev/*` annotations on the HTTPRoute, live as soon as Flux applies them. `external: "true"` hides the pod status (Homepage's token cannot read pods). Leave out `siteMonitor` for apps that are normally scaled to 0 (ComfyUI).
- **Containers on ops**: `homepage.*` labels in the compose template, live after `make compose_apps` (it recreates that stack).
- **Anything else** (Proxmox, TrueNAS): `config/services.yaml.j2`, live after `make compose_apps`.

Groups and their order are the `layout` in `config/settings.yaml.j2`. Icons are names from [dashboard-icons](https://github.com/homarr-labs/dashboard-icons) or `mdi-*`. `scripts/check_dashboard.py` (needs PyYAML; also run by GitHub Actions on every push) fails when an entry is missing. Docker labels are read through `docker-socket-proxy`, which must never be published: the Docker API exposes the containers' environment.

Homepage reads the cluster with the ServiceAccount in `k8s-talos/infrastructure/homepage` (HTTPRoutes and Gateways only). After a cluster rebuild, copy the new `token` and `ca.crt` (base64, as is) of Secret `homepage/homepage-token` to `homepage_k8s_token` and `homepage_k8s_ca` in `ansible/inventories/group_vars/all/vars.sops.yaml`, then `make compose_apps`.

### Maintenance overview

`https://maintenance.enricoruggieri.com` (LAN only) shows every backup, snapshot, replica, copy, integrity check and update (what runs where, when, what it keeps, which alert reports a failure), the coverage of every dataset, cluster volume, VM and host, and the open findings. Tabs: Table, Timeline (Amsterdam time), Coverage. It is static: what is configured, not whether the last run worked.

- **Claude keeps it current; the owner never edits it.** Every change that adds, removes or changes a backup, snapshot, replica, sync, scrub, SMART test, update job, schedule, retention, alert, dataset, PVC, VM or app with data updates the register in the same branch, with the `maintenance-register` skill (`~/.claude/skills/maintenance-register`); so does fixing a finding, or noticing a new gap.
- The register is `docs/maintenance/activities.sops.yaml`, fully SOPS-encrypted because it lists the backup gaps (the repo is public). Edit it with `sops docs/maintenance/activities.sops.yaml`.
- `scripts/build_maintenance_page.py` (needs PyYAML, sops and the age key) checks it and writes the page into the SOPS Secret `k8s-talos/apps/cloud/maintenance/sops_secret.yaml`, re-encrypting only when the page changed; Flux publishes it on push (nginx serves the mounted Secret, no restart needed).
- When a backup job, schedule, retention, dataset or volume is added or changed, or a finding is fixed (remove it), update the register and rebuild the page in the same commit. Run `--check` before landing: it fails when the page is out of date or the register disagrees with the repo (CronJobs and their schedules, PVCs, `truenas_replications`, datasets and their snapshots, the schedules of the scrubs, SMART tests, ops-backup, the ops cron jobs and Renovate). GitHub Actions has no key, so it only runs `--check-encrypted` (both files must stay encrypted).
- Things configured outside the repo (vzdump in the Proxmox UI, Home Assistant's backup, unattended-upgrades, TrueNAS updates) carry a `reviewed` date: check them by hand when they change.

### NAS & Storage Management

**NAS hostname**: `nas.enricoruggieri.com` (a Linux VM on Proxmox, not TrueNAS; only `truenas-backup` is TrueNAS)

**All NAS datasets, NFS exports, and SMB shares are managed via Ansible** in `ansible/playbooks/nas_config.yaml`. This playbook:
- Manages ZFS datasets and pools
- Configures NFS exports with proper permissions and options
- Manages SMB shares for Windows clients
- Handles backups via Sanoid/Syncoid

**When modifying NAS configuration:**
1. Edit `ansible/playbooks/nas_config.yaml` to define datasets, pools, and export options
2. Run: `cd ansible && make nas_config`
3. Changes are idempotent — re-running applies only missing or changed items

**NAS Storage Layout:**
- `tank-data/`: Primary storage pool for media, app configs, and large datasets
  - `media/`: Movies, music, audiobooks, TV shows
  - `comfyui/`: ComfyUI outputs, inputs, and user data
  - Other app-specific datasets
- `tank-fast/`: Faster NVMe pool for latency-sensitive workloads
  - `ollama-models/`: ollama's models (`OLLAMA_MODELS=/models`, NFS), 150G refquota, no snapshots, not replicated
  - `jellyfin-transcodes/`: Jellyfin's transcode segments (NFS at `/config/cache/transcodes`), disposable: 20G refquota, no snapshots, not replicated. Keeps transcoding off `kube-pool` and the node disks
- `fast-pool1/`: Legacy fast storage (being phased out)

**Block storage in Kubernetes**: Proxmox CSI on the `kubedata` ZFS pool (`kube-pool`), StorageClasses `proxmox-zfs-nvme` (default) and `proxmox-zfs-kubedata-ext4`; WaitForFirstConsumer, volume expansion allowed. `kube-pool` is one consumer SATA SSD (860 EVO): keep sustained bulk writes (transcodes, model pulls, big copies) off it. ZFS's dirty-data limit is shared by every pool on the host, so a write burst there also stalls the Talos node disks on `vmimages`; etcd then takes seconds per fsync and the leader-elected controllers (and kube-state-metrics) restart. Alerts: `EtcdSlowFsync` (cluster, `k8s-talos/monitoring-config/prometheusrule-storage-stall.yaml`) and `KubePoolWriteBurst` (ops, `rules/kube-pool.yml`, matches the disk by serial).

**NFS Mount Pattern in Kubernetes:**
NFS volumes are mounted directly as inline volumes in Deployment specs (no PV/PVC abstraction):
```yaml
volumes:
  - name: app-data
    nfs:
      server: nas.enricoruggieri.com
      path: /tank-data/app-name/subfolder
      readOnly: false  # omit if false
```

All NFS datasets are exported with:
- `rw=@192.168.100.0/24`: Read-write to the homelab subnet
- `no_root_squash`: Allow containers running as root to write (required for many k8s apps)
- `nohide, no_subtree_check`: Standard k8s-friendly options

**NAS maintenance and alerts:** the `nas_maintenance` role (in `nas_config.yaml`) installs a monthly `zpool scrub` cron (tank-data on the 1st, tank-fast on the 2nd, 01:00) and a 5-minute ZFS metrics exporter for the node_exporter textfile collector. Physical-disk SMART lives on `pve_node3` (`make pve_monitoring`: smartd with a self-test schedule, smartctl_exporter, Telegram hook), because the NAS VM only sees virtual disks. Alert rules are in `roles/compose_apps/files/monitor-stack/prometheus/rules/nas-storage.yml`; Prometheus and Alertmanager (Telegram) run on ops (`make compose_apps`). Datasets accept `quota` / `refquota` in `zfs_datasets` (`media/torrents` has `refquota: 150G`, no snapshots).

**truenas-backup (TrueNAS SCALE 25.10, single pool `backup-pool-2`) is managed by `make truenas_config`** (`ansible/playbooks/truenas_backup_config.yaml`, role `truenas_config`, desired state in `ansible/inventories/group_vars/truenas/vars.yaml`). Always dry-run first: `make truenas_config args="--check --diff"`. Play 1 runs on the controller and uses the middleware's JSON-RPC websocket API (`wss://.../api/current`) through `playbooks/library/truenas_api.py` + `playbooks/module_utils/truenas_ws.py` (standard library only, no pip dependency), logging in with the API key `ansible-homelab` (user `admin`) from `group_vars/truenas/vars.sops.yaml`; no root or sudo on the box. Play 2 copies the monitoring files (node_exporter, `smart-metrics.py`, `nas-storage-metrics.sh`) over SSH as `eruggieri`. Managed: time zone (Europe/Amsterdam), SSH settings, service flags, user/group `eruggieri`, system dataset, datasets (create only), NFS exports (all `192.168.100.0/24`), SMB (only for the Time Machine share `timemachine` of the MacBook, `tasks/smb.yml`; the password in `vars.sops.yaml` is sent only when the user is created), scrub, SMART LONG tests (cron jobs since 25.10, `midclt call disk.smart_test`), monitoring cron + POSTINIT script, keychain, PULL replications from the NAS, Telegram alert service. Not managed: pools/disks and the ZFS feature upgrade, version upgrades, passwords, the API key, replica target datasets. Things on the box that are not in vars are reported as unmanaged, never deleted. TrueNAS rate-limits logins (~20/min): one module call is one login, so sections are batched; do not loop over `truenas_api`. Integer fields must be built inside one Jinja expression (leaf templates arrive as strings). The REST API (`/api/v2.0`) is deprecated and gone in TrueNAS 27; do not add REST calls.

**Logs (Loki + Alloy).** Loki runs on ops in the monitor-stack compose (`make compose_apps`), single binary, config `templates/monitor-stack/loki/loki.yaml.j2`, 7 days retention. Its data is the NAS dataset `tank-fast/loki` (10G refquota, no snapshots, not replicated), NFS-mounted at `/mnt/loki` because ops boots from a 29 GB eMMC; Loki uses `/mnt/loki/data`, which only exists on the NAS, with `create_host_path: false`, so a missing mount stops Loki instead of filling the eMMC. The mount is ordered before docker but not required by it: ops (DNS, router) boots without the NAS. Push API on `192.168.100.78:3100` (LAN only, no UI, no Traefik route). Senders: the `alloy` container on ops (containers through its own read-only `alloy-docker-proxy`, the host journal, `/var/log/ansible/*.log`; labels `host=ops`, `source=docker|journal|ansible`) and the cluster (`k8s-talos/infrastructure/logging`: Alloy DaemonSet `source=kubernetes` with `namespace/pod/container/node/app`, and `alloy-events` `source=events`; all with `cluster=talos`). Every Ansible run on ops logs to `/var/log/ansible/<playbook>.log` (the Makefile sets `ANSIBLE_LOG_PATH` only where that directory exists, so laptop runs log nothing; the update-hosts cron sets it itself). Grafana on ops: datasource `Loki` (uid `loki`), dashboard "Logs" (`grafana/logs-dashboard.json.j2`). Ruler rules in `templates/monitor-stack/loki/rules.yml.j2` (`AnsibleRunFailed`: a PLAY RECAP with failed/unreachable > 0; `LogsMissingFromNode`/`LogsMissingFromOps`: nothing for 1 h) go to the stack's Alertmanager; the dataset's quota is covered by `ZfsDatasetNearQuota`.

**ops backup (`make ops_backup`, role `ops_backup`).** ops is bare metal (no vzdump), so its compose data, `/opt/docker/compose` (Home Assistant, Zigbee2MQTT with the Zigbee network key, Mosquitto, Traefik certs, Tailscale state, ~325 MB), is backed up nightly by restic 0.18.0 (pinned upstream binary, `/usr/local/bin/restic`; Ubuntu's package is too old) to the truenas-backup dataset `ops` (NFS automount `/mnt/backup-ops`, repo `/mnt/backup-ops/restic`). systemd timer `ops-backup.timer` 06:15, script `/usr/local/bin/ops-backup`, password `ops_backup_restic_password` in `group_vars/all/vars.sops.yaml`; retention 7 daily / 4 weekly / 6 monthly, `restic check` on Sundays. The live HA database is excluded: Home Assistant's own nightly backup (~04:50, encrypted, 6 kept in `homeassistant/config/backups/`) has a consistent copy, and restic carries those tars. Its encryption key is in HA (Settings > System > Backups) and in the password manager. Metrics in `/var/lib/node_exporter/ops_backup.prom`; alerts `OpsBackupFailed` / `OpsBackupStale` (36 h) in `monitor-stack/prometheus/rules/backups.yml`. Restore on ops (after `make ops` on a rebuilt host): `make ops_backup`, then as root `export RESTIC_REPOSITORY=/mnt/backup-ops/restic RESTIC_PASSWORD_FILE=/root/.config/ops-backup/restic-password`, `restic snapshots`, stop the stack (`docker compose -f /opt/docker/compose/ha/docker-compose.yml down`), `restic restore latest --target / --include /opt/docker/compose/ha`, then `make compose_apps`. To restore only Home Assistant elsewhere: onboarding "Restore from backup" with one of the tars and the key.

**To add a new NFS dataset:**
1. Add entry to `zfs_datasets` in `nas_config.yaml` with `nfs: enabled: true`
2. Specify NFS options (use `ollama-models` or `comfyui-output` as templates)
3. Run `make nas_config`
4. Update the k8s deployment to mount the new dataset

### Networking

- **Cilium**: CNI with kube-proxy replacement and L2 LB-IPAM (pool `192.168.100.200-219`)
- **Gateway API**: Cilium native Gateway `gateway/main` on `192.168.100.202`, reached only through Traefik on `ops` (TLS passthrough by SNI + PROXY protocol v2); direct connections are rejected. Pod CIDR `10.244.0.0/16` (what apps see as the proxy address, e.g. Nextcloud `trusted_proxies`)
- **cert-manager**: Let's Encrypt wildcard certificate for `*.enricoruggieri.com` via DNS01 (Cloudflare). ClusterIssuer: `letsencrypt-cloudflare`
- **Cloudflared**: Cloudflare tunnel (`apps/cloudflare/cloudflared`) for external access; its only public hostname is `nextcloud.enricoruggieri.com` -> `http://nextcloud.cloud.svc.cluster.local:8080`, configured in the Cloudflare dashboard (not Terraform)
- **DNS**: `enricoruggieri.com` managed via Cloudflare; internal records in Terraform (`dns/`); Pi-hole for local resolution
- **Router**: `ops` is the lab gateway (replacing the Ubiquiti at `192.168.100.1`), role `ansible/playbooks/roles/router`, `make router`. LAN `enp2s0` (`.78` plus the gateway address `.1`), WAN `enp1s0f0` into the home router (double NAT). nftables in its own tables (`inet router`, `ip router_nat`; never `flush ruleset`, Docker owns the iptables-nft tables) plus accept rules in Docker's `DOCKER-USER` chain (`router-docker-user.service`); dnsmasq is DHCP only (`port=0`, range `.180-.199`, reservations in `router_dhcp_reservations`), DNS stays on Pi-hole. Default is parallel mode (Ubiquiti still routing); cutover with `make router args="-e router_cutover=true"`. netplan applies are protected by a rollback timer (`netplan-rollback`)
- **WiFi**: one access point, a Cudy AP3000 (hardware v1, MAC `d4:0d:ab:a8:b3:22`, PoE from the switch) at `192.168.100.2` (`ap.enricoruggieri.com`, admin page HTTPS). It only bridges WiFi onto the 100 network: its DHCP server is off, DHCP comes from ops. Static IP set on the device (no reservation). Runs Cudy's stock firmware (OpenWrt-based), configured by hand in its web UI, not in code; firmware updates by hand from cudy.com (AP3000 1.0). Official OpenWrt (`cudy_ap3000-v1`, via Cudy's transitional image) plus an Ansible role is possible later. A factory reset (hold reset 10 s) puts it back at `192.168.10.254`. Checked by Gatus (`wifi ap`, ping) and listed on the dashboard (Infrastructure)

### Mail, calendar and contacts

- **Mail**: Purelymail (one paid account), DNS in `dns/mail.tf`, one entry per mail domain: `enricoruggieri.com` (`info@`, the owner's mailbox; the only MX since 2026-12-22) and `mail.custos.enricoruggieri.com` (`noreply@`, custos's sign-in mails, Secret `custos-smtp`). DMARC is Purelymail's `p=reject`: anything else that sends as `@enricoruggieri.com` must be in the SPF or DKIM-signed first.
- **Calendar and contacts**: Nextcloud, CalDAV/CardDAV at `https://nextcloud.enricoruggieri.com/remote.php/dav` (user `admin`), with the Calendar and Contacts web apps installed by the start hook in `k8s-talos/apps/cloud/nextcloud/helmrelease.yaml`. Webcal subscriptions refresh hourly.
- **Nextcloud's own mail** (invitations, reminders, shares) goes out through Purelymail as `info@`; the `smtp-*` keys are in Secret `nextcloud-admin-credentials`, and the pod does not start without them.
- **custos-calendar** writes the Nextcloud calendar "Music Projects" over CalDAV as the Nextcloud user `custos` (admin's calendar shared with it, writable; settings in the secret `custos-calendar`, custos D234).
- Migration status: `logs/2026-12-08-google-to-purelymail-nextcloud-plan.md` in the notes repo.

### Secret Management

Flux decrypts SOPS natively, so secrets are plain `v1/Secret` manifests encrypted with SOPS (`sops_secret.yaml` in the app folder). There is no `SopsSecret` CRD (sops-secrets-operator is not installed).

## SOPS + Age Key Management

### Age Key Location
The age private key is stored at: **`~/.sops/age_key.txt`** (user's home directory, not in repo).

### How Flux decrypts

- Flux kustomize-controller decrypts with `decryption.provider: sops` on the Flux `Kustomization`, using the Secret `sops-age` in `flux-system` (created by Terraform, `talos_tf/flux.tf`, from `sops_age_key`).
- A new Flux `Kustomization` that contains encrypted files must set `spec.decryption` (`provider: sops`, `secretRef.name: sops-age`), as `k8s-talos/clusters/talos/infrastructure.yaml` does. Without it, the encrypted Secret is applied as-is and the app breaks.
- The `.sops.yaml` rule for `k8s-talos/` sets `encrypted_regex: ^(data|stringData)$`, so only the values are encrypted.

### Encrypting secrets

1. Create a plaintext `Secret` at `k8s-talos/apps/<group>/<app>/sops_secret.yaml` (or `k8s-talos/infrastructure/<app>/`), using `stringData`, not base64 `data`:
```yaml
apiVersion: v1
kind: Secret
metadata:
  name: {secret-name}
  namespace: {namespace}
stringData:
  key1: plaintext-value-1
```
2. Encrypt and verify:
```bash
export SOPS_AGE_KEY_FILE=~/.sops/age_key.txt
sops --encrypt --in-place k8s-talos/apps/<group>/<app>/sops_secret.yaml
sops --decrypt k8s-talos/apps/<group>/<app>/sops_secret.yaml
```
3. Add the file to the app's `kustomization.yaml` and commit. Flux decrypts and applies it.

## Host updates

A cron job on `ops` (Sunday 03:00, `ansible/playbooks/cronjob.yaml`) runs `ansible/playbooks/update_hosts.yaml`: apt dist-upgrade plus automatic reboot when needed, in dependency order: nas -> pve_node3 -> ops (last, detached reboot). `nas_config.yaml` is re-applied after the NAS reboots (and after pve reboots), because the NFS exports are lost on every NAS reboot. A failed run sends a Telegram message (`notify_failure.yaml`). Talos nodes have no apt and are not in the Ansible inventory; they are upgraded by Tuppr (see below).

### Upgrading the Talos cluster (Talos and Kubernetes versions)

Tuppr (`k8s-talos/infrastructure/tuppr`, namespace `system-upgrade`) rolls Talos and Kubernetes one node at a time (cordon, drain, upgrade, reboot, health check). Upgrades are triggered by git, not by cron:

1. Check the target is supported: Talos release notes, and the Kubernetes version must be supported by the target Talos. If both change, upgrade Kubernetes first (Tuppr rejects the Talos upgrade otherwise).
2. Edit the version in `k8s-talos/infrastructure-config/tuppr/upgrades.yaml` (`TalosUpgrade.spec.talos.version` and/or `KubernetesUpgrade.spec.kubernetes.version`, with the `v` prefix).
3. Edit the same value in `talos_tf/variables.tf` (`talos_version`, `kubernetes_version`, no `v` for Kubernetes) so a rebuilt cluster matches. Do **not** run `tf-apply` to upgrade running nodes; Terraform only needs to be applied for new/rebuilt nodes.
4. Commit and push. Flux applies the CR and Tuppr starts. Follow it with `flux reconcile kustomization infrastructure-config --with-source`, `kubectl --kubeconfig ~/.kube/talos-config get talosupgrade,kubernetesupgrade` and `talosctl --talosconfig ~/.talos/config version`.

The installer image and schematic (qemu-guest-agent extension) are taken from each node's current install image, so extensions are preserved. If the schematic itself changes (new extension), change it in `talos_tf/image.tf` and use the `factory-url`/`schematic` annotations described in the Tuppr docs. The GPU node has its own schematic (NVIDIA LTS driver + container toolkit, `talos_image_factory_schematic.gpu`); a schematic change on a running node needs `talosctl upgrade --image <new installer>`, a config apply alone does not reinstall extensions. The Talos API access Tuppr needs (`kubernetesTalosAPIAccess`, namespace `system-upgrade`) is part of the machine config in `talos_tf/talos.tf`; it is enabled on the control plane only (Talos rejects it on workers) and reaches the node only after a `make tf-apply`. On a fresh cluster the Tuppr HelmRelease fails until that feature exists (the chart creates a `talos.dev` ServiceAccount); once the apply is done, `flux reconcile hr tuppr -n system-upgrade --force`. Do not upgrade while the pve host update (Sunday 03:00) is running.

Changing a node's CPU or memory (`nodes` in `talos_tf/variables.tf`) reboots the VM: drain it first, apply with `-target` one node at a time, then uncordon.

### Application updates (Renovate)

Renovate (`renovate.json`, run by `.github/workflows/renovate.yaml` at 01:30 UTC Monday-Saturday, or by hand with `gh workflow run renovate.yaml` / `-f dryRun=true`) updates image tags and Helm chart versions in `k8s-talos/`, the images in the compose templates (`ansible/playbooks/roles/compose_apps/templates/*/docker-compose.yml.j2`, through a regex manager because the Jinja tags break YAML parsing), the Terraform providers and the workflow's own actions. There are no PRs: each update is a short-lived `renovate/*` branch that Renovate merges straight into `main` (`automergeType: branch`), one commit per update (Immich server + ML grouped). Renovate stops a run after its second automerge, so each run lands about 2 updates; a backlog drains over several nights, and the Dependency Dashboard issue is only refreshed by a run that ends without automerging. GitHub often starts the scheduled run hours late (seen 09:00-10:00 UTC), so updates can land during the day.

- Patch and minor updates merge automatically. Majors, Meilisearch minors and minors of 0.x Terraform providers wait for a tick in the "Renovate: Dependency Dashboard" GitHub issue; ticked updates merge on the next run. Database majors (postgres, immich postgres, valkey, meilisearch) are disabled. Flux itself (`clusters/talos/flux-system`) is excluded: Terraform owns it. Talos/Kubernetes versions (Tuppr) are not managed by Renovate.
- k8s updates are live as soon as Flux reconciles. Compose updates only land on ops with the next `make compose_apps`; Terraform provider bumps only change `provider.tf`/`.terraform.lock.hcl`, nothing is applied.
- Renovate pushes to `main` nightly: `git pull --rebase` before pushing.
- Rollback: `git revert <renovate commit>`, push, `flux reconcile kustomization <name> --with-source`. To freeze an app, add a `packageRules` entry with `enabled: false` (or `allowedVersions`) in `renovate.json`.
- Always pin real version tags (no `latest`/`stable`): Renovate cannot tell when a floating tag changes. Variant tags that are not versions (e.g. `yanwk/comfyui-boot:cu130-slim-v2`) are disabled in `renovate.json`.
- Token: repo secret `RENOVATE_TOKEN`, a fine-grained PAT on this repo only (Contents, Issues, Workflows: read/write). `platformCommit: enabled`: commits go through the GitHub API as the token owner (`enrico-laboratory`); they show as Unverified (GitHub signs API commits only for GitHub Apps), accepted. ghcr.io lookups use the job's `GITHUB_TOKEN` (anonymous ones get rate-limited).
- Validate config changes: `npx --yes --package renovate -- renovate-config-validator --strict renovate.json`.

## Infrastructure

- **Proxmox**: single node `pve_node3` at `192.168.100.23`. Weekly vzdump job (Sun 01:00, storage `truenas-backup-vms`, keep 2) configured in the Proxmox UI (Datacenter > Backup), not in code: snapshot mode, Talos VMs excluded (rebuilt by Terraform, data in the restic jobs). Do not switch it back to stop mode: it shuts every node down without a drain
- **Talos**: control plane `talos-121`, workers `talos-131`, `talos-132`, GPU worker `talos-133` (`192.168.100.133`, RTX 3060 `0000:0c:00.0` passed through; the GTX 970 at `0000:0b:00.0` is unused)
- **Reverse proxy**: Traefik container on `ops` (`192.168.100.78`) — label discovery for Docker services, TLS passthrough (SNI) to the Talos Gateway at `192.168.100.202:443`
- **TrueNAS backup**: `truenas-backup.enricoruggieri.com` (TrueNAS SCALE 25.10, `make truenas_config`) — use for NFS backup mounts or rclone targets (restic repos for nextcloud, karakeep, arr-postgres, immich, the `*-pvc-backup` jobs on `k8s-pvc`; Proxmox vzdump on `pve-vms-backup`)

## Rules

- **Never use `kubectl` to create resources** — let Flux manage everything from `k8s-talos/`. Only use kubectl for testing/debugging, never for persistent state changes.
- **SOPS Encryption**: Always use `sops --encrypt --in-place`; never manually encrypt or bypass this workflow. The regex comes from `.sops.yaml`. Details in "SOPS + Age Key Management".
- Every time a new application is added in Kubernetes, update the "Talos Cluster" section of README.md.
- **Keep the dashboard current**: every time a web UI is added, removed, renamed or moved, update its dashboard entry in the same commit: annotations on the HTTPRoute, `homepage.*` labels for containers on ops, `homepage/config/services.yaml.j2` for everything else. An endpoint without a web UI gets `gethomepage.dev/enabled: "false"`. Run `scripts/check_dashboard.py` before landing.
