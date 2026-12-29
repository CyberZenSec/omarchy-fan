#!/usr/bin/env python3
"""Lightweight live telemetry streamer for the cyberzensec.fan Omarchy plugin.

Supports two modes:
  --discover   One-shot JSON discovery of fan inputs, board/EC thermistors,
               and primary CPU temperature path (used at widget startup).
  (default)    Runs only while the popup card is open. Streams one compact
               JSON line per tick with CPU, GPU, NPU, SSD, Ethernet, Wi-Fi,
               battery, fan RPMs, and board/EC temperatures.

Supports Qualcomm Snapdragon (Adreno DRM fdinfo + Hexagon NPU via optional
hexstat on PATH), AMD (amdgpu gpu_busy_percent + k10temp), Intel (i915/xe DRM
fdinfo + coretemp), desktop SuperIO boards (nct6775/it87/etc.), and Apple
Silicon (asahi/macsmc).
"""

import glob
import json
import os
import re
import select
import shutil
import signal
import subprocess
import sys
import threading
import time

stop_event = threading.Event()
npu_lock = threading.Lock()
npu_state = {"busy": None, "temp": None, "online": False}

# DRM fdinfo driver -> preferred engine key(s) in priority order
DRM_ENGINE_KEYS = {
    "msm": ("drm-engine-gpu:",),
    "i915": ("drm-engine-render:",),
    "xe": ("drm-engine-rcs:", "drm-engine-render:"),
    "amdgpu": ("drm-engine-gfx:",),
    "panthor": ("drm-engine-panthor:", "drm-engine-gpu:"),
    "panfrost": ("drm-engine-fragment:",),
    "asahi": ("drm-engine-gpu:",),
}

GPU_HWMON_NAMES = frozenset({"amdgpu", "nouveau", "i915", "xe", "nvidia"})
SUPERIO_PREFIXES = ("nct67", "nct66", "it87", "f718", "w83627", "lm7", "lm8", "lm9")
EC_EXACT_NAMES = frozenset({
    "thinkpad",
    "dell_smm",
    "dell_ddv",
    "applesmc",
    "macsmc",
    "macsmc_hwmon",
    "macsmc-hwmon",
    "cros_ec",
    "framework_laptop",
    "system76",
    "asus-ec-sensors",
    "asus-nb-wmi",
    "asus_wmi",
    "asus",
    "hp-wmi",
    "hp_wmi",
    "lenovo_wmi",
    "legion_hwmon",
    "gigabyte_wmi",
    "acer",
    "msi-ec",
})
ETH_HWMON_PREFIXES = (
    "r8169",
    "igc",
    "igb",
    "ixgbe",
    "e1000",
    "atlantic",
    "aqc",
    "bnxt",
    "mlx",
    "tg3",
)
WIFI_HWMON_PREFIXES = ("ath11k", "ath12k", "iwlwifi", "mt79", "rtw")
RAM_HWMON_NAMES = frozenset({"spd5118", "jc42", "ee1004"})
CHIPSET_HWMON_PREFIXES = ("prom21", "pch_")

MAX_FANS = 12
MAX_BOARD_TEMPS = 8


def handle_signal(_signum, _frame):
    stop_event.set()


def stop_helper(proc, thread=None):
    if proc is None:
        return
    # Terminate/kill the helper process FIRST before touching proc.stdout so
    # closing a buffered stream can never block on a reader thread's read lock.
    if proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=0.5)
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
                proc.wait(timeout=0.5)
            except (OSError, subprocess.TimeoutExpired):
                pass
        except OSError:
            pass
    if thread is not None:
        thread.join(timeout=0.5)
    if thread is None or not thread.is_alive():
        try:
            if proc.stdout is not None:
                proc.stdout.close()
        except OSError:
            pass


def natural_key(path):
    base = os.path.basename(path)
    return [int(tok) if tok.isdigit() else tok.lower() for tok in re.split(r"(\d+)", base)]


def extract_index(filename, prefix):
    m = re.match(rf"^{re.escape(prefix)}(\d+)", filename)
    return int(m.group(1)) if m else 0


