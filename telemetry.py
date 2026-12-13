#!/usr/bin/env python3
"""Lightweight live telemetry streamer for the cyberzensec.fan Omarchy plugin.

Runs only while the popup card is open. Streams one compact JSON line per tick
with CPU, GPU, NPU, SSD, Wi-Fi, battery, fan RPM, and EC/board temperatures.
Supports Qualcomm Snapdragon (Adreno DRM fdinfo + Hexagon NPU via optional
hexstat on PATH), AMD (amdgpu gpu_busy_percent), Intel (i915/xe DRM fdinfo),
and Apple Silicon (asahi/macsmc).
"""

import glob
import json
import os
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


def read_power_w(path):
    if not path:
        return None
    v = read_int(path)
    if v is not None and -250_000_000 <= v <= 250_000_000:
        return round(v / 1_000_000.0, 1)
    return None


def discover_thermal_sources():
    cpu_paths = []
    gpu_paths = []
    npu_paths = []

    for z in sorted(glob.glob("/sys/class/thermal/thermal_zone*")):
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
    for d in sorted(glob.glob("/sys/class/hwmon/hwmon*")):
        name = read_str(os.path.join(d, "name")).lower()
        temps = [p for p in sorted(glob.glob(os.path.join(d, "temp*_input"))) if os.access(p, os.R_OK)]
        if not temps:
            continue
        if not cpu_paths and name in ("coretemp", "k10temp", "zenpower", "fam15h_power", "cpu_thermal"):
            cpu_paths.extend(temps[:8])
        elif not gpu_paths and name in ("amdgpu", "nouveau", "xe", "i915"):
            gpu_paths.extend(temps[:4])

    return cpu_paths, gpu_paths, npu_paths


def discover_ec_hwmon(hint_dir=""):
    candidates = [hint_dir] if hint_dir else []
    for f in sorted(glob.glob("/sys/class/hwmon/hwmon*/fan1_input")):
        d = os.path.dirname(f)
        if d not in candidates:
            candidates.append(d)
    for d in candidates:
        fan_p = os.path.join(d, "fan1_input")
        if os.access(fan_p, os.R_OK):
            temps = []
            for tp in sorted(glob.glob(os.path.join(d, "temp*_input")))[:8]:
                if os.access(tp, os.R_OK):
                    temps.append(tp)
            return fan_p, temps
    return "", []


def discover_gpu_busy_sysfs():
    for p in sorted(glob.glob("/sys/class/drm/card*/device/gpu_busy_percent")):
        if os.access(p, os.R_OK):
            return p
    return ""


def discover_block_stats():
    for pattern in ("/sys/block/nvme*/stat", "/sys/block/sd*/stat", "/sys/block/mmcblk*/stat"):
        paths = [p for p in sorted(glob.glob(pattern)) if os.access(p, os.R_OK)]
        if paths:
            return paths
    return []


def discover_wifi_net():
    for d in sorted(glob.glob("/sys/class/net/*")):
        if os.path.isdir(os.path.join(d, "wireless")):
            rx = os.path.join(d, "statistics", "rx_bytes")
            tx = os.path.join(d, "statistics", "tx_bytes")
            state = os.path.join(d, "operstate")
            if os.access(rx, os.R_OK) and os.access(tx, os.R_OK):
                return rx, tx, state
    return "", "", ""


def discover_system_hwmon():
    ssd_temp = ""
    wifi_temp = ""
    bat_temp = ""
    bat_power = ""
    bat_psy = ""

    for d in sorted(glob.glob("/sys/class/hwmon/hwmon*")):
        name = read_str(os.path.join(d, "name")).lower()
        t1 = os.path.join(d, "temp1_input")
        p1 = os.path.join(d, "power1_input")
        if not ssd_temp and name in ("nvme", "drivetemp") and os.access(t1, os.R_OK):
            ssd_temp = t1
        elif not wifi_temp and (
            name.startswith("ath11k")
            or name.startswith("ath12k")
            or name.startswith("iwlwifi")
            or name.startswith("mt79")
            or name.startswith("rtw")
            or "wifi" in name
        ) and os.access(t1, os.R_OK):
            wifi_temp = t1
        elif "batt" in name or name.startswith("bat"):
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

    return ssd_temp, wifi_temp, bat_temp, bat_power, bat_psy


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


def read_wifi_bytes(rx_path, tx_path):
    if not rx_path or not tx_path:
        return None
    rx = read_int(rx_path)
    tx = read_int(tx_path)
    if rx is None or tx is None:
        return None
    return rx + tx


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


def main():
    signal.signal(signal.SIGTERM, handle_signal)
    signal.signal(signal.SIGINT, handle_signal)

    hint_dir = sys.argv[1] if len(sys.argv) > 1 else ""
    uid = os.getuid()
    cpu_zones, gpu_zones, npu_zones = discover_thermal_sources()
    fan_path, ec_temp_paths = discover_ec_hwmon(hint_dir)
    gpu_busy_sysfs = discover_gpu_busy_sysfs()
    ssd_temp_path, wifi_temp_path, bat_temp_path, bat_power_path, bat_psy = discover_system_hwmon()
    ssd_stat_paths = discover_block_stats()
    wifi_rx_path, wifi_tx_path, wifi_state_path = discover_wifi_net()

    helper_proc, helper_thread = start_hexstat_reader()

    try:
        prev_cpu = read_cpu_times()
        prev_gpu = {} if gpu_busy_sysfs else scan_drm_gpu_clients(uid)
        prev_ssd = read_ssd_bytes(ssd_stat_paths)
        prev_wifi = read_wifi_bytes(wifi_rx_path, wifi_tx_path)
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

            # SSD throughput (bytes/sec)
            cur_ssd = read_ssd_bytes(ssd_stat_paths)
            ssd_bps = None
            if elapsed_ns > 0 and prev_ssd is not None and cur_ssd is not None and cur_ssd >= prev_ssd:
                ssd_bps = round((cur_ssd - prev_ssd) * 1e9 / elapsed_ns)
            prev_ssd = cur_ssd

            # Wi-Fi throughput (bytes/sec)
            cur_wifi = read_wifi_bytes(wifi_rx_path, wifi_tx_path)
            wifi_bps = None
            wifi_up = read_str(wifi_state_path).lower() == "up" if wifi_state_path else False
            if elapsed_ns > 0 and prev_wifi is not None and cur_wifi is not None and cur_wifi >= prev_wifi:
                wifi_bps = round((cur_wifi - prev_wifi) * 1e9 / elapsed_ns)
            prev_wifi = cur_wifi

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

            # Fan + EC thermistors
            rpm = read_int(fan_path) if fan_path else None
            if rpm is not None and not (0 <= rpm <= 25000):
                rpm = None

            ec_temps = []
            for tp in ec_temp_paths:
                ec_temps.append(read_temp_c(tp))

            payload = {
                "cpu_pct": cpu_pct,
                "cpu_temp": cpu_temp,
                "gpu_pct": gpu_pct,
                "gpu_temp": gpu_temp,
                "npu_pct": npu_pct,
                "npu_temp": npu_temp,
                "ssd_temp": read_temp_c(ssd_temp_path),
                "ssd_bps": ssd_bps,
                "wifi_temp": read_temp_c(wifi_temp_path),
                "wifi_bps": wifi_bps,
                "wifi_up": wifi_up,
                "bat_temp": bat_temp,
                "bat_power_w": bat_power_w,
                "rpm": rpm,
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
