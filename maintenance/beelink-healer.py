#!/usr/bin/env python3
"""
Beelink Health Scanner & Auto-Healer
Safely monitors external drives, mergerfs pool, Docker bind mounts, disk space,
USB power management, and core Docker containers, applying idempotent hotfixes
with strict safety guardrails (never deletes, moves, or formats any files).
"""

import argparse
import fcntl
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

LOG_PATH = Path("/var/log/beelink-healer.log")
STATE_DIR = Path("/var/lib/beelink-healer")
STATUS_PATH = STATE_DIR / "status.json"
STATE_PATH = STATE_DIR / "state.json"
LOCK_PATH = Path("/run/beelink-healer.lock")
JELLYFIN_ENV_PATH = Path("/home/YOUR_USER/media-stack/requests.env")

MERGERFS_TARGET = "/mnt/storage"
MERGERFS_OPTS = (
    "rw,allow_other,cache.files=off,dropcacheonclose=true,"
    "category.create=mfs,moveonenospc=true,minfreespace=20G,fsname=mergerfs"
)

BRANCHES = [
    {"name": "DATA", "mount": "/mnt/data", "uuid": "DATA-DRIVE-UUID", "kind": "uuid", "optional": True},
    {"name": "BACKUP", "mount": "/mnt/backup", "uuid": "BACKUP-DRIVE-UUID", "kind": "uuid", "optional": True},
    {"name": "SSD", "mount": "/mnt/ssd", "uuid": "SSD-DRIVE-UUID", "kind": "uuid", "optional": False},
    {"name": "NVMEPOOL", "mount": "/mnt/nvme-pool", "image": "/srv/nvme-pool.img", "kind": "loop", "optional": False},
]

MEDIA_CONTAINERS = [
    {"name": "jellyfin", "host_path": "/mnt/storage/media", "container_path": "/media"},
    {"name": "qbittorrent", "host_path": "/mnt/storage/media", "container_path": "/media"},
    {"name": "archive-requests", "host_path": "/mnt/storage/media", "container_path": "/media"},
    {"name": "nextcloud_app", "host_path": "/mnt/storage", "container_path": "/data"},
]

CORE_CONTAINERS = [
    "jellyfin",
    "homeassistant",
    "nextcloud_app",
    "nextcloud_db",
    "matter-server",
    "qbittorrent",
    "archive-requests",
    "voice-gate",
    "pihole",
    "tailscale-home",
    "ollama",
    "ai-brain-hindsight",
    "ai-brain-vault-mcp",
]

CONTAINER_COOLDOWN_SEC = 600      # 10 min between restarts per container
CONTAINER_MAX_PER_HOUR = 3        # hard cap: max 3 restarts/hour per container
REMOUNT_COOLDOWN_SEC = 300        # 5 min between mergerfs remounts
REFRESH_COOLDOWN_SEC = 300        # 5 min between Jellyfin library refreshes


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def log(msg: str) -> None:
    line = f"[{now_iso()}] {msg}"
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass
    print(line, flush=True)


def run(cmd: list[str], timeout: int = 30) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def load_state() -> dict:
    try:
        if STATE_PATH.exists():
            return json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except Exception:
        pass
    return {"restarts": {}, "last_remount": 0, "last_jf_refresh": 0}


def save_state(state: dict) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
    tmp.replace(STATE_PATH)


def can_restart_container(state: dict, name: str, now_ts: float) -> tuple[bool, str]:
    hist = [t for t in state.get("restarts", {}).get(name, []) if now_ts - t < 3600]
    state.setdefault("restarts", {})[name] = hist
    if len(hist) >= CONTAINER_MAX_PER_HOUR:
        return False, f"hourly restart cap ({CONTAINER_MAX_PER_HOUR}/hr) reached"
    if hist and (now_ts - hist[-1]) < CONTAINER_COOLDOWN_SEC:
        rem = int(CONTAINER_COOLDOWN_SEC - (now_ts - hist[-1]))
        return False, f"cooldown active ({rem}s remaining)"
    return True, "ok"


def record_restart(state: dict, name: str, now_ts: float) -> None:
    hist = [t for t in state.get("restarts", {}).get(name, []) if now_ts - t < 3600]
    hist.append(now_ts)
    state.setdefault("restarts", {})[name] = hist