def sanitize_label(raw):
    cleaned = re.sub(r"[\r\n\t<>]+", " ", str(raw or ""))
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned[:40]


def read_int(path):
    try:
        with open(path, "r") as f:
            return int(f.read().strip())
    except (OSError, ValueError):
        return None


def read_str(path):
    try:
        with open(path, "r") as f:
            return f.read().strip()
    except OSError:
        return ""


def read_temp_c(path):
    if not path:
        return None
    v = read_int(path)
    if v is not None and -40000 <= v <= 150000:
        return round(v / 1000.0, 1)
    return None


def read_rpm(path):
    if not path:
        return None
    v = read_int(path)
    if v is not None and 0 <= v <= 25000:
        return v
    return None


def read_power_w(path):
    if not path:
        return None
    v = read_int(path)
    if v is not None and -250_000_000 <= v <= 250_000_000:
        return round(v / 1_000_000.0, 1)
    return None


def is_superio(name_lower):
    return name_lower.startswith(SUPERIO_PREFIXES)


def is_ec_adapter(name_lower):
    if not name_lower:
        return False
    return ("ec" in name_lower and not is_superio(name_lower)) or name_lower in EC_EXACT_NAMES


def discover_thermal_sources():
    cpu_paths = []
    gpu_paths = []
    npu_paths = []

    for z in sorted(glob.glob("/sys/class/thermal/thermal_zone*"), key=natural_key):
        ztype = read_str(os.path.join(z, "type")).lower()
        tpath = os.path.join(z, "temp")
        if not os.access(tpath, os.R_OK):
            continue
        if (
            ztype.startswith("cpu")
            or ztype.startswith("x86_pkg")
            or ztype.startswith("coretemp")
            or "k10temp" in ztype
            or ztype.startswith("tcpu")
        ):
            cpu_paths.append(tpath)
        elif ztype.startswith("gpuss") or ztype.startswith("gpu"):
            gpu_paths.append(tpath)
        elif ztype.startswith("nsp") or "npu" in ztype or "cdsp" in ztype or "vpu" in ztype:
            npu_paths.append(tpath)

    # Also check hwmon for x86_64/Apple Silicon CPU & GPU sensors when thermal_zones lack them
    for d in sorted(glob.glob("/sys/class/hwmon/hwmon*"), key=natural_key):
        name = read_str(os.path.join(d, "name")).lower()
        temps = [
            p for p in sorted(glob.glob(os.path.join(d, "temp*_input")), key=natural_key)
            if os.access(p, os.R_OK)
        ]
        if not temps:
            continue
        if not cpu_paths and name in ("coretemp", "k10temp", "zenpower", "fam15h_power", "cpu_thermal"):
            cpu_paths.extend(temps[:8])
        elif not gpu_paths and name in ("amdgpu", "nouveau", "xe", "i915"):
            gpu_paths.extend(temps[:4])

    return cpu_paths, gpu_paths, npu_paths


