#!/usr/bin/env python3
"""Build the maintenance overview page from the register.

Reads docs/maintenance/activities.sops.yaml (sops --decrypt), checks it, and writes the page served
at maintenance.enricoruggieri.com into the SOPS Secret k8s-talos/apps/cloud/maintenance/sops_secret.yaml
(encrypted: the register lists the backup gaps and the repo is public; Flux decrypts and publishes it
on push). The Secret is re-encrypted only when the page changes. Template: scripts/maintenance_template.html.
The page converts every time to Europe/Amsterdam in the browser, so the output does not depend on the
build date. Needs sops and the age key (SOPS_AGE_KEY_FILE, default ~/.sops/age_key.txt).

Checks on the register: required fields and allowed values, cron syntax and time zones, names used
in `data` are activities, a `reviewed` date on every activity configured outside this repo.

Checks against the repo (the register must follow these sources):
  - every CronJob in k8s-talos/, with the same schedule and time zone
  - every PersistentVolumeClaim in k8s-talos/ has a volume entry in `data`
  - every truenas_replications entry, with the same schedule
  - every dataset in nas_config.yaml, and its snapshots on/off matches the Snapshot column
  - the schedules of the scrubs, the SMART tests, ops-backup, the cron jobs on ops and Renovate

  --check            do not write; exit 1 if there is a problem or the page is not up to date
  --check-encrypted  only check that the register and the Secret are SOPS-encrypted (no key needed;
                     run by GitHub Actions, which cannot decrypt)

Needs PyYAML. One line per problem, exit code 1.
"""
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml

ROOT = Path(__file__).resolve().parent.parent
REGISTER = ROOT / "docs/maintenance/activities.sops.yaml"
OUTPUT = ROOT / "k8s-talos/apps/cloud/maintenance/sops_secret.yaml"
SECRET = {"apiVersion": "v1", "kind": "Secret", "metadata": {"name": "maintenance-html", "namespace": "cloud"}}
TEMPLATE = Path(__file__).resolve().parent / "maintenance_template.html"
PLACEHOLDER = "/*__REGISTER__*/null"

TYPES = ("restic", "snapshot", "replica", "vm-backup", "sync", "integrity", "update")
KINDS = ("dataset", "volume", "vm", "host")
REASONS = ("disposable", "rebuildable", "covered elsewhere", "not applicable", "not decided")
ACTIVITY_FIELDS = ("name", "type", "runs_on", "source", "target", "schedule", "retention", "alerts", "defined_in")
ACTIVITY_KEYS = set(ACTIVITY_FIELDS) | {"note", "reviewed"}
DATA_KEYS = {"name", "kind", "snapshot", "replica", "backup", "note"}
SCHEDULE_KEYS = {"cron", "tz", "text", "trigger"}
CRON_FIELD = re.compile(r"^(\*|\d+(-\d+)?)(/\d+)?(,(\*|\d+(-\d+)?)(/\d+)?)*$")
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
DOW = {"sun": 0, "mon": 1, "tue": 2, "wed": 3, "thu": 4, "fri": 5, "sat": 6}


def in_repo(defined_in):
    """True when defined_in starts with a path of this repo."""
    first = str(defined_in).split()[0].rstrip(",")
    return (ROOT / first).exists()