def is_mountpoint(path: str) -> bool:
    return run(["mountpoint", "-q", path]).returncode == 0


def get_mount_info(path: str) -> tuple[str, str]:
    r = run(["findmnt", "-n", "-o", "FSTYPE,OPTIONS", path])
    if r.returncode != 0 or not r.stdout.strip():
        return "", ""
    parts = r.stdout.strip().split(None, 1)
    return parts[0], (parts[1] if len(parts) > 1 else "")


def check_usb_power(actions: list[str], dry_run: bool) -> dict:
    info = {"autosuspend": None, "fixed_ports": []}
    ap = Path("/sys/module/usbcore/parameters/autosuspend")
    if ap.exists():
        info["autosuspend"] = ap.read_text().strip()
        if info["autosuspend"] != "-1" and not dry_run:
            try:
                ap.write_text("-1")
                info["autosuspend"] = "-1"
                actions.append("set usbcore.autosuspend=-1")
            except OSError:
                pass

    usb_root = Path("/sys/bus/usb/devices")
    if usb_root.exists():
        for dev in usb_root.iterdir():
            vid_p = dev / "idVendor"
            pid_p = dev / "idProduct"
            ctrl_p = dev / "power" / "control"
            if not ctrl_p.exists():
                continue
            is_target = dev.name in ("usb1", "usb2")
            if not is_target and vid_p.exists() and pid_p.exists():
                vp = f"{vid_p.read_text().strip()}:{pid_p.read_text().strip()}"
                if vp in ("152d:8561", "04e8:61f5"):
                    is_target = True
            if is_target:
                cur = ctrl_p.read_text().strip()
                if cur != "on":
                    if not dry_run:
                        try:
                            ctrl_p.write_text("on")
                            info["fixed_ports"].append(dev.name)
                            actions.append(f"set USB {dev.name} power/control=on")
                        except OSError:
                            pass
                    else:
                        info["fixed_ports"].append(f"{dev.name}(dry-run)")
    return info


def check_drives(actions: list[str], warnings: list[str], dry_run: bool) -> tuple[list[dict], list[str], bool]:
    results = []
    mounted_branches = []
    branch_changed = False

    for b in BRANCHES:
        entry = {
            "name": b["name"],
            "mount": b["mount"],
            "present": False,
            "mounted": False,
            "readonly": False,
            "optional": b["optional"],
        }
        if b["kind"] == "uuid":
            r = run(["blkid", "-U", b["uuid"]])
            entry["present"] = (r.returncode == 0 and bool(r.stdout.strip()))
            if entry["present"]:
                entry["device"] = r.stdout.strip()
        else:
            entry["present"] = Path(b["image"]).exists()
            if entry["present"]:
                entry["device"] = b["image"]

        entry["mounted"] = is_mountpoint(b["mount"])
        if entry["present"] and not entry["mounted"]:
            if dry_run:
                actions.append(f"[dry-run] would mount {b['mount']}")
            else:
                mr = run(["mount", b["mount"]], timeout=45)
                if mr.returncode == 0 and is_mountpoint(b["mount"]):
                    entry["mounted"] = True
                    branch_changed = True
                    actions.append(f"mounted {b['name']} at {b['mount']}")
                    log(f"HEALED: mounted {b['name']} at {b['mount']}")
                else:
                    warnings.append(f"failed to mount {b['mount']}: {mr.stderr.strip()}")
                    log(f"WARN: failed to mount {b['mount']}: {mr.stderr.strip()}")

        if entry["mounted"]:
            fstype, opts = get_mount_info(b["mount"])
            entry["fstype"] = fstype
            opt_list = opts.split(",") if opts else []
            if "ro" in opt_list:
                entry["readonly"] = True
                warnings.append(f"{b['mount']} is mounted read-only")
            mounted_branches.append(b["mount"])
        elif not entry["present"]:
            warnings.append(f"drive {b['name']} ({b['mount']}) is physically disconnected")

        results.append(entry)

    return results, mounted_branches, branch_changed