def discover_fans_and_board_temps(hint_dir="", has_cpu_temp=True, sys_root="/sys"):
    """Discover all readable system/GPU fan sensors and board/EC thermistors.

    Prefers non-GPU EC/SuperIO hwmon adapters over GPU adapters (e.g. nct6799
    over amdgpu on desktops), discovers all fan1..fanN inputs in a deterministic
    order (stable across spin-state changes so live streaming indices always
    match startup discovery), filters unconnected/calibration SuperIO channels,
    and appends dedicated chipset/RAM sensors (prom21_xhci, pch_*, spd5118,
    jc42) when present.
    """
    hwmon_glob = os.path.join(sys_root, "class", "hwmon", "hwmon*")
    hwmon_dirs = sorted(glob.glob(hwmon_glob), key=natural_key)
    non_gpu_groups = []
    gpu_groups = []

    chipset_paths = []
    ram_paths = []

    for d in hwmon_dirs:
        raw_name = sanitize_label(read_str(os.path.join(d, "name")))
        name_lower = raw_name.lower()

        # Collect dedicated chipset and RAM DIMM temperature sensors
        t1 = os.path.join(d, "temp1_input")
        if os.access(t1, os.R_OK):
            if name_lower in RAM_HWMON_NAMES:
                ram_paths.append(t1)
            elif name_lower.startswith(CHIPSET_HWMON_PREFIXES):
                chipset_paths.append(t1)

        fan_paths = [
            p for p in sorted(glob.glob(os.path.join(d, "fan*_input")), key=natural_key)
            if os.access(p, os.R_OK)
        ]
        if not fan_paths:
            continue

        is_gpu = name_lower in GPU_HWMON_NAMES
        superio = is_superio(name_lower)
        entries = []
        any_spinning = False
        for fp in fan_paths:
            num = extract_index(os.path.basename(fp), "fan")
            lbl_path = fp[:-6] + "_label"
            lbl = sanitize_label(read_str(lbl_path)) if os.access(lbl_path, os.R_OK) else ""
            rpm = read_rpm(fp)
            if rpm is not None and rpm > 0:
                any_spinning = True
            entries.append({
                "path": fp,
                "label": lbl,
                "num": num,
                "adapter": raw_name,
                "is_gpu": is_gpu,
                "is_superio": superio,
                "adapter_fans": len(fan_paths),
                "rpm": rpm,
            })

        group = {
            "dir": d,
            "name": raw_name,
            "name_lower": name_lower,
            "is_gpu": is_gpu,
            "is_superio": superio,
            "any_spinning": any_spinning,
            "fans": entries,
        }
        if is_gpu:
            gpu_groups.append(group)
        else:
            non_gpu_groups.append(group)

    # Keep fan adapter ordering deterministic (hint_dir first if non-GPU, then
    # stable hwmon natural order) so fan_rpms[] indices NEVER shift between
    # --discover and live popup streaming when fans start or stop spinning.
    non_gpu_groups.sort(key=lambda g: (0 if (hint_dir and g["dir"] == hint_dir) else 1, natural_key(g["dir"])))
    gpu_groups.sort(key=lambda g: natural_key(g["dir"]))

    # Select primary adapter for board/EC thermals & footer label
    if non_gpu_groups:
        primary = next((g for g in non_gpu_groups if hint_dir and g["dir"] == hint_dir), None)
        if primary is None:
            primary = next((g for g in non_gpu_groups if g["any_spinning"]), non_gpu_groups[0])
    elif gpu_groups:
        primary = next((g for g in gpu_groups if g["any_spinning"]), gpu_groups[0])
    else:
        primary = None

    hwmon_dir = primary["dir"] if primary else ""
    adapter_name = primary["name"] if primary else ""
    adapter_lower = primary["name_lower"] if primary else ""
    adapter_is_ec = is_ec_adapter(adapter_lower) if primary else False

    multi_non_gpu = len(non_gpu_groups) > 1
    multi_gpu = len(gpu_groups) > 1

    fans = []
    for idx_g, grp in enumerate(non_gpu_groups):
        for f in grp["fans"]:
            if len(fans) >= MAX_FANS:
                break
            f["adapter_index"] = idx_g + 1
            f["multi_adapters"] = multi_non_gpu
            fans.append(f)
    for idx_g, grp in enumerate(gpu_groups):
        for f in grp["fans"]:
            if len(fans) >= MAX_FANS:
                break
            f["adapter_index"] = idx_g + 1
            f["multi_adapters"] = multi_gpu
            fans.append(f)

    # Board / EC temperatures
    board_temps = []
    dedicated_temps = []
    # hp_omnibook_ec already reports RAM/Board SoC/VRM/Chassis directly
    if adapter_lower != "hp_omnibook_ec":
        if chipset_paths:
            dedicated_temps.append({
                "path": chipset_paths[0],
                "paths": chipset_paths[:4],
                "label": "",
                "kind": "chipset",
            })
        if ram_paths:
            dedicated_temps.append({
                "path": ram_paths[0],
                "paths": ram_paths[:8],
                "label": "",
                "kind": "ram",
            })

    # Include thermistors from the primary non-GPU EC/SuperIO hwmon (never dump
    # GPU edge/junction/mem into Board Thermals since GPU already has its own row).
    primary_temps = []
    if primary and not primary["is_gpu"]:
        superio = is_superio(adapter_lower)
        temp_inputs = [
            p for p in sorted(glob.glob(os.path.join(primary["dir"], "temp*_input")), key=natural_key)
            if os.access(p, os.R_OK)
        ]
        for tp in temp_inputs:
            lbl_path = tp[:-6] + "_label"
            lbl = sanitize_label(read_str(lbl_path)) if os.access(lbl_path, os.R_OK) else ""
            lbl_lower = lbl.lower()
            val = read_temp_c(tp)

            if superio:
                # Filter disabled/unconnected SuperIO channels and calibration offsets
                if val is None or val <= 0.0:
                    continue
                if "calibration" in lbl_lower:
                    continue
                if lbl_lower.startswith("auxtin") and (val < 15.0 or val > 115.0):
                    continue
                if has_cpu_temp and (lbl_lower.startswith("tsi") or lbl_lower.startswith("peci")):
                    continue

            primary_temps.append({
                "path": tp,
                "paths": [tp],
                "label": lbl,
                "kind": "ec",
            })

    # Combine so dedicated board sensors (Chipset/RAM) are never crowded out by
    # many AUXTIN channels, while keeping primary core sensors (SYSTIN/CPUTIN) first.
    if primary and is_superio(adapter_lower) and dedicated_temps:
        core_primary = []
        aux_primary = []
        for entry in primary_temps:
            if entry["label"].lower().startswith("auxtin"):
                aux_primary.append(entry)
            else:
                core_primary.append(entry)
        combined = core_primary + dedicated_temps + aux_primary
    else:
        combined = primary_temps + dedicated_temps

    board_temps = combined[:MAX_BOARD_TEMPS]

    return hwmon_dir, adapter_name, adapter_is_ec, fans, board_temps