def check_register(reg):
    problems = []
    acts = reg.get("activities") or []
    names = set()
    for i, a in enumerate(acts):
        where = f"activities[{i}] {a.get('name', '?')}"
        for f in ACTIVITY_FIELDS:
            if f not in a or a[f] in (None, ""):
                problems.append(f"{where}: missing {f}")
        for k in sorted(set(a) - ACTIVITY_KEYS, key=str):
            problems.append(f"{where}: unknown key {k!r} (quote values that contain a comma)")
        for k in sorted(set(a.get("schedule") or {}) - SCHEDULE_KEYS, key=str):
            problems.append(f"{where}: unknown schedule key {k!r}")
        if a.get("name") in names:
            problems.append(f"{where}: duplicate name")
        names.add(a.get("name"))
        if a.get("type") not in TYPES:
            problems.append(f"{where}: type {a.get('type')!r} is not one of {', '.join(TYPES)}")
        if not isinstance(a.get("alerts"), list):
            problems.append(f"{where}: alerts must be a list ([] for none)")
        if a.get("defined_in") and not in_repo(a["defined_in"]) and not DATE.match(str(a.get("reviewed", ""))):
            problems.append(f"{where}: configured outside the repo ({a['defined_in']}): needs reviewed: YYYY-MM-DD")
        s = a.get("schedule") or {}
        if "cron" in s:
            fields = str(s["cron"]).split()
            if len(fields) != 5 or not all(CRON_FIELD.match(x) for x in fields):
                problems.append(f"{where}: cron {s['cron']!r} is not 5 cron fields")
            try:
                ZoneInfo(str(s.get("tz")))
            except (ZoneInfoNotFoundError, ValueError):
                problems.append(f"{where}: unknown time zone {s.get('tz')!r}")
        elif not s.get("trigger"):
            problems.append(f"{where}: schedule needs cron + tz, or trigger")

    for i, d in enumerate(reg.get("data") or []):
        where = f"data[{i}] {d.get('name', '?')}"
        for k in sorted(set(d) - DATA_KEYS, key=str):
            problems.append(f"{where}: unknown key {k!r} (quote values that contain a comma)")
        if d.get("kind") not in KINDS:
            problems.append(f"{where}: kind {d.get('kind')!r} is not one of {', '.join(KINDS)}")
        for col in ("snapshot", "replica", "backup"):
            v = d.get(col)
            if isinstance(v, list) and v:
                for n in v:
                    if n not in names:
                        problems.append(f"{where}: {col} names an unknown activity {n!r}")
            elif not (isinstance(v, dict) and v.get("none") in REASONS):
                problems.append(f"{where}: {col} must list activities or be {{none: <{' | '.join(REASONS)}>}}")

    for i, f in enumerate(reg.get("findings") or []):
        if not (isinstance(f, dict) and DATE.match(str(f.get("date", ""))) and f.get("text")):
            problems.append(f"findings[{i}]: needs date: YYYY-MM-DD and text")
    return problems


def load_all(path):
    try:
        return [d for d in yaml.safe_load_all(path.read_text()) if isinstance(d, dict)]
    except yaml.YAMLError:
        return []


def read(rel):
    return yaml.safe_load((ROOT / rel).read_text())


def namespace_of(path, doc):
    """metadata.namespace, else the namespace of the nearest kustomization.yaml above the file."""
    ns = (doc.get("metadata") or {}).get("namespace")
    for parent in path.parents:
        if ns or parent == ROOT:
            break
        k = parent / "kustomization.yaml"
        if k.exists():
            ns = (yaml.safe_load(k.read_text()) or {}).get("namespace")
    return ns


def cron_of(task_cron):
    """ansible.builtin.cron arguments -> 5-field cron."""
    return " ".join(str(task_cron.get(k, "*")) for k in ("minute", "hour", "day", "month", "weekday"))


def smartd_crons(schedule):
    """smartd -s regex like (S/../.././02|L/../01/./04) -> {"S": "0 2 * * *", "L": "0 4 1 * *"}."""
    out = {}
    for part in schedule.strip("()").split("|"):
        t, _mm, dd, d, hh = part.split("/")
        out[t] = f"0 {int(hh)} {'*' if '.' in dd else int(dd)} * {'*' if '.' in d else int(d)}"
    return out