def check_mergerfs(
    mounted_branches: list[str],
    state: dict,
    actions: list[str],
    warnings: list[str],
    dry_run: bool,
    now_ts: float,
) -> tuple[dict, bool]:
    fstype, _ = get_mount_info(MERGERFS_TARGET)
    is_mfs = fstype == "fuse.mergerfs"
    pool_recovered = False
    ctrl_file = f"{MERGERFS_TARGET}/.mergerfs"
    desired = ":".join(mounted_branches)
    current_src = ""

    if not mounted_branches:
        warnings.append("no storage branches mounted; cannot mount /mnt/storage")
        return {"mounted": False, "branches": [], "desired_branches": []}, False

    if not is_mfs:
        if now_ts - state.get("last_remount", 0) < REMOUNT_COOLDOWN_SEC:
            warnings.append("/mnt/storage not mounted (remount cooldown active)")
        elif dry_run:
            actions.append(f"[dry-run] would mount mergerfs ({desired}) at {MERGERFS_TARGET}")
        else:
            r = run(["mergerfs", desired, MERGERFS_TARGET, "-o", MERGERFS_OPTS], timeout=30)
            state["last_remount"] = now_ts
            if r.returncode == 0:
                is_mfs = True
                pool_recovered = True
                actions.append(f"mounted mergerfs at {MERGERFS_TARGET} with branches {desired}")
                log(f"HEALED: mounted mergerfs at {MERGERFS_TARGET} ({desired})")
            else:
                warnings.append(f"mergerfs mount failed: {r.stderr.strip()}")
                log(f"ERROR: mergerfs mount failed: {r.stderr.strip()}")

    if is_mfs:
        try:
            current_src = os.getxattr(ctrl_file, "user.mergerfs.srcmounts").decode("utf-8").strip()
        except OSError:
            current_src = ""

        cur_list = [p for p in current_src.split(":") if p]
        if cur_list != mounted_branches:
            if dry_run:
                actions.append(f"[dry-run] would update mergerfs branches {current_src} -> {desired}")
            else:
                updated = False
                last_err = None
                for attr in ("user.mergerfs.branches", "user.mergerfs.srcmounts"):
                    try:
                        os.setxattr(ctrl_file, attr, desired.encode("utf-8"))
                        current_src = desired
                        pool_recovered = True
                        updated = True
                        actions.append(f"updated mergerfs branches live via {attr} -> {desired}")
                        log(f"HEALED: updated mergerfs {attr} live -> {desired}")
                        break
                    except OSError as e:
                        last_err = e
                if not updated:
                    log(f"WARN: live mergerfs xattr update failed ({last_err}); falling back to clean remount")
                    if now_ts - state.get("last_remount", 0) < REMOUNT_COOLDOWN_SEC:
                        warnings.append(f"mergerfs branch update failed ({last_err}) and remount cooldown active")
                    else:
                        run(["umount", "-l", MERGERFS_TARGET], timeout=15)
                        r = run(["mergerfs", desired, MERGERFS_TARGET, "-o", MERGERFS_OPTS], timeout=30)
                        state["last_remount"] = now_ts
                        if r.returncode == 0:
                            current_src = desired
                            pool_recovered = True
                            actions.append(f"remounted mergerfs at {MERGERFS_TARGET} with branches {desired}")
                            log(f"HEALED: remounted mergerfs at {MERGERFS_TARGET} ({desired})")
                        else:
                            warnings.append(f"mergerfs remount failed: {r.stderr.strip()}")
                            log(f"ERROR: mergerfs remount failed: {r.stderr.strip()}")

    return {
        "mounted": is_mfs,
        "branches": [p for p in current_src.split(":") if p] if current_src else [],
        "desired_branches": mounted_branches,
    }, pool_recovered