def discover_gpu_busy_sysfs():
    for p in sorted(glob.glob("/sys/class/drm/card*/device/gpu_busy_percent"), key=natural_key):
        if os.access(p, os.R_OK):
            return p
    return ""


def discover_block_stats():
    paths = []
    for pattern in ("/sys/block/nvme*/stat", "/sys/block/sd*/stat", "/sys/block/mmcblk*/stat"):
        for p in sorted(glob.glob(pattern), key=natural_key):
            if os.access(p, os.R_OK):
                paths.append(p)
    return paths


def discover_wifi_net():
    for d in sorted(glob.glob("/sys/class/net/*")):
        if os.path.isdir(os.path.join(d, "wireless")):
            rx = os.path.join(d, "statistics", "rx_bytes")
            tx = os.path.join(d, "statistics", "tx_bytes")
            state = os.path.join(d, "operstate")
            if os.access(rx, os.R_OK) and os.access(tx, os.R_OK):
                return rx, tx, state
    return "", "", ""


def discover_eth_net():
    ifaces = []
    for d in sorted(glob.glob("/sys/class/net/*")):
        if not os.path.exists(os.path.join(d, "device")):
            continue
        if os.path.isdir(os.path.join(d, "wireless")):
            continue
        if read_int(os.path.join(d, "type")) != 1:
            continue
        rx = os.path.join(d, "statistics", "rx_bytes")
        tx = os.path.join(d, "statistics", "tx_bytes")
        state = os.path.join(d, "operstate")
        if os.access(rx, os.R_OK) and os.access(tx, os.R_OK):
            ifaces.append((rx, tx, state))
    return ifaces