def check_sources(reg):
    problems = []
    acts = {a.get("name"): a for a in reg.get("activities") or []}
    data = {d.get("name"): d for d in reg.get("data") or []}

    def expect(name, cron, tz, source):
        a = acts.get(name)
        if not a:
            problems.append(f"{source}: no activity {name!r} in the register")
            return
        s = a.get("schedule") or {}
        if (s.get("cron"), s.get("tz")) != (cron, tz):
            problems.append(f"{name}: register says {s.get('cron')!r} {s.get('tz')}, {source} says {cron!r} {tz}")

    # CronJobs and PVCs in the cluster manifests
    cronjobs, pvcs = set(), set()
    for path in sorted((ROOT / "k8s-talos").rglob("*.yaml")):
        for doc in load_all(path):
            rel = path.relative_to(ROOT)
            if doc.get("kind") == "CronJob":
                spec = doc.get("spec") or {}
                cronjobs.add(doc["metadata"]["name"])
                expect(doc["metadata"]["name"], spec.get("schedule"), spec.get("timeZone") or "UTC", f"CronJob in {rel}")
            elif doc.get("kind") == "PersistentVolumeClaim":
                pvc = f"{namespace_of(path, doc)}/{doc['metadata']['name']}"
                pvcs.add(pvc)
                if data.get(pvc, {}).get("kind") != "volume":
                    problems.append(f"volume {pvc} ({rel}) has no volume entry in data")
    for name, a in acts.items():
        if str(a.get("runs_on", "")).startswith("talos") and "cron" in (a.get("schedule") or {}) and name not in cronjobs:
            problems.append(f"{name}: runs on talos with a cron schedule, but there is no such CronJob in k8s-talos/")

    # TrueNAS: replications, scrub, SMART tests
    tn = read("ansible/inventories/group_vars/truenas/vars.yaml")
    tn_src = "ansible/inventories/group_vars/truenas/vars.yaml"
    for r in tn.get("truenas_replications", []):
        dow = ",".join(str(DOW[d.strip()]) for d in str(r["dow"]).split(","))
        expect(f"replica-{r['target']}", f"{int(r['minute'])} {int(r['hour'])} * * {dow}", "Europe/Amsterdam", f"{tn_src} (replication of {r['source']})")
        if acts.get(f"replica-{r['target']}", {}).get("source") != f"nas {r['source']}":
            problems.append(f"replica-{r['target']}: source must be 'nas {r['source']}'")
    sc = tn["truenas_scrub"]["schedule"]
    expect("scrub-backup-pool-2", f"{sc['minute']} {sc['hour']} {sc['dom']} {sc['month']} {sc['dow']}", "Europe/Amsterdam", f"{tn_src} (truenas_scrub)")
    smart = {f"{t['schedule']['minute']} {t['schedule']['hour']} {t['schedule'].get('dom', '*')} {t['schedule'].get('month', '*')} {t['schedule'].get('dow', '*')}"
             for t in tn.get("truenas_smart_long_tests", [])}
    if smart and len(smart) == 1:
        expect("smart-long-truenas", smart.pop(), "Europe/Amsterdam", f"{tn_src} (truenas_smart_long_tests)")
    elif smart:
        problems.append("truenas_smart_long_tests has several schedules: give each one its own activity and extend this check")

    # NAS: datasets and their snapshots, scrubs
    play = read("ansible/playbooks/nas_config.yaml")[0]["vars"]
    datasets = {}
    for d in play["zfs_datasets"]:
        datasets[f"{d['pool']}/{d['name']}"] = (d.get("snapshot") or {}).get("enabled", True)
    for ds, snap in sorted(datasets.items()):
        entry = data.get(ds)
        if not entry or entry.get("kind") != "dataset":
            problems.append(f"dataset {ds} (nas_config.yaml) is not in data")
        elif snap != (isinstance(entry.get("snapshot"), list) and "sanoid" in entry["snapshot"]):
            problems.append(f"dataset {ds}: snapshots are {'on' if snap else 'off'} in nas_config.yaml, the Snapshot column says otherwise")
    for name, d in data.items():
        if d.get("kind") == "dataset" and name not in datasets:
            problems.append(f"data entry {name} is not a dataset in nas_config.yaml")
    tmpl = next(t for t in play["zfs_templates"] if t["name"] == "default")
    if f"{tmpl.get('daily', 30)} daily" not in str(acts.get("sanoid", {}).get("retention")):
        problems.append(f"sanoid: retention must mention {tmpl.get('daily', 30)} daily (zfs_templates in nas_config.yaml)")
    for task in read("ansible/playbooks/roles/nas_maintenance/tasks/main.yml"):
        if "zfs scrub" in str((task.get("ansible.builtin.cron") or {}).get("name", "")):
            for item in task["loop"]:
                c = dict(task["ansible.builtin.cron"], day=item["day"])
                expect(f"scrub-{item['pool']}", cron_of(c), "Europe/Amsterdam", "roles/nas_maintenance (scrub cron)")

    # Proxmox SMART (smartd)
    pve = read("ansible/playbooks/pve_monitoring.yaml")[0]["vars"]
    sm = smartd_crons(pve["smartd_schedule"])
    expect("smart-short-pve", sm["S"], "Europe/Amsterdam", "pve_monitoring.yaml (smartd_schedule)")
    expect("smart-long-pve", sm["L"], "Europe/Amsterdam", "pve_monitoring.yaml (smartd_schedule)")

    # ops: restic timer and the cron jobs (the ops clock is UTC)
    hh, mm = str(read("ansible/playbooks/roles/ops_backup/defaults/main.yml")["ops_backup_time"]).split(":")
    expect("ops-backup", f"{int(mm)} {int(hh)} * * *", "Europe/Amsterdam", "roles/ops_backup (ops_backup_time)")
    for task in read("ansible/playbooks/cronjob.yaml")[0]["tasks"]:
        c = task.get("cron") or {}
        name = {
            "Update hosts": "host-updates",
            "Update website": "website-update",
            "Clean up Docker images": "docker-cleanup",
        }.get(c.get("name"))
        if c.get("name") and not c.get("env") and not name:
            problems.append(f"cronjob.yaml: cron job {c['name']!r} is not mapped to an activity (extend check_sources)")
        if name:
            expect(name, cron_of(c), "UTC", f"cronjob.yaml ({c['name']})")

    # Renovate workflow ("on" is parsed as True by YAML 1.1)
    wf = read(".github/workflows/renovate.yaml")
    crons = [s["cron"] for s in (wf.get("on") or wf.get(True))["schedule"]]
    if len(crons) == 1:
        expect("renovate", crons[0], "UTC", ".github/workflows/renovate.yaml")
    else:
        problems.append("renovate.yaml has several schedules: extend the renovate activity")
    return problems