def check_media_visibility(
    state: dict,
    actions: list[str],
    warnings: list[str],
    dry_run: bool,
    now_ts: float,
) -> tuple[dict, bool]:
    report = {"host_counts": {}, "containers": {}}
    jf_restarted = False

    if not is_mountpoint(MERGERFS_TARGET):
        return report, False

    for sub in ("Movies", "Shows", "Music", "Downloads"):
        p = Path(MERGERFS_TARGET) / "media" / sub
        if p.is_dir():
            try:
                report["host_counts"][sub] = len(list(p.iterdir()))
            except OSError:
                report["host_counts"][sub] = -1

    for mc in MEDIA_CONTAINERS:
        cname = mc["name"]
        hp = mc["host_path"]
        cp = mc["container_path"]
        if not Path(hp).exists():
            continue
        host_dev = str(os.stat(hp).st_dev)
        ps = run(["docker", "inspect", "-f", "{{.State.Running}}", cname])
        if ps.returncode != 0 or ps.stdout.strip() != "true":
            report["containers"][cname] = {"running": False, "bind_ok": False}
            continue
        cr = run(["docker", "exec", cname, "stat", "-c", "%d", cp], timeout=15)
        c_dev = cr.stdout.strip() if cr.returncode == 0 else ""
        bind_ok = (c_dev == host_dev)
        cinfo = {"running": True, "host_dev": host_dev, "container_dev": c_dev, "bind_ok": bind_ok}

        if cname == "jellyfin" and bind_ok:
            for sub in ("Movies", "Shows"):
                cnt_r = run(["docker", "exec", cname, "sh", "-c", f"ls -1 {cp}/{sub} 2>/dev/null | wc -l"], timeout=15)
                if cnt_r.returncode == 0 and cnt_r.stdout.strip().isdigit():
                    cinfo[f"{sub.lower()}_count"] = int(cnt_r.stdout.strip())

        if not bind_ok:
            ok, reason = can_restart_container(state, cname, now_ts)
            if not ok:
                warnings.append(f"{cname} stale bind mount ({c_dev} != {host_dev}); restart skipped: {reason}")
            elif dry_run:
                actions.append(f"[dry-run] would restart {cname} for stale bind mount ({c_dev} != {host_dev})")
            else:
                rr = run(["docker", "restart", cname], timeout=60)
                record_restart(state, cname, now_ts)
                if rr.returncode == 0:
                    actions.append(f"restarted {cname} to fix stale bind mount ({c_dev} -> {host_dev})")
                    log(f"HEALED: restarted {cname} (stale bind mount {c_dev} != {host_dev})")
                    if cname == "jellyfin":
                        jf_restarted = True
                    # Re-check after restart
                    time.sleep(2)
                    cr2 = run(["docker", "exec", cname, "stat", "-c", "%d", cp], timeout=15)
                    cinfo["container_dev_after"] = cr2.stdout.strip() if cr2.returncode == 0 else ""
                    cinfo["bind_ok"] = (cinfo["container_dev_after"] == host_dev)
                else:
                    warnings.append(f"failed to restart {cname}: {rr.stderr.strip()}")
        report["containers"][cname] = cinfo

    return report, jf_restarted


def check_core_containers(
    state: dict,
    actions: list[str],
    warnings: list[str],
    dry_run: bool,
    now_ts: float,
) -> dict:
    out = {}
    for cname in CORE_CONTAINERS:
        r = run([
            "docker", "inspect", "-f",
            "{{.State.Status}}|{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}|{{.State.ExitCode}}",
            cname,
        ])
        if r.returncode != 0:
            out[cname] = {"status": "missing"}
            continue
        status, health, exit_code = (r.stdout.strip().split("|") + ["", "", ""])[:3]
        out[cname] = {"status": status, "health": health}
        needs_restart = (status in ("exited", "dead")) or (status == "running" and health == "unhealthy")
        if needs_restart:
            ok, reason = can_restart_container(state, cname, now_ts)
            if not ok:
                warnings.append(f"container {cname} is {status}/{health}; restart skipped: {reason}")
            elif dry_run:
                actions.append(f"[dry-run] would restart unhealthy/stopped container {cname} ({status}/{health})")
            else:
                rr = run(["docker", "restart", cname], timeout=60)
                record_restart(state, cname, now_ts)
                if rr.returncode == 0:
                    actions.append(f"restarted container {cname} (was {status}/{health})")
                    log(f"HEALED: restarted container {cname} (was {status}/{health})")
                else:
                    warnings.append(f"failed restarting {cname}: {rr.stderr.strip()}")
    return out