def discover_system_hwmon():
    ssd_temps = []
    wifi_temps = []
    eth_temps = []
    bat_temp = ""
    bat_power = ""
    bat_psy = ""

    for d in sorted(glob.glob("/sys/class/hwmon/hwmon*"), key=natural_key):
        name = read_str(os.path.join(d, "name")).lower()
        t1 = os.path.join(d, "temp1_input")
        p1 = os.path.join(d, "power1_input")
        if name in ("nvme", "drivetemp") and os.access(t1, os.R_OK):
            ssd_temps.append(t1)
        elif (name.startswith(WIFI_HWMON_PREFIXES) or "wifi" in name) and os.access(t1, os.R_OK):
            wifi_temps.append(t1)
        elif name.startswith(ETH_HWMON_PREFIXES) and os.access(t1, os.R_OK):
            eth_temps.append(t1)
        elif ("batt" in name or name.startswith("bat")) and not name.startswith("hidpp"):
            dev_scope = read_str(os.path.join(d, "device", "scope")).lower()
            if dev_scope == "device":
                continue
            if not bat_temp and os.access(t1, os.R_OK):
                bat_temp = t1
            if not bat_power and os.access(p1, os.R_OK):
                bat_power = p1

    # Fallback to /sys/class/power_supply/BAT* (or any Battery scope=System)
    for d in sorted(glob.glob("/sys/class/power_supply/*")):
        if read_str(os.path.join(d, "type")).lower() != "battery":
            continue
        scope = read_str(os.path.join(d, "scope")).lower()
        if scope == "device":
            continue
        bat_psy = d
        break

    return ssd_temps, wifi_temps, eth_temps, bat_temp, bat_power, bat_psy


def read_battery_fallback(bat_psy, bat_temp_path, bat_power_path):
    temp_c = read_temp_c(bat_temp_path)
    power_w = read_power_w(bat_power_path)

    if bat_psy:
        if temp_c is None:
            # power_supply/*/temp is in tenths of degree C
            t = read_int(os.path.join(bat_psy, "temp"))
            if t is not None and -400 <= t <= 1500:
                temp_c = round(t / 10.0, 1)
        if power_w is None:
            status = read_str(os.path.join(bat_psy, "status")).lower()
            sign = -1.0 if status == "discharging" else (1.0 if status == "charging" else 0.0)
            p_uw = read_int(os.path.join(bat_psy, "power_now"))
            if p_uw is not None and abs(p_uw) <= 250_000_000:
                w = abs(p_uw) / 1_000_000.0
                power_w = round((sign * w) if sign != 0 else (p_uw / 1_000_000.0), 1)
            else:
                cur_ua = read_int(os.path.join(bat_psy, "current_now"))
                vol_uv = read_int(os.path.join(bat_psy, "voltage_now"))
                if cur_ua is not None and vol_uv is not None:
                    w = abs(cur_ua * vol_uv) / 1e12
                    if w <= 250.0:
                        power_w = round(sign * w, 1)

    return temp_c, power_w


def read_ssd_bytes(stat_paths):
    total_sectors = 0
    found = False
    for p in stat_paths:
        try:
            with open(p, "r") as f:
                parts = f.read().split()
            if len(parts) >= 7:
                total_sectors += int(parts[2]) + int(parts[6])
                found = True
        except (OSError, ValueError):
            continue
    return total_sectors * 512 if found else None


def read_net_bytes(rx_path, tx_path):
    if not rx_path or not tx_path:
        return None
    rx = read_int(rx_path)
    tx = read_int(tx_path)
    if rx is None or tx is None:
        return None
    return rx + tx


def read_eth_bytes(eth_ifaces):
    if not eth_ifaces:
        return None
    total = 0
    found = False
    for rx_path, tx_path, _ in eth_ifaces:
        b = read_net_bytes(rx_path, tx_path)
        if b is not None:
            total += b
            found = True
    return total if found else None


def max_zone_temp(paths):
    best = None
    for p in paths:
        v = read_int(p)
        if v is not None and -40000 <= v <= 150000:
            c = v / 1000.0
            if best is None or c > best:
                best = c
    return round(best, 1) if best is not None else None


def read_cpu_times():
    try:
        with open("/proc/stat", "r") as f:
            parts = f.readline().split()
        if not parts or parts[0] != "cpu":
            return None
        vals = [int(x) for x in parts[1:]]
        idle = vals[3] + (vals[4] if len(vals) > 4 else 0)
        total = sum(vals)
        return total, idle
    except (OSError, ValueError, IndexError):
        return None


