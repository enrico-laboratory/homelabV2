#!/usr/bin/env python3
"""Check that every web UI in the homelab has an entry on the dashboard (Homepage).

Rules, per source:
- HTTPRoutes (k8s-talos/): gethomepage.dev/enabled is set; when "true", so are name,
  description, group and icon. The hostnames match talos_hostnames in compose_apps.yaml.
- ops (Ansible): every Traefik host has a homepage.href label on a container.
- Every group used by a tile is in the layout of Homepage's settings.yaml.

Needs PyYAML. Exit code 1 and one line per problem when something is missing.
"""
import re
import sys
from pathlib import Path
from urllib.parse import urlparse

import yaml

ROOT = Path(__file__).resolve().parent.parent
TEMPLATES = ROOT / "ansible/playbooks/roles/compose_apps/templates"
PLAYBOOK = ROOT / "ansible/playbooks/compose_apps.yaml"
DOMAIN = "enricoruggieri.com"
DASHBOARD = f"home.{DOMAIN}"
PREFIX = "gethomepage.dev/"
REQUIRED = ("name", "description", "group", "icon")


def http_routes():
    for path in sorted((ROOT / "k8s-talos").rglob("*.yaml")):
        text = path.read_text()
        if "kind: HTTPRoute" not in text:
            continue
        for doc in yaml.safe_load_all(text):
            if doc and doc.get("kind") == "HTTPRoute" and doc["spec"].get("hostnames"):
                yield path.relative_to(ROOT), doc


def playbook_var(name):
    for play in yaml.safe_load(PLAYBOOK.read_text()):
        for task in play["tasks"]:
            if name in task.get("vars", {}):
                return task["vars"][name]
    sys.exit(f"{name} not found in {PLAYBOOK}")


def container_labels():
    """Yield (file, labels) for each run of consecutive homepage.* labels.

    The templates are Jinja, so they are read as text and not as YAML.
    """
    for path in sorted(TEMPLATES.glob("*/docker-compose.yml.j2")):
        labels = {}
        for line in [*path.read_text().splitlines(), ""]:
            match = re.match(r"\s*- [\"']?homepage\.([\w.]+)=(.*?)[\"']?\s*$", line)
            if match:
                labels[match[1]] = match[2]
            elif labels:
                yield path.relative_to(ROOT), labels
                labels = {}


def main():
    problems = []
    groups = []  # (where, group)

    route_hosts = set()
    for path, doc in http_routes():
        route_hosts.update(doc["spec"]["hostnames"])
        notes = doc["metadata"].get("annotations") or {}
        enabled = notes.get(PREFIX + "enabled")
        if enabled not in ("true", "false"):
            problems.append(f'{path}: {PREFIX}enabled must be "true" or "false"')
        elif enabled == "true":
            for key in REQUIRED:
                if not notes.get(PREFIX + key):
                    problems.append(f"{path}: {PREFIX}{key} is missing")
            groups.append((path, notes.get(PREFIX + "group")))

    proxied = set(playbook_var("talos_hostnames"))
    for host in sorted(route_hosts - proxied):
        problems.append(f"{host}: has an HTTPRoute but is not in talos_hostnames ({PLAYBOOK.name})")
    for host in sorted(proxied - route_hosts):
        problems.append(f"{host}: is in talos_hostnames ({PLAYBOOK.name}) but has no HTTPRoute")

    labelled = set()
    for path, labels in container_labels():
        for key in (*REQUIRED, "href"):
            if not labels.get(key):
                problems.append(f"{path}: homepage.{key} is missing on {labels.get('name', 'a container')}")
        labelled.add(urlparse(labels.get("href", "")).hostname)
        groups.append((path, labels.get("group")))

    ops_hosts = {f"{s['name']}.{DOMAIN}" for s in playbook_var("host_services")}
    for path in TEMPLATES.glob("*/docker-compose.yml.j2"):
        for rule in re.findall(r"\.rule=(.*)", path.read_text()):
            ops_hosts.update(re.findall(r"`([^`]+)`", rule))
    for host in sorted(ops_hosts - labelled - {DASHBOARD}):
        problems.append(f"{host}: served by Traefik on ops but no container has its homepage.href label")

    config = TEMPLATES / "homepage/config"
    for group in yaml.safe_load((config / "services.yaml.j2").read_text()):
        groups.extend((f"{config.relative_to(ROOT)}/services.yaml.j2", name) for name in group)
    layout = yaml.safe_load((config / "settings.yaml.j2").read_text())["layout"]
    known = {name for item in layout for name in item}
    for path, group in groups:
        if group and group not in known:
            problems.append(f"{path}: group '{group}' is not in the layout of settings.yaml.j2")

    for problem in problems:
        print(problem)
    if problems:
        sys.exit(1)
    print(f"dashboard ok: {len(route_hosts)} cluster hosts, {len(ops_hosts)} ops hosts")


if __name__ == "__main__":
    main()