def trigger_jellyfin_refresh(state: dict, actions: list[str], warnings: list[str], dry_run: bool, now_ts: float) -> None:
    if now_ts - state.get("last_jf_refresh", 0) < REFRESH_COOLDOWN_SEC:
        return
    if not JELLYFIN_ENV_PATH.exists():
        return
    env_map = {}
    for line in JELLYFIN_ENV_PATH.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        env_map[k.strip()] = v.strip().strip('"').strip("'")
    api_key = env_map.get("JELLYFIN_API_KEY", "")
    if not api_key:
        return
    if dry_run:
        actions.append("[dry-run] would trigger Jellyfin library refresh")
        return
    try:
        req = urllib.request.Request(
            "http://127.0.0.1:8096/Library/Refresh",
            method="POST",
            headers={"Authorization": f'MediaBrowser Token="{api_key}"'},
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            if 200 <= resp.status < 300:
                state["last_jf_refresh"] = now_ts
                actions.append("triggered Jellyfin library refresh")
                log("HEALED: triggered Jellyfin library refresh")
    except Exception as e:
        warnings.append(f"Jellyfin refresh call failed: {type(e).__name__}")


def check_disk_space(warnings: list[str]) -> dict:
    disks = {}
    for path in ("/", "/mnt/ssd", "/mnt/nvme-pool", "/mnt/data", "/mnt/backup", "/mnt/storage"):
        if path != "/" and not is_mountpoint(path):
            continue
        try:
            u = shutil.disk_usage(path)
            pct = round((u.used / u.total) * 100, 1) if u.total else 0.0
            disks[path] = {
                "total_gb": round(u.total / (1024**3), 1),
                "used_gb": round(u.used / (1024**3), 1),
                "avail_gb": round(u.free / (1024**3), 1),
                "use_pct": pct,
            }
            if pct >= 90.0:
                warnings.append(f"disk {path} is {pct}% full ({disks[path]['avail_gb']} GB free)")
        except OSError:
            pass
    return disks


def main() -> int:
    parser = argparse.ArgumentParser(description="Beelink Health Scanner & Auto-Healer")
    parser.add_argument("--once", action="store_true", help="Run one scan-and-heal pass")
    parser.add_argument("--dry-run", action="store_true", help="Scan only; do not modify mounts or restart containers")
    args = parser.parse_args()

    STATE_DIR.mkdir(parents=True, exist_ok=True)
    lock_fd = open(LOCK_PATH, "w")
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        log("SKIP: another beelink-healer instance is already running")
        return 0

    try:
        now_ts = time.time()
        state = load_state()
        actions: list[str] = []
        warnings: list[str] = []

        usb = check_usb_power(actions, args.dry_run)
        drives, mounted_branches, branch_changed = check_drives(actions, warnings, args.dry_run)
        mfs, pool_recovered = check_mergerfs(mounted_branches, state, actions, warnings, args.dry_run, now_ts)
        media, jf_restarted = check_media_visibility(state, actions, warnings, args.dry_run, now_ts)
        containers = check_core_containers(state, actions, warnings, args.dry_run, now_ts)
        disks = check_disk_space(warnings)

        if branch_changed or pool_recovered or jf_restarted:
            trigger_jellyfin_refresh(state, actions, warnings, args.dry_run, now_ts)

        if not args.dry_run:
            save_state(state)

        overall = "healthy"
        if actions and not warnings:
            overall = "healed"
        elif warnings:
            overall = "degraded"

        status = {
            "timestamp": now_iso(),
            "overall": overall,
            "dry_run": args.dry_run,
            "actions": actions,
            "warnings": warnings,
            "drives": drives,
            "mergerfs": mfs,
            "media": media,
            "usb": usb,
            "disks": disks,
            "containers": containers,
        }

        tmp = STATUS_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(status, indent=2), encoding="utf-8")
        tmp.replace(STATUS_PATH)

        summary = (
            f"SCAN overall={overall} branches={len(mounted_branches)}/{len(BRANCHES)} "
            f"mergerfs={'up' if mfs['mounted'] else 'down'} "
            f"actions={len(actions)} warnings={len(warnings)}"
        )
        if actions:
            summary += " | actions=" + "; ".join(actions)
        if warnings:
            summary += " | warnings=" + "; ".join(warnings)
        log(summary)
        return 0
    finally:
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
        lock_fd.close()


if __name__ == "__main__":
    sys.exit(main())