def scan_drm_gpu_clients(uid):
    clients = {}
    try:
        proc_iter = os.scandir("/proc")
    except OSError:
        return clients
    with proc_iter as entries:
        for entry in entries:
            if not entry.name.isdigit():
                continue
            try:
                if entry.stat().st_uid != uid:
                    continue
                fd_dir = f"/proc/{entry.name}/fd"
                with os.scandir(fd_dir) as fds:
                    for fd in fds:
                        try:
                            target = os.readlink(fd.path)
                        except OSError:
                            continue
                        if not target.startswith("/dev/dri/"):
                            continue
                        try:
                            with open(f"/proc/{entry.name}/fdinfo/{fd.name}", "r") as f:
                                txt = f.read(1536)
                        except OSError:
                            continue
                        driver = ""
                        cid = None
                        engines = {}
                        for line in txt.splitlines():
                            if line.startswith("drm-driver:"):
                                driver = line.split(":", 1)[1].strip()
                            elif line.startswith("drm-client-id:"):
                                cid = line.split(":", 1)[1].strip()
                            elif line.startswith("drm-engine-"):
                                parts = line.split(":", 1)
                                if len(parts) == 2:
                                    try:
                                        engines[parts[0] + ":"] = int(parts[1].strip().split()[0])
                                    except (ValueError, IndexError):
                                        pass
                        if not driver or cid is None or not engines:
                            continue
                        preferred = DRM_ENGINE_KEYS.get(driver)
                        eng = None
                        if preferred:
                            for k in preferred:
                                if k in engines:
                                    eng = engines[k]
                                    break
                        if eng is None:
                            eng = next(iter(engines.values()), None)
                        if eng is not None:
                            key = f"{driver}:{cid}"
                            prev = clients.get(key, 0)
                            if eng > prev:
                                clients[key] = eng
            except OSError:
                continue
    return clients


def find_hexstat():
    env_path = os.environ.get("OMARCHY_FAN_HEXSTAT", "").strip()
    if env_path and os.access(env_path, os.X_OK):
        return env_path
    return shutil.which("hexstat") or ""