def render(reg):
    payload = json.dumps(reg, ensure_ascii=False, sort_keys=True, default=str).replace("</", "<\\/")
    template = TEMPLATE.read_text()
    if template.count(PLACEHOLDER) != 1:
        sys.exit(f"{TEMPLATE}: placeholder {PLACEHOLDER} must appear exactly once")
    return template.replace(PLACEHOLDER, payload)


def sops(*args):
    env = dict(os.environ)
    env.setdefault("SOPS_AGE_KEY_FILE", str(Path.home() / ".sops/age_key.txt"))
    r = subprocess.run(["sops", *args], cwd=ROOT, env=env, capture_output=True, text=True)
    if r.returncode:
        sys.exit(f"sops {' '.join(args)} failed: {r.stderr.strip()}")
    return r.stdout


def encrypted(path):
    """True when the file carries SOPS metadata and no top-level plaintext value."""
    if not path.exists():
        return False
    doc = yaml.safe_load(path.read_text()) or {}
    return isinstance(doc.get("sops"), dict) and "ENC[" in path.read_text()


def published_page():
    if not OUTPUT.exists():
        return None
    doc = yaml.safe_load(sops("--decrypt", str(OUTPUT.relative_to(ROOT))))
    return (doc.get("stringData") or {}).get("index.html")


def write_secret(page):
    """Write the Secret in plain text, then encrypt it in place; never leave the plain file behind."""
    doc = dict(SECRET, type="Opaque", stringData={"index.html": page})
    OUTPUT.write_text("# Generated by scripts/build_maintenance_page.py from docs/maintenance/activities.sops.yaml\n"
                      + yaml.safe_dump(doc, sort_keys=False, width=1 << 20))
    try:
        sops("--encrypt", "--in-place", str(OUTPUT.relative_to(ROOT)))
    finally:
        if not encrypted(OUTPUT):
            OUTPUT.unlink()
            sys.exit(f"{OUTPUT} was not encrypted and has been removed")


def main():
    if "--check-encrypted" in sys.argv[1:]:
        bad = [str(p.relative_to(ROOT)) for p in (REGISTER, OUTPUT) if not encrypted(p)]
        for p in bad:
            print(f"{p} is missing or not SOPS-encrypted")
        return 1 if bad else 0
    check_only = "--check" in sys.argv[1:]
    reg = yaml.safe_load(sops("--decrypt", str(REGISTER.relative_to(ROOT))))
    problems = check_register(reg)
    if not problems:
        problems = check_sources(reg)
    if not problems:
        page = render(reg)
        current = published_page()
        if check_only and current != page:
            problems.append(f"{OUTPUT.relative_to(ROOT)} is out of date: run scripts/build_maintenance_page.py")
    for p in problems:
        print(p)
    if problems:
        return 1
    if not check_only:
        if current == page:
            print(f"{OUTPUT.relative_to(ROOT)} is up to date")
        else:
            write_secret(page)
            print(f"wrote {OUTPUT.relative_to(ROOT)} (encrypted)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