def start_hexstat_reader():
    """Start hexstat synchronously on the main thread (no preexec_fn, no
    fork-from-thread) and spawn a daemon thread only to read its stdout.
    Returns (proc, thread), either of which may be None.
    """
    if stop_event.is_set():
        return None, None
    hexstat_bin = find_hexstat()
    if not hexstat_bin:
        return None, None

    try:
        proc = subprocess.Popen(
            [hexstat_bin, "--json", "--interval", "1000"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            bufsize=0,
            close_fds=True,
        )
    except OSError:
        return None, None

    # If SIGTERM/SIGINT arrived while Popen was starting, stop immediately.
    if stop_event.is_set():
        stop_helper(proc)
        return None, None

    def reader():
        stream = proc.stdout
        if stream is None:
            return
        try:
            fd = stream.fileno()
        except (OSError, ValueError):
            return
        buf = b""
        while not stop_event.is_set():
            try:
                ready, _, _ = select.select([fd], [], [], 0.2)
            except (OSError, ValueError):
                break
            if not ready:
                continue
            try:
                chunk = os.read(fd, 4096)
            except OSError:
                break
            if not chunk:
                break
            buf += chunk
            # Guard against unbounded memory growth if a helper emits no newlines
            if len(buf) > 16384:
                buf = buf[-4096:]
            while b"\n" in buf:
                raw_line, buf = buf.split(b"\n", 1)
                line = raw_line.decode("utf-8", errors="ignore").strip()
                if not line or len(line) > 4096:
                    continue
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(obj, dict):
                    continue
                busy = obj.get("npu_busy_pct")
                temp = obj.get("nsp_temp_c")
                online = obj.get("cdsp_running") is True
                with npu_lock:
                    if isinstance(busy, (int, float)):
                        npu_state["busy"] = max(0.0, min(100.0, float(busy)))
                    if isinstance(temp, (int, float)) and -40.0 <= float(temp) <= 150.0:
                        npu_state["temp"] = round(float(temp), 1)
                    npu_state["online"] = online

    t = threading.Thread(target=reader, daemon=True)
    t.start()
    return proc, t


def run_discover(hint_dir=""):
    cpu_zones, _, _ = discover_thermal_sources()
    hwmon_dir, adapter_name, adapter_is_ec, fans, board_temps = discover_fans_and_board_temps(
        hint_dir=hint_dir,
        has_cpu_temp=bool(cpu_zones),
    )
    payload = {
        "hwmon_dir": hwmon_dir,
        "adapter_name": adapter_name,
        "adapter_is_ec": adapter_is_ec,
        "fans": [
            {
                "path": f["path"],
                "label": f["label"],
                "num": f["num"],
                "adapter": f["adapter"],
                "is_gpu": f["is_gpu"],
                "is_superio": f["is_superio"],
                "adapter_fans": f["adapter_fans"],
                "adapter_index": f["adapter_index"],
                "multi_adapters": f["multi_adapters"],
                "rpm": f["rpm"],
            }
            for f in fans
        ],
        "temps": [
            {
                "path": t["path"],
                "label": t["label"],
                "kind": t["kind"],
            }
            for t in board_temps
        ],
        "cpu_temp_path": cpu_zones[0] if cpu_zones else "",
    }
    sys.stdout.write(json.dumps(payload, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def main():
    signal.signal(signal.SIGTERM, handle_signal)
    signal.signal(signal.SIGINT, handle_signal)

    args = sys.argv[1:]
    if "--discover" in args:
        hint = next((a for a in args if not a.startswith("-")), "")
        run_discover(hint)
        return

    hint_dir = args[0] if args else ""
    uid = os.getuid()
    cpu_zones, gpu_zones, npu_zones = discover_thermal_sources()
    _, _, _, fans, board_temps = discover_fans_and_board_temps(
        hint_dir=hint_dir,
        has_cpu_temp=bool(cpu_zones),
    )
    gpu_busy_sysfs = discover_gpu_busy_sysfs()
    ssd_temp_paths, wifi_temp_paths, eth_temp_paths, bat_temp_path, bat_power_path, bat_psy = (
        discover_system_hwmon()
    )
    ssd_stat_paths = discover_block_stats()
    wifi_rx_path, wifi_tx_path, wifi_state_path = discover_wifi_net()
    eth_ifaces = discover_eth_net()

    helper_proc, helper_thread = start_hexstat_reader()

    try:
        prev_cpu = read_cpu_times()
        prev_gpu = {} if gpu_busy_sysfs else scan_drm_gpu_clients(uid)
        prev_ssd = read_ssd_bytes(ssd_stat_paths)
        prev_wifi = read_net_bytes(wifi_rx_path, wifi_tx_path)
        prev_eth = read_eth_bytes(eth_ifaces)
        prev_t = time.monotonic_ns()

        first_sleep = 0.35

        while not stop_event.is_set():
            stop_event.wait(first_sleep)
            first_sleep = 1.0
            if stop_event.is_set():
                break

            now_t = time.monotonic_ns()
            elapsed_ns = now_t - prev_t

            # CPU %
            cur_cpu = read_cpu_times()
            cpu_pct = None
            if prev_cpu and cur_cpu:
                dt = cur_cpu[0] - prev_cpu[0]
                di = cur_cpu[1] - prev_cpu[1]
                if dt > 0:
                    cpu_pct = round(max(0.0, min(100.0, (dt - di) * 100.0 / dt)), 1)
            prev_cpu = cur_cpu

            # GPU % (prefer direct sysfs gpu_busy_percent when available, else DRM fdinfo)
            gpu_pct = None
            if gpu_busy_sysfs:
                v = read_int(gpu_busy_sysfs)
                if v is not None and 0 <= v <= 100:
                    gpu_pct = float(v)
            else:
                cur_gpu = scan_drm_gpu_clients(uid)
                if elapsed_ns > 0 and (cur_gpu or prev_gpu):
                    delta_ns = 0
                    for key, eng in cur_gpu.items():
                        prev_eng = prev_gpu.get(key)
                        if prev_eng is not None and eng >= prev_eng:
                            delta_ns += eng - prev_eng
                    gpu_pct = round(max(0.0, min(100.0, delta_ns * 100.0 / elapsed_ns)), 1)
                prev_gpu = cur_gpu

            # SSD throughput (bytes/sec across all physical disks)
            cur_ssd = read_ssd_bytes(ssd_stat_paths)
            ssd_bps = None
            if elapsed_ns > 0 and prev_ssd is not None and cur_ssd is not None and cur_ssd >= prev_ssd:
                ssd_bps = round((cur_ssd - prev_ssd) * 1e9 / elapsed_ns)
            prev_ssd = cur_ssd

            # Wi-Fi throughput (bytes/sec)
            cur_wifi = read_net_bytes(wifi_rx_path, wifi_tx_path)
            wifi_bps = None
            wifi_up = read_str(wifi_state_path).lower() == "up" if wifi_state_path else False
            if elapsed_ns > 0 and prev_wifi is not None and cur_wifi is not None and cur_wifi >= prev_wifi:
                wifi_bps = round((cur_wifi - prev_wifi) * 1e9 / elapsed_ns)
            prev_wifi = cur_wifi

            # Wired Ethernet throughput (bytes/sec)
            cur_eth = read_eth_bytes(eth_ifaces)
            eth_bps = None
            eth_up = any(read_str(st).lower() == "up" for _, _, st in eth_ifaces)
            if elapsed_ns > 0 and prev_eth is not None and cur_eth is not None and cur_eth >= prev_eth:
                eth_bps = round((cur_eth - prev_eth) * 1e9 / elapsed_ns)
            prev_eth = cur_eth

            prev_t = now_t

            # Temperatures
            cpu_temp = max_zone_temp(cpu_zones)
            gpu_temp = max_zone_temp(gpu_zones)
            npu_temp = max_zone_temp(npu_zones)
            bat_temp, bat_power_w = read_battery_fallback(bat_psy, bat_temp_path, bat_power_path)

            with npu_lock:
                npu_pct = round(npu_state["busy"], 1) if npu_state["busy"] is not None else None
                if npu_temp is None and npu_state["temp"] is not None:
                    npu_temp = npu_state["temp"]

            # Fans (per-fan RPMs + peak RPM)
            fan_rpms = [read_rpm(f["path"]) for f in fans]
            valid_rpms = [r for r in fan_rpms if r is not None]
            rpm = max(valid_rpms) if valid_rpms else None

            # Board / EC thermistors
            ec_temps = [max_zone_temp(t["paths"]) for t in board_temps]

            payload = {
                "cpu_pct": cpu_pct,
                "cpu_temp": cpu_temp,
                "gpu_pct": gpu_pct,
                "gpu_temp": gpu_temp,
                "npu_pct": npu_pct,
                "npu_temp": npu_temp,
                "ssd_temp": max_zone_temp(ssd_temp_paths),
                "ssd_bps": ssd_bps,
                "wifi_temp": max_zone_temp(wifi_temp_paths),
                "wifi_bps": wifi_bps,
                "wifi_up": wifi_up,
                "eth_temp": max_zone_temp(eth_temp_paths),
                "eth_bps": eth_bps,
                "eth_up": eth_up,
                "bat_temp": bat_temp,
                "bat_power_w": bat_power_w,
                "rpm": rpm,
                "fan_rpms": fan_rpms,
                "ec_temps": ec_temps,
            }
            try:
                sys.stdout.write(json.dumps(payload, separators=(",", ":")) + "\n")
                sys.stdout.flush()
            except BrokenPipeError:
                break
    finally:
        stop_event.set()
        stop_helper(helper_proc, helper_thread)


if __name__ == "__main__":
    main()
