import atexit
import concurrent.futures
import ctypes
import ipaddress
import json
import os
import random
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

if os.name == "nt":
    import msvcrt
    try:
        ctypes.windll.kernel32.SetConsoleOutputCP(65001)
        ctypes.windll.kernel32.SetConsoleCP(65001)
    except Exception:
        pass
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    os.system("")
else:
    import select
    import termios
    import tty

IS_WIN = os.name == "nt"
CURL_BIN = "curl.exe" if IS_WIN else "curl"
NULL_DEV = "NUL" if IS_WIN else "/dev/null"
XRAY_NAME = "xray.exe" if IS_WIN else "xray"
PLATFORM_TAG = "win-amd64" if IS_WIN else "linux-amd64"

# ==============================================================================
#  PALETTE — Cyber Emerald / Electric Cyan / Violet / Gold (Original Theme)
# ==============================================================================
RESET = "\033[0m"
BOLD = "\033[1m"
DIM = "\033[38;5;242m"
WHITE = "\033[97m"
GRAY = "\033[38;5;250m"
TEAL = "\033[38;5;44m"
CYAN = "\033[38;5;51m"
MINT = "\033[38;5;48m"
VIOLET = "\033[38;5;141m"
GOLD = "\033[38;5;221m"
CORAL = "\033[38;5;203m"
BG_CARD = "\033[48;5;235m"
BG_PILL = "\033[48;5;23m"

VERSION = f"v2.1.0 ({PLATFORM_TAG})"
DEFAULT_SNI = "cdn.akamai.steamstatic.com"

# Frozen exe vs Python script path resolution
if getattr(sys, "frozen", False):
    APP_DIR = Path(sys.executable).resolve().parent
    BUNDLE_DIR = Path(getattr(sys, "_MEIPASS", APP_DIR))
else:
    APP_DIR = Path(__file__).resolve().parent
    BUNDLE_DIR = APP_DIR

CONFIG_FILE = APP_DIR / "fastly_scanner_settings.json"
IPS_FILE = APP_DIR / "ips.txt"

# Clean public Fastly ranges (ZERO personal data or personal domains!)
BUILTIN_RANDOM_CIDRS = [
    "90.98.22.0/24",
    "90.98.23.0/24",
    "146.75.57.0/24",
    "146.75.58.0/24",
    "146.75.33.0/24",
    "146.75.35.0/24",
    "151.101.70.0/24",
    "151.101.71.0/24",
    "151.101.108.0/24",
    "151.101.193.0/24",
    "199.232.33.0/24",
    "167.82.1.0/24",
]

SOURCE_OPTS = ["Random (Built-in)", "From File (ips.txt)"]
COUNT_OPTS = [("250", 250), ("500", 500), ("1,000", 1000), ("5,000", 5000), ("Custom", -1)]
WORKER_OPTS = [("30 (Safe)", 30), ("50 (Balanced)", 50), ("100 (Fast)", 100), ("Custom", -1)]
TIMEOUT_OPTS = [("3s (Fast)", 3.0), ("4s (Balanced)", 4.0), ("6s (Strict)", 6.0), ("Custom", -1.0)]
TOPN_OPTS = [("10", 10), ("25", 25), ("50", 50), ("100", 100), ("All", 0), ("Custom", -1)]
MINSPEED_OPTS = [("None", 0.0), ("1 Mbps", 1.0), ("2 Mbps", 2.0), ("5 Mbps", 5.0), ("10 Mbps", 10.0), ("Custom", -1.0)]
SPEEDSIZE_OPTS = [
    ("512 KB", 512 * 1024),
    ("1 MB", 1024 * 1024),
    ("2 MB (Default)", 2 * 1024 * 1024),
    ("5 MB", 5 * 1024 * 1024),
    ("Custom", -1),
]

# Global active-scan state for instant autosave & cleanup on exit / window X
_ACTIVE_SAVE_CB = None
_ACTIVE_PROCS = set()
_ACTIVE_TMP_FILES = set()
_PROCS_LOCK = threading.Lock()


def _cleanup_all():
    if _ACTIVE_SAVE_CB is not None:
        try:
            _ACTIVE_SAVE_CB()
        except Exception:
            pass
    with _PROCS_LOCK:
        for p in list(_ACTIVE_PROCS):
            try:
                p.kill()
            except Exception:
                pass
        _ACTIVE_PROCS.clear()
        for f in list(_ACTIVE_TMP_FILES):
            try:
                os.remove(f)
            except Exception:
                pass
        _ACTIVE_TMP_FILES.clear()


atexit.register(_cleanup_all)

if os.name == "nt":
    try:
        _CTRL_HANDLER_TYPE = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_uint)

        def _win_ctrl_handler(ctrl_type):
            # 0=CTRL_C, 1=CTRL_BREAK, 2=CTRL_CLOSE(window X), 5=LOGOFF, 6=SHUTDOWN
            if ctrl_type in (2, 5, 6):
                _cleanup_all()
                return False
            return False

        _WIN_HANDLER_REF = _CTRL_HANDLER_TYPE(_win_ctrl_handler)
        ctypes.windll.kernel32.SetConsoleCtrlHandler(_WIN_HANDLER_REF, True)
    except Exception:
        pass


def default_state():
    return {
        "source_idx": 0,          # 0=Random, 1=From File
        "sni_mode": 0,            # 0=Default (cdn.akamai.steamstatic.com), 1=Custom
        "sni_custom": "",
        "count_idx": 2,           # 1,000
        "count_custom": 500,
        "workers_idx": 0,         # 30
        "workers_custom": 40,
        "timeout_idx": 1,         # 4s
        "timeout_custom": 5.0,
        "neighbors": False,
        "config_url": "",         # Intentionally EMPTY — user pastes their own vless:// link!
        "topn_idx": 2,            # 50
        "topn_custom": 30,
        "min_speed_idx": 1,       # 1 Mbps
        "min_speed_custom": 3.5,
        "speed_url": "",
        "speed_size_idx": 2,      # 2 MB
        "speed_size_custom_mb": 2.0,
        "upload_test": False,
    }


def load_state():
    st = default_state()
    if CONFIG_FILE.exists():
        try:
            saved = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                st.update(saved)
        except Exception:
            pass
    return st


def save_state(st):
    try:
        CONFIG_FILE.write_text(json.dumps(st, indent=2, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def clear_screen():
    os.system("cls" if os.name == "nt" else "clear")


def drain_keys():
    if IS_WIN:
        while msvcrt.kbhit():
            msvcrt.getwch()
    else:
        try:
            fd = sys.stdin.fileno()
            if os.isatty(fd):
                while select.select([sys.stdin], [], [], 0)[0]:
                    os.read(fd, 64)
        except Exception:
            pass


def check_esc_pressed():
    """Non-blocking check if ESC was pressed during a scan (Windows + Linux/Ubuntu)."""
    if IS_WIN:
        while msvcrt.kbhit():
            ch = msvcrt.getwch()
            if ch in ("\x00", "\xe0"):
                if msvcrt.kbhit():
                    msvcrt.getwch()
                continue
            if ch in ("\x1b", "\x03"):
                return True
        return False
    else:
        try:
            fd = sys.stdin.fileno()
            if not os.isatty(fd):
                return False
            old = termios.tcgetattr(fd)
            try:
                tty.setcbreak(fd)
                if select.select([sys.stdin], [], [], 0)[0]:
                    data = os.read(fd, 8)
                    if data == b"\x1b" or b"\x03" in data:
                        return True
            finally:
                termios.tcsetattr(fd, termios.TCSADRAIN, old)
        except Exception:
            pass
        return False


def read_key():
    if IS_WIN:
        ch = msvcrt.getwch()
        if ch in ("\x00", "\xe0"):
            ch2 = msvcrt.getwch()
            return {"H": "UP", "P": "DOWN", "K": "LEFT", "M": "RIGHT"}.get(ch2, "")
        if ch == "\r":
            return "ENTER"
        if ch in ("\x1b", "\x03"):
            return "ESC"
        if ch == " ":
            return "SPACE"
        return ch.lower()
    else:
        fd = sys.stdin.fileno()
        if not os.isatty(fd):
            return input().strip().upper()
        old = termios.tcgetattr(fd)
        try:
            tty.setraw(fd)
            ch = os.read(fd, 1)
            if ch == b"\x1b":
                if select.select([sys.stdin], [], [], 0.04)[0]:
                    seq = os.read(fd, 2)
                    return {b"[A": "UP", b"[B": "DOWN", b"[D": "LEFT", b"[C": "RIGHT"}.get(seq, "ESC")
                return "ESC"
            if ch in (b"\r", b"\n"):
                return "ENTER"
            if ch == b"\x03":
                return "ESC"
            if ch == b" ":
                return "SPACE"
            return ch.decode("utf-8", "ignore").lower()
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, old)


def prompt_line(title, current_val="", hint="Press Enter to keep current, type '-' to clear"):
    print(f"\n  {CYAN}╭─ {BOLD}{title}{RESET}")
    if current_val:
        disp = current_val if len(current_val) <= 72 else current_val[:34] + "..." + current_val[-34:]
        print(f"  {CYAN}│{RESET}  {DIM}Current: {disp}{RESET}")
    print(f"  {CYAN}│{RESET}  {DIM}{hint}{RESET}")
    try:
        val = input(f"  {CYAN}╰▶ {WHITE}").strip()
        print(RESET, end="")
    except (EOFError, KeyboardInterrupt):
        return current_val
    if val == "-":
        return ""
    return val if val else current_val


def detect_isp():
    try:
        req = urllib.request.Request("http://ip-api.com/json/?fields=isp,org,countryCode", headers={"User-Agent": "curl/8.0"})
        with urllib.request.urlopen(req, timeout=2.2) as resp:
            d = json.loads(resp.read().decode("utf-8", "ignore"))
            isp = d.get("isp") or d.get("org") or "Direct"
            cc = d.get("countryCode") or ""
            return f"{isp} ({cc})" if cc else isp
    except Exception:
        return "Local Network"


def find_xray():
    candidates = [
        BUNDLE_DIR / XRAY_NAME,
        APP_DIR / XRAY_NAME,
        Path("/usr/local/bin/xray"),
        Path("/usr/bin/xray"),
    ]
    for p in candidates:
        if p.exists():
            if not IS_WIN:
                try:
                    os.chmod(p, 0o755)
                except Exception:
                    pass
            return p
    return None


def xray_version_str(xray_path):
    try:
        out = subprocess.check_output([str(xray_path), "version"], text=True, errors="replace", timeout=4)
        first = out.splitlines()[0] if out else "Xray"
        parts = first.split()
        return f"{parts[0]} {parts[1]}" if len(parts) >= 2 else first
    except Exception:
        return "Xray Core"


def parse_vless_uri(uri):
    raw = (uri or "").strip()
    if not raw:
        raise ValueError("Please paste your vless:// config link first.")
    u = urllib.parse.urlparse(raw)
    if u.scheme.lower() != "vless":
        raise ValueError("Config URL must start with vless://")
    uuid = u.username or ""
    if not uuid:
        raise ValueError("Missing UUID inside vless:// URL")
    port = u.port or 443
    qs = urllib.parse.parse_qs(u.query, keep_blank_values=True)

    def q(key, default=""):
        vals = qs.get(key)
        return urllib.parse.unquote(vals[0]) if vals else default

    alpn_raw = q("alpn", "h2")
    alpn = [a.strip() for a in alpn_raw.split(",") if a.strip()] if alpn_raw else ["h2"]
    pcs = q("pcs", "").replace(":", "").strip()
    vcn = q("vcn", "").strip()
    allow_insec = q("allowInsecure", "0").lower() in ("1", "true", "yes")

    return {
        "uuid": uuid,
        "orig_address": u.hostname or "",
        "port": port,
        "encryption": q("encryption", "none") or "none",
        "network": q("type", "xhttp") or "xhttp",
        "security": q("security", "tls") or "tls",
        "sni": q("sni", DEFAULT_SNI) or DEFAULT_SNI,
        "host": q("host", ""),
        "path": q("path", "/assets") or "/",
        "mode": q("mode", "auto") or "auto",
        "fp": q("fp", "firefox") or "firefox",
        "alpn": alpn,
        "pcs": pcs,
        "vcn": vcn,
        "allow_insecure": allow_insec,
    }


def build_vless_link(parsed, ip, sni_override, idx, mbps=None, ping_ms=0.0):
    sni = sni_override or parsed["sni"] or DEFAULT_SNI
    params = [
        ("encryption", parsed["encryption"]),
        ("type", parsed["network"]),
        ("security", parsed["security"]),
        ("sni", sni),
    ]
    if parsed["pcs"]:
        params.append(("pcs", parsed["pcs"]))
    elif parsed["vcn"]:
        params.append(("vcn", parsed["vcn"]))
    if parsed["alpn"]:
        params.append(("alpn", ",".join(parsed["alpn"])))
    if parsed["fp"]:
        params.append(("fp", parsed["fp"]))
    if parsed["host"]:
        params.append(("host", parsed["host"]))
    if parsed["path"]:
        params.append(("path", parsed["path"]))
    if parsed["network"] == "xhttp" and parsed["mode"]:
        params.append(("mode", parsed["mode"]))
    query = "&".join(f"{k}={urllib.parse.quote(str(v), safe='/,:')}" for k, v in params)
    if mbps is not None:
        tag = urllib.parse.quote(f"Fastly-{idx}-{mbps:.2f}Mbps-{int(ping_ms)}ms")
    else:
        tag = urllib.parse.quote(f"Fastly-{idx}-Ping-{int(ping_ms)}ms")
    return f"vless://{parsed['uuid']}@{ip}:{parsed['port']}?{query}#{tag}"


def make_outbound(tag, parsed, ip, sni_override):
    sni = sni_override or parsed["sni"] or DEFAULT_SNI
    tls = {"serverName": sni}
    if parsed["fp"]:
        tls["fingerprint"] = parsed["fp"]
    if parsed["alpn"]:
        tls["alpn"] = parsed["alpn"]
    if parsed["pcs"]:
        tls["pinnedPeerCertSha256"] = parsed["pcs"]
    elif parsed["vcn"]:
        tls["verifyPeerCertByName"] = parsed["vcn"]

    stream = {"network": parsed["network"], "security": parsed["security"], "tlsSettings": tls}
    if parsed["network"] == "xhttp":
        stream["xhttpSettings"] = {"host": parsed["host"], "path": parsed["path"], "mode": parsed["mode"]}
    elif parsed["network"] == "ws":
        stream["wsSettings"] = {"path": parsed["path"], "headers": {"Host": parsed["host"]}}

    return {
        "tag": tag,
        "protocol": "vless",
        "settings": {
            "vnext": [{
                "address": ip,
                "port": parsed["port"],
                "users": [{"id": parsed["uuid"], "encryption": parsed["encryption"]}],
            }]
        },
        "streamSettings": stream,
    }


def build_xray_config(parsed, sni_override, ip_port_pairs):
    inbounds, outbounds, rules = [], [], []
    for idx, (ip, port) in enumerate(ip_port_pairs):
        in_tag = f"in-{idx}"
        out_tag = f"out-{idx}"
        inbounds.append({"tag": in_tag, "listen": "127.0.0.1", "port": port, "protocol": "socks", "settings": {"udp": True}})
        outbounds.append(make_outbound(out_tag, parsed, ip, sni_override))
        rules.append({"type": "field", "inboundTag": [in_tag], "outboundTag": out_tag})
    return {"log": {"loglevel": "error"}, "inbounds": inbounds, "outbounds": outbounds, "routing": {"rules": rules}}


def pick_free_ports(count):
    socks, ports = [], []
    try:
        for _ in range(count):
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.bind(("127.0.0.1", 0))
            ports.append(s.getsockname()[1])
            socks.append(s)
    finally:
        for s in socks:
            s.close()
    return ports


def wait_for_xray(proc, port, cancel_ev, timeout=6.0):
    deadline = time.perf_counter() + timeout
    while time.perf_counter() < deadline:
        if cancel_ev.is_set() or proc.poll() is not None:
            return False
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                return True
        except OSError:
            time.sleep(0.1)
    return False


def get_effective_sni(st):
    if st["sni_mode"] == 1 and st["sni_custom"].strip():
        return st["sni_custom"].strip()
    return DEFAULT_SNI


def get_effective_count(st):
    val = COUNT_OPTS[st["count_idx"]][1]
    return max(1, int(st["count_custom"])) if val == -1 else val


def get_effective_workers(st):
    val = WORKER_OPTS[st["workers_idx"]][1]
    return max(1, min(150, int(st["workers_custom"]))) if val == -1 else val


def get_effective_timeout(st):
    val = TIMEOUT_OPTS[st["timeout_idx"]][1]
    return max(1.0, float(st["timeout_custom"])) if val == -1.0 else val


def get_effective_topn(st):
    val = TOPN_OPTS[st["topn_idx"]][1]
    return max(1, int(st["topn_custom"])) if val == -1 else val


def get_effective_min_speed(st):
    val = MINSPEED_OPTS[st["min_speed_idx"]][1]
    return max(0.0, float(st["min_speed_custom"])) if val == -1.0 else val


def get_effective_speed_bytes(st):
    val = SPEEDSIZE_OPTS[st["speed_size_idx"]][1]
    return max(65536, int(float(st["speed_size_custom_mb"]) * 1024 * 1024)) if val == -1 else val


def load_candidate_ips(st):
    count = get_effective_count(st)
    from_file = st["source_idx"] == 1
    cidrs = []
    if from_file and IPS_FILE.exists():
        cidrs = [
            l.strip()
            for l in IPS_FILE.read_text(encoding="utf-8").splitlines()
            if l.strip() and not l.strip().startswith("#")
        ]
    if not cidrs:
        cidrs = list(BUILTIN_RANDOM_CIDRS)

    all_ips = []
    seen = set()
    for entry in cidrs:
        try:
            if "/" in entry:
                net = ipaddress.ip_network(entry, strict=False)
                hosts = [str(ip) for ip in net.hosts()]
                if not from_file:
                    random.shuffle(hosts)
                for h in hosts:
                    if h not in seen:
                        seen.add(h)
                        all_ips.append(h)
            else:
                if entry not in seen:
                    seen.add(entry)
                    all_ips.append(entry)
        except Exception:
            continue

    if not from_file:
        random.shuffle(all_ips)
    return all_ips[:count], cidrs


def probe_real_ping(ip, port, timeout_s, cancel_ev):
    if cancel_ev.is_set():
        return (False, ip, 0.0, "cancelled")
    t0 = time.perf_counter()
    try:
        p = subprocess.Popen(
            [
                CURL_BIN, "-sS", "-m", str(timeout_s),
                "--socks5-hostname", f"127.0.0.1:{port}",
                "-w", " %{http_code}",
                "http://www.gstatic.com/generate_204",
            ],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, errors="replace",
        )
        with _PROCS_LOCK:
            _ACTIVE_PROCS.add(p)
        try:
            while p.poll() is None:
                if cancel_ev.is_set():
                    p.kill()
                    return (False, ip, 0.0, "cancelled")
                if time.perf_counter() - t0 > timeout_s + 2.0:
                    p.kill()
                    return (False, ip, (time.perf_counter() - t0) * 1000.0, "timeout")
                time.sleep(0.05)
            out, err_s = p.communicate(timeout=1)
        finally:
            with _PROCS_LOCK:
                _ACTIVE_PROCS.discard(p)

        ping_ms = (time.perf_counter() - t0) * 1000.0
        code = (out or "").strip().split()[-1] if (out or "").strip() else "000"
        if code == "204":
            return (True, ip, ping_ms, "healthy")
        err = (err_s or "").strip().splitlines()[-1] if err_s else f"HTTP {code}"
        return (False, ip, ping_ms, err[:38])
    except Exception as exc:
        return (False, ip, (time.perf_counter() - t0) * 1000.0, str(exc)[:38])


def phase2_speed_single(xray, parsed, sni_override, ip, dl_bytes_req, speed_url, do_upload, cancel_ev):
    if cancel_ev.is_set():
        return (False, 0.0, 0.0, 0, "cancelled")
    port = pick_free_ports(1)[0]
    cfg = build_xray_config(parsed, sni_override, [(ip, port)])
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as tf:
        json.dump(cfg, tf)
        cfg_path = tf.name

    proc = subprocess.Popen([str(xray), "run", "-c", cfg_path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    with _PROCS_LOCK:
        _ACTIVE_PROCS.add(proc)
        _ACTIVE_TMP_FILES.add(cfg_path)

    if not wait_for_xray(proc, port, cancel_ev, timeout=5.0):
        try:
            proc.kill()
        except Exception:
            pass
        with _PROCS_LOCK:
            _ACTIVE_PROCS.discard(proc)
            _ACTIVE_TMP_FILES.discard(cfg_path)
        try:
            os.remove(cfg_path)
        except Exception:
            pass
        return (False, 0.0, 0.0, 0, "cancelled" if cancel_ev.is_set() else "xray failed")

    url = speed_url.strip() if speed_url.strip() else f"https://speed.cloudflare.com/__down?bytes={dl_bytes_req}"
    try:
        cp = subprocess.Popen(
            [
                CURL_BIN, "-sS", "-m", "12",
                "--socks5-hostname", f"127.0.0.1:{port}",
                "-o", NULL_DEV,
                "-w", "%{http_code} %{size_download} %{speed_download} %{time_total}",
                url,
            ],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, errors="replace",
        )
        with _PROCS_LOCK:
            _ACTIVE_PROCS.add(cp)
        t0 = time.perf_counter()
        try:
            while cp.poll() is None:
                if cancel_ev.is_set():
                    cp.kill()
                    return (False, 0.0, 0.0, 0, "cancelled")
                if time.perf_counter() - t0 > 15.0:
                    cp.kill()
                    return (False, 0.0, 0.0, 0, "timeout")
                time.sleep(0.05)
            out, err_s = cp.communicate(timeout=1)
        finally:
            with _PROCS_LOCK:
                _ACTIVE_PROCS.discard(cp)

        parts = (out or "").strip().split()
        if len(parts) >= 3 and parts[0] == "200":
            dl_got = int(float(parts[1]))
            dl_mbps = (float(parts[2]) * 8.0) / 1_000_000.0
            if dl_got <= 0:
                return (False, 0.0, 0.0, 0, "0 KB downloaded")

            up_mbps = 0.0
            if do_upload and not cancel_ev.is_set():
                payload = b"0" * (256 * 1024)
                pu = subprocess.run(
                    [
                        CURL_BIN, "-sS", "-m", "8",
                        "--socks5-hostname", f"127.0.0.1:{port}",
                        "-o", NULL_DEV, "-X", "POST", "--data-binary", "@-",
                        "-w", "%{http_code} %{speed_upload}",
                        "https://speed.cloudflare.com/__up",
                    ],
                    input=payload, capture_output=True, timeout=11,
                )
                up_parts = pu.stdout.decode("utf-8", "ignore").strip().split()
                if len(up_parts) >= 2 and up_parts[0] == "200":
                    up_mbps = (float(up_parts[1]) * 8.0) / 1_000_000.0
            return (True, dl_mbps, up_mbps, dl_got, "ok")

        err = (err_s or "").strip().splitlines()[-1] if err_s else "no response"
        return (False, 0.0, 0.0, 0, err[:42])
    except Exception as exc:
        return (False, 0.0, 0.0, 0, str(exc)[:42])
    finally:
        try:
            proc.terminate()
            proc.wait(timeout=1.5)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        with _PROCS_LOCK:
            _ACTIVE_PROCS.discard(proc)
            _ACTIVE_TMP_FILES.discard(cfg_path)
        try:
            os.remove(cfg_path)
        except Exception:
            pass


def make_bar(cur, tot, width=22):
    frac = min(1.0, max(0.0, cur / max(1, tot)))
    filled = int(frac * width)
    return f"{MINT}{'█' * filled}{DIM}{'░' * (width - filled)}{RESET}"


def make_speed_bar(mbps, max_mbps=25.0, width=10):
    frac = min(1.0, max(0.0, mbps / max_mbps))
    filled = max(1, int(frac * width)) if mbps > 0 else 0
    col = MINT if mbps >= 10 else (CYAN if mbps >= 4 else GOLD)
    return f"{col}{'█' * filled}{DIM}{'·' * (width - filled)}{RESET}"


def run_scan(st, xray, ver_str):
    global _ACTIVE_SAVE_CB
    clear_screen()
    try:
        parsed = parse_vless_uri(st["config_url"])
    except Exception as e:
        print(f"\n  {CORAL}╭─ Error ─────────────────────────────────────────────────────────────╮{RESET}")
        print(f"  {CORAL}│{RESET}  {WHITE}{e}{RESET}")
        print(f"  {CORAL}╰─────────────────────────────────────────────────────────────────────╯{RESET}")
        if "--auto" not in sys.argv:
            input(f"\n  {DIM}Press Enter to go back...{RESET}")
        return "BACK"

    sni = get_effective_sni(st)
    workers = get_effective_workers(st)
    timeout_s = get_effective_timeout(st)
    top_n = get_effective_topn(st)
    min_speed = get_effective_min_speed(st)
    dl_bytes_req = get_effective_speed_bytes(st)
    do_upload = bool(st["upload_test"])
    do_neighbors = bool(st["neighbors"])
    candidates, cidrs = load_candidate_ips(st)

    total_all = len(candidates)
    started_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    ts_tag = datetime.now().strftime("%Y%m%d-%H%M%S")
    out_report = APP_DIR / f"FastlyResult-{ts_tag}.txt"
    out_links = APP_DIR / f"FastlyLinks-{ts_tag}.txt"
    out_latest = APP_DIR / "fastly_results.txt"

    healthy_map = {}
    p2_rows = []
    probed = 0
    save_lock = threading.Lock()

    def flush_to_disk():
        with save_lock:
            healthy_sorted = sorted(healthy_map.items(), key=lambda x: x[1])
            passed = [r for r in p2_rows if r[4] == "ok"]
            passed.sort(key=lambda x: (-x[2], x[1]))

            # Build links: Phase 2 speed-ranked first, OR Phase 1 healthy ping links immediately from ping #1!
            if passed:
                links = [build_vless_link(parsed, r[0], sni, i, r[2], r[1]) for i, r in enumerate(passed[:100], 1)]
            else:
                links = [build_vless_link(parsed, ip, sni, i, None, ping) for i, (ip, ping) in enumerate(healthy_sorted[:100], 1)]

            if links:
                txt = "\n".join(links) + "\n"
                out_links.write_text(txt, encoding="utf-8")
                out_latest.write_text(txt, encoding="utf-8")

            rep = [
                "╔══════════════════════════════════════════════════════════════════════════════╗",
                f"║  FASTLY EDGE SCANNER {VERSION:<55s} ║",
                "╚══════════════════════════════════════════════════════════════════════════════╝",
                f"Started : {started_str}",
                f"Updated : {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
                f"SNI     : {sni}  |  Host: {parsed['host']}  |  ALPN: {','.join(parsed['alpn'])}  |  FP: {parsed['fp']}",
                f"Source  : {SOURCE_OPTS[st['source_idx']]} ({len(cidrs)} ranges, {probed}/{total_all} probed)",
                "",
                f"── PHASE 1: REAL CONFIG PING ({len(healthy_sorted)} healthy / {probed} probed) ──",
                f"  {'ENDPOINT':22s}  {'PING(ms)':>10s}   STATUS",
                "  " + "─" * 46,
            ]
            for ip, ping in healthy_sorted:
                rep.append(f"  {ip + ':' + str(parsed['port']):22s}  {ping:10.1f}   healthy")
            rep += [
                "",
                f"── PHASE 2: SEQUENTIAL SPEED VALIDATION ({len(p2_rows)} tested | {len(passed)} passed >= {min_speed:.1f} Mbps) ──",
                f"  {'ENDPOINT':22s}  {'SPEED':>11s}  {'UPLOAD':>10s}  {'SIZE':>9s}  {'PING':>7s}  {'STATUS':6s}  NOTE",
                "  " + "─" * 88,
            ]
            for ip, ping, mbps, up_mbps, st_txt, note, dl_got in p2_rows:
                sp_s = f"{mbps:.2f} Mbps" if mbps > 0 else "—"
                up_s = f"{up_mbps:.1f} Mbps" if up_mbps > 0 else "—"
                rep.append(
                    f"  {ip + ':' + str(parsed['port']):22s}  {sp_s:>11s}  {up_s:>10s}  {dl_got // 1024:6d} KB  {int(ping):5d}ms  {st_txt:6s}  {note}"
                )
            out_report.write_text("\n".join(rep) + "\n", encoding="utf-8")

    _ACTIVE_SAVE_CB = flush_to_disk
    # Create report immediately so user sees live save from second 0!
    flush_to_disk()

    # Header card
    print(f"  {TEAL}╔══════════════════════════════════════════════════════════════════════════════╗{RESET}")
    print(f"  {TEAL}║{RESET}  {CYAN}{BOLD}⚡ FASTLY EDGE SCANNER{RESET} {DIM}{VERSION}{RESET}   {VIOLET}│{RESET}   {MINT}Auto-Save: LIVE{RESET}   {VIOLET}│{RESET}   {GOLD}ESC: Cancel{RESET}  {TEAL}║{RESET}")
    print(f"  {TEAL}╠══════════════════════════════════════════════════════════════════════════════╣{RESET}")
    print(f"  {TEAL}║{RESET}  {GRAY}Core  :{RESET} {WHITE}{ver_str:<26s}{RESET} {GRAY}Source :{RESET} {CYAN}{SOURCE_OPTS[st['source_idx']]} ({total_all} IPs){RESET}")
    print(f"  {TEAL}║{RESET}  {GRAY}SNI   :{RESET} {MINT}{sni:<26s}{RESET} {GRAY}Host   :{RESET} {WHITE}{parsed['host'][:34]}{RESET}")
    print(f"  {TEAL}║{RESET}  {GRAY}Mode  :{RESET} {WHITE}{parsed['network']}/{parsed['mode']} ({','.join(parsed['alpn'])}, {parsed['fp']}){RESET}   {GRAY}Min:{RESET} {GOLD}{min_speed:.1f} Mbps{RESET}  {GRAY}Size:{RESET} {GOLD}{dl_bytes_req // 1024} KB{RESET}")
    print(f"  {TEAL}╚══════════════════════════════════════════════════════════════════════════════╝{RESET}")
    print(f"  {DIM}Live files: {out_report.name}  &  {out_links.name}{RESET}")

    if IS_WIN:
        try:
            routes = subprocess.check_output(["route", "print", "0.0.0.0"], text=True, errors="ignore")
            if "172.18.0.1" in routes:
                print(f"  {GOLD}▲ Note: v2rayN TUN is active — turn OFF Enable Tun for maximum speed accuracy.{RESET}")
        except Exception:
            pass
    print("", flush=True)

    # ===================== PHASE 1: REAL CONFIG PING =====================
    print(f"  {VIOLET}╭─ PHASE 1 / 2 ── Real Xray Config Ping ({total_all} IPs, {workers} workers) ────────────╮{RESET}", flush=True)
    print(f"  {VIOLET}│{RESET}  {DIM}Every healthy ping is saved to disk immediately. Press [ESC] anytime to stop.{RESET}", flush=True)
    print(f"  {VIOLET}╰──────────────────────────────────────────────────────────────────────────────╯{RESET}\n", flush=True)

    cancel_p1 = threading.Event()
    neighbor_queue = []
    tested_set = set(candidates)
    drain_keys()

    def esc_watcher(ev):
        while not ev.is_set():
            if check_esc_pressed():
                ev.set()
                break
            time.sleep(0.06)

    watcher1 = threading.Thread(target=esc_watcher, args=(cancel_p1,), daemon=True)
    if "--auto" not in sys.argv:
        watcher1.start()

    def run_p1_batch(batch_ips):
        nonlocal probed
        if cancel_p1.is_set():
            return
        ports = pick_free_ports(len(batch_ips))
        pairs = list(zip(batch_ips, ports))
        cfg = build_xray_config(parsed, sni, pairs)
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as tf:
            json.dump(cfg, tf)
            cfg_path = tf.name

        proc = subprocess.Popen([str(xray), "run", "-c", cfg_path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        with _PROCS_LOCK:
            _ACTIVE_PROCS.add(proc)
            _ACTIVE_TMP_FILES.add(cfg_path)

        if not wait_for_xray(proc, ports[-1], cancel_p1, timeout=7.0):
            try:
                proc.kill()
            except Exception:
                pass
            with _PROCS_LOCK:
                _ACTIVE_PROCS.discard(proc)
                _ACTIVE_TMP_FILES.discard(cfg_path)
            try:
                os.remove(cfg_path)
            except Exception:
                pass
            return

        try:
            with concurrent.futures.ThreadPoolExecutor(max_workers=len(batch_ips)) as ex:
                futs = [ex.submit(probe_real_ping, ip, port, timeout_s, cancel_p1) for ip, port in pairs]
                for fut in concurrent.futures.as_completed(futs):
                    ok, ip, ping_ms, note = fut.result()
                    if note == "cancelled":
                        continue
                    probed += 1
                    pct = min(100, int(probed * 100 / max(1, total_all)))
                    bar = make_bar(probed, total_all, 16)
                    if ok:
                        healthy_map[ip] = ping_ms
                        flush_to_disk()  # Instant save from ping #1!
                        p_col = MINT if ping_ms < 320 else (CYAN if ping_ms < 600 else GOLD)
                        print(
                            f"  {bar} {WHITE}{pct:3d}%{RESET}  {MINT}● HIT{RESET}   {WHITE}{BOLD}{ip + ':' + str(parsed['port']):20s}{RESET}  "
                            f"{p_col}{ping_ms:5.0f}ms{RESET}  {DIM}(saved: {len(healthy_map)}){RESET}",
                            flush=True,
                        )
                        if do_neighbors:
                            try:
                                base_int = int(ipaddress.IPv4Address(ip))
                                for d in (-2, -1, 1, 2):
                                    nb = str(ipaddress.IPv4Address(base_int + d))
                                    if nb not in tested_set and not nb.endswith((".0", ".255")):
                                        tested_set.add(nb)
                                        neighbor_queue.append(nb)
                            except Exception:
                                pass
                    else:
                        print(
                            f"  {DIM}{probed:4d}/{total_all} ({pct:3d}%)  · miss  {ip + ':' + str(parsed['port']):20s}  {note}{RESET}",
                            flush=True,
                        )
        finally:
            try:
                proc.terminate()
                proc.wait(timeout=1.5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
            with _PROCS_LOCK:
                _ACTIVE_PROCS.discard(proc)
                _ACTIVE_TMP_FILES.discard(cfg_path)
            try:
                os.remove(cfg_path)
            except Exception:
                pass

    try:
        for start in range(0, total_all, workers):
            if cancel_p1.is_set():
                break
            run_p1_batch(candidates[start:start + workers])
        if do_neighbors and neighbor_queue and not cancel_p1.is_set():
            print(f"\n  {CYAN}✦ Neighbor Scan: probing {len(neighbor_queue)} nearby IPs...{RESET}", flush=True)
            total_all += len(neighbor_queue)
            for start in range(0, len(neighbor_queue), workers):
                if cancel_p1.is_set():
                    break
                run_p1_batch(neighbor_queue[start:start + workers])
    except KeyboardInterrupt:
        cancel_p1.set()

    p1_was_cancelled = cancel_p1.is_set()
    cancel_p1.set()
    flush_to_disk()
    healthy_p1 = sorted(healthy_map.items(), key=lambda x: x[1])

    best_ping_txt = f"{healthy_p1[0][1]:.0f}ms" if healthy_p1 else "—"
    print(f"\n  {TEAL}╭─ Phase 1 Summary ────────────────────────────────────────────────────────────╮{RESET}")
    print(f"  {TEAL}│{RESET}  Probed: {WHITE}{probed}{RESET}   │   Healthy: {MINT}{BOLD}{len(healthy_p1)}{RESET}   │   Best Ping: {CYAN}{best_ping_txt}{RESET}   │   Saved: {MINT}✓{RESET}")
    print(f"  {TEAL}╰──────────────────────────────────────────────────────────────────────────────╯{RESET}\n", flush=True)

    if not healthy_p1:
        _ACTIVE_SAVE_CB = None
        print(f"  {CORAL}No healthy IPs found in Phase 1. Saved report: {out_report.name}{RESET}")
        if "--auto" not in sys.argv:
            input(f"\n  {DIM}Press Enter or ESC to return...{RESET}")
        return "BACK"

    if p1_was_cancelled and "--auto" not in sys.argv:
        drain_keys()
        print(f"  {GOLD}Phase 1 cancelled by ESC.{RESET}")
        print(f"  {MINT}[ENTER]{RESET} Continue to Phase 2 with {len(healthy_p1)} healthy IPs   {DIM}|{RESET}   {CORAL}[ESC]{RESET} Back to settings")
        while True:
            k = read_key()
            if k == "ESC":
                _ACTIVE_SAVE_CB = None
                return "BACK"
            if k == "ENTER":
                print("")
                break

    # ===================== PHASE 2: SEQUENTIAL 1-BY-1 SPEED =====================
    p2_targets = healthy_p1 if top_n == 0 else healthy_p1[:top_n]
    print(f"  {CYAN}╭─ PHASE 2 / 2 ── Sequential 1-by-1 Speed Test ({len(p2_targets)} IPs • {dl_bytes_req // 1024} KB • Min {min_speed:.1f} Mbps) ─╮{RESET}", flush=True)
    print(f"  {CYAN}│{RESET}  {DIM}Dedicated Xray instance per IP • Auto-saves every result • Press [ESC] to cancel{RESET}", flush=True)
    print(f"  {CYAN}╰──────────────────────────────────────────────────────────────────────────────╯{RESET}\n", flush=True)
    print(f"  {GRAY}{'#':>3s}  {'ENDPOINT':20s}  {'BAR':10s}  {'DOWNLOAD':>10s}  {'UPLOAD':>9s}  {'PING':>6s}  STATUS{RESET}", flush=True)
    print(f"  {DIM}{'─' * 82}{RESET}", flush=True)

    cancel_p2 = threading.Event()
    drain_keys()
    watcher2 = threading.Thread(target=esc_watcher, args=(cancel_p2,), daemon=True)
    if "--auto" not in sys.argv:
        watcher2.start()

    try:
        for idx, (ip, p1_ping) in enumerate(p2_targets, 1):
            if cancel_p2.is_set():
                break
            ok, mbps, up_mbps, dl_got, note = phase2_speed_single(
                xray, parsed, sni, ip, dl_bytes_req, st["speed_url"], do_upload, cancel_p2
            )
            if note == "cancelled":
                break
            if ok and mbps >= min_speed:
                p2_rows.append((ip, p1_ping, mbps, up_mbps, "ok", "—", dl_got))
                flush_to_disk()
                sbar = make_speed_bar(mbps)
                up_s = f"{up_mbps:4.1f} Mbps" if up_mbps > 0 else "—"
                print(
                    f"  {WHITE}{idx:3d}{RESET}  {WHITE}{BOLD}{ip + ':' + str(parsed['port']):20s}{RESET}  {sbar}  "
                    f"{MINT}{BOLD}{mbps:5.2f} Mbps{RESET}  {CYAN}{up_s:>9s}{RESET}  {GRAY}{int(p1_ping):4d}ms{RESET}  {MINT}✓ PASS{RESET}",
                    flush=True,
                )
            elif ok:
                err_msg = f"below {min_speed:.1f} Mbps"
                p2_rows.append((ip, p1_ping, mbps, up_mbps, "slow", err_msg, dl_got))
                flush_to_disk()
                sbar = make_speed_bar(mbps)
                print(
                    f"  {DIM}{idx:3d}{RESET}  {GRAY}{ip + ':' + str(parsed['port']):20s}{RESET}  {sbar}  "
                    f"{GOLD}{mbps:5.2f} Mbps{RESET}  {DIM}{'—':>9s}{RESET}  {DIM}{int(p1_ping):4d}ms{RESET}  {GOLD}▼ SLOW{RESET}",
                    flush=True,
                )
            else:
                p2_rows.append((ip, p1_ping, 0.0, 0.0, "fail", note, 0))
                flush_to_disk()
                print(
                    f"  {DIM}{idx:3d}  {ip + ':' + str(parsed['port']):20s}  {'·' * 10}  {'—':>10s}  {'—':>9s}  {int(p1_ping):4d}ms{RESET}  {CORAL}✕ {note[:24]}{RESET}",
                    flush=True,
                )
    except KeyboardInterrupt:
        cancel_p2.set()

    was_p2_cancelled = cancel_p2.is_set()
    cancel_p2.set()
    flush_to_disk()
    _ACTIVE_SAVE_CB = None

    passed = sorted([r for r in p2_rows if r[4] == "ok"], key=lambda x: (-x[2], x[1]))
    print(f"\n  {MINT}╔══════════════════════════════════════════════════════════════════════════════╗{RESET}")
    hdr_note = " (Stopped early — saved!)" if was_p2_cancelled else " (Complete!)"
    print(f"  {MINT}║{RESET}  {BOLD}{WHITE}🏆 TOP WORKING FASTLY IPs — {len(passed)} passed / {len(p2_rows)} tested{hdr_note}{RESET}")
    print(f"  {MINT}╚══════════════════════════════════════════════════════════════════════════════╝{RESET}\n")

    for i, (ip, ping, mbps, up_mbps, _st, _note, dl_got) in enumerate(passed[:20], 1):
        up_t = f"  │  Up {up_mbps:.1f} Mbps" if up_mbps > 0 else ""
        print(
            f"  {GOLD}{i:2d}.{RESET} {WHITE}{BOLD}{ip:16s}{RESET}  {make_speed_bar(mbps)}  "
            f"{MINT}{BOLD}{mbps:6.2f} Mbps{RESET}{CYAN}{up_t}{RESET}  {DIM}│  Ping {int(ping)}ms  │  {dl_got // 1024} KB{RESET}"
        )

    print(f"\n  {CYAN}▸ VLESS Links :{RESET} {WHITE}{out_links}{RESET}")
    print(f"  {CYAN}▸ Latest Links:{RESET} {WHITE}{out_latest}{RESET}")
    print(f"  {CYAN}▸ Full Report :{RESET} {WHITE}{out_report}{RESET}")

    if "--auto" not in sys.argv:
        drain_keys()
        print(f"\n  {DIM}Press [ESC] to go back to settings or [ENTER] for Main Menu...{RESET}")
        k = read_key()
        return "BACK" if k == "ESC" else "MENU"
    return "MENU"


# ==============================================================================
#  ORIGINAL MODERN TUI SCREENS
# ==============================================================================

HEADER_ART = f"""
  {TEAL}╔══════════════════════════════════════════════════════════════════════════╗{RESET}
  {TEAL}║{RESET}   {CYAN}{BOLD}⚡  F A S T L Y   E D G E   S C A N N E R{RESET}   {VIOLET}◈{RESET}   {MINT}{BOLD}A L P H A   E D I T I O N{RESET}   {TEAL}║{RESET}
  {TEAL}║{RESET}   {DIM}Built for VLESS + XHTTP + TLS (Port 443)  •  Windows & Linux/Ubuntu x64{RESET}  {TEAL}║{RESET}
  {TEAL}╚══════════════════════════════════════════════════════════════════════════╝{RESET}
"""


def fmt_pills(options, selected_idx, custom_hint=""):
    parts = []
    for i, label in enumerate(options):
        lbl = f"{label} ({custom_hint})" if (i == selected_idx and label == "Custom" and custom_hint) else label
        if i == selected_idx:
            parts.append(f"{BG_PILL}{MINT}{BOLD} {lbl} {RESET}")
        else:
            parts.append(f"{GRAY}{lbl}{RESET}")
    return f" {DIM}·{RESET} ".join(parts)


def draw_breadcrumb(step):
    s1 = f"{BG_PILL}{MINT}{BOLD} 1. Target & SNI {RESET}" if step == 1 else f"{DIM} 1. Target & SNI {RESET}"
    s2 = f"{BG_PILL}{CYAN}{BOLD} 2. Config & Speed {RESET}" if step == 2 else f"{DIM} 2. Config & Speed {RESET}"
    s3 = f"{DIM} 3. Live Scan {RESET}"
    print(f"\n  {s1}  {VIOLET}──▶{RESET}  {s2}  {VIOLET}──▶{RESET}  {s3}")
    print(f"  {DIM}{'─' * 76}{RESET}\n")


def screen_step1(st, isp_str):
    row = 0
    total_rows = 6
    while True:
        clear_screen()
        print(f"\n  {CYAN}{BOLD}⚡ Fastly Edge Scanner{RESET}   {DIM}│   ISP: {isp_str}{RESET}")
        draw_breadcrumb(1)

        sni_opts = [f"Default ({DEFAULT_SNI})", "Custom"]
        sni_hint = st["sni_custom"] if st["sni_custom"] else "Space/Enter to type"
        rows = [
            ("IP Source", fmt_pills(SOURCE_OPTS, st["source_idx"]), "Random = built-in Fastly ranges  •  From File = reads ips.txt next to exe"),
            ("SNI", fmt_pills(sni_opts, st["sni_mode"], sni_hint), f"Leave Default ({DEFAULT_SNI}) or pick Custom to enter any SNI"),
            ("IP Count", fmt_pills([o[0] for o in COUNT_OPTS], st["count_idx"], str(st["count_custom"])), "Maximum number of IPs to test in Phase 1"),
            ("Workers", fmt_pills([o[0] for o in WORKER_OPTS], st["workers_idx"], str(st["workers_custom"])), "Parallel Xray probes in Phase 1"),
            ("Timeout", fmt_pills([o[0] for o in TIMEOUT_OPTS], st["timeout_idx"], f"{st['timeout_custom']}s"), "Per-IP ping timeout in Phase 1"),
            ("Neighbors", f"{MINT}{BOLD}● ON{RESET}" if st["neighbors"] else f"{CORAL}{BOLD}○ OFF{RESET}", "Probe nearby IPs (±2) around every healthy hit (Space/Arrows toggle)"),
        ]

        for i, (label, val, desc) in enumerate(rows):
            if i == row:
                print(f"  {MINT}▌{RESET} {CYAN}{BOLD}{label:11s}{RESET} {val}")
                print(f"  {MINT}▌{RESET}             {DIM}{desc}{RESET}\n")
            else:
                print(f"    {GRAY}{label:11s}{RESET} {val}")
                print(f"                {DIM}{desc}{RESET}\n")

        print(f"  {DIM}{'─' * 76}{RESET}")
        print(f"  {CYAN}↑/↓{RESET} {DIM}Move   {CYAN}←/→{RESET} {DIM}Switch   {CYAN}Space{RESET} {DIM}Edit/Toggle   {MINT}Enter{RESET} {DIM}Next Step   {CORAL}Esc{RESET} {DIM}Back{RESET}")

        k = read_key()
        if k == "UP":
            row = (row - 1) % total_rows
        elif k == "DOWN":
            row = (row + 1) % total_rows
        elif k in ("LEFT", "RIGHT"):
            d = -1 if k == "LEFT" else 1
            if row == 0:
                st["source_idx"] = (st["source_idx"] + d) % len(SOURCE_OPTS)
            elif row == 1:
                st["sni_mode"] = (st["sni_mode"] + d) % 2
            elif row == 2:
                st["count_idx"] = (st["count_idx"] + d) % len(COUNT_OPTS)
            elif row == 3:
                st["workers_idx"] = (st["workers_idx"] + d) % len(WORKER_OPTS)
            elif row == 4:
                st["timeout_idx"] = (st["timeout_idx"] + d) % len(TIMEOUT_OPTS)
            elif row == 5:
                st["neighbors"] = not st["neighbors"]
        elif k == "SPACE":
            if row == 1 and st["sni_mode"] == 1:
                st["sni_custom"] = prompt_line("Custom SNI Domain", st["sni_custom"])
            elif row == 2 and COUNT_OPTS[st["count_idx"]][1] == -1:
                v = prompt_line("Custom IP Count (e.g. 800)", str(st["count_custom"]))
                if v.isdigit():
                    st["count_custom"] = int(v)
            elif row == 3 and WORKER_OPTS[st["workers_idx"]][1] == -1:
                v = prompt_line("Custom Workers (10..120)", str(st["workers_custom"]))
                if v.isdigit():
                    st["workers_custom"] = int(v)
            elif row == 4 and TIMEOUT_OPTS[st["timeout_idx"]][1] == -1.0:
                v = prompt_line("Custom Timeout in seconds (e.g. 5)", str(st["timeout_custom"]))
                try:
                    st["timeout_custom"] = float(v)
                except ValueError:
                    pass
            elif row == 5:
                st["neighbors"] = not st["neighbors"]
        elif k == "ENTER":
            if row == 1 and st["sni_mode"] == 1 and not st["sni_custom"].strip():
                st["sni_custom"] = prompt_line("Custom SNI Domain", st["sni_custom"])
                continue
            save_state(st)
            return True
        elif k in ("ESC", "q"):
            return False


def screen_step2(st, isp_str):
    row = 0
    total_rows = 6
    while True:
        clear_screen()
        print(f"\n  {CYAN}{BOLD}⚡ Fastly Edge Scanner{RESET}   {DIM}│   ISP: {isp_str}{RESET}")
        draw_breadcrumb(2)

        raw_cfg = st["config_url"].strip()
        if not raw_cfg:
            cfg_disp = f"{GOLD}(Empty — press Space or Enter to paste your vless:// link){RESET}"
        else:
            short = raw_cfg if len(raw_cfg) <= 58 else raw_cfg[:26] + " ... " + raw_cfg[-26:]
            cfg_disp = f"{MINT}{short}{RESET}"

        sp_url_disp = f"{WHITE}{st['speed_url']}{RESET}" if st["speed_url"] else f"{DIM}Default (speed.cloudflare.com){RESET}"
        rows = [
            ("VLESS Link", cfg_disp, "Paste YOUR vless:// XHTTP/TLS config (UUID, Host, PCS/VCN, Path auto-parsed)"),
            ("Top N", fmt_pills([o[0] for o in TOPN_OPTS], st["topn_idx"], str(st["topn_custom"])), "How many fastest-ping Phase 1 IPs to speed-test in Phase 2"),
            ("Min Speed", fmt_pills([o[0] for o in MINSPEED_OPTS], st["min_speed_idx"], f"{st['min_speed_custom']} Mbps"), "Only mark IPs meeting this download speed as PASS"),
            ("Speed URL", sp_url_disp, "Optional custom download test URL (Space to edit)"),
            ("Test Size", fmt_pills([o[0] for o in SPEEDSIZE_OPTS], st["speed_size_idx"], f"{st['speed_size_custom_mb']} MB"), "Download test size per IP in Phase 2"),
            ("Upload Test", f"{MINT}{BOLD}● ON{RESET}" if st["upload_test"] else f"{CORAL}{BOLD}○ OFF{RESET}", "Also measure upload speed in Phase 2 (Space/Arrows toggle)"),
        ]

        for i, (label, val, desc) in enumerate(rows):
            if i == row:
                print(f"  {CYAN}▌{RESET} {MINT}{BOLD}{label:11s}{RESET} {val}")
                print(f"  {CYAN}▌{RESET}             {DIM}{desc}{RESET}\n")
            else:
                print(f"    {GRAY}{label:11s}{RESET} {val}")
                print(f"                {DIM}{desc}{RESET}\n")

        print(f"  {DIM}{'─' * 76}{RESET}")
        print(f"  {CYAN}↑/↓{RESET} {DIM}Move   {CYAN}←/→{RESET} {DIM}Switch   {CYAN}Space{RESET} {DIM}Paste/Edit   {MINT}Enter{RESET} {DIM}Start Scan   {CORAL}Esc{RESET} {DIM}Previous Step{RESET}")

        k = read_key()
        if k == "UP":
            row = (row - 1) % total_rows
        elif k == "DOWN":
            row = (row + 1) % total_rows
        elif k in ("LEFT", "RIGHT"):
            d = -1 if k == "LEFT" else 1
            if row == 1:
                st["topn_idx"] = (st["topn_idx"] + d) % len(TOPN_OPTS)
            elif row == 2:
                st["min_speed_idx"] = (st["min_speed_idx"] + d) % len(MINSPEED_OPTS)
            elif row == 4:
                st["speed_size_idx"] = (st["speed_size_idx"] + d) % len(SPEEDSIZE_OPTS)
            elif row == 5:
                st["upload_test"] = not st["upload_test"]
        elif k == "SPACE":
            if row == 0:
                st["config_url"] = prompt_line("Paste Your VLESS Config URL (vless://...)", st["config_url"])
            elif row == 1 and TOPN_OPTS[st["topn_idx"]][1] == -1:
                v = prompt_line("Custom Top N", str(st["topn_custom"]))
                if v.isdigit():
                    st["topn_custom"] = int(v)
            elif row == 2 and MINSPEED_OPTS[st["min_speed_idx"]][1] == -1.0:
                v = prompt_line("Custom Min Speed (Mbps)", str(st["min_speed_custom"]))
                try:
                    st["min_speed_custom"] = float(v)
                except ValueError:
                    pass
            elif row == 3:
                st["speed_url"] = prompt_line("Custom Speed Test URL (or '-' for default)", st["speed_url"])
            elif row == 4 and SPEEDSIZE_OPTS[st["speed_size_idx"]][1] == -1:
                v = prompt_line("Custom Speed Size in MB (e.g. 3.5)", str(st["speed_size_custom_mb"]))
                try:
                    st["speed_size_custom_mb"] = float(v)
                except ValueError:
                    pass
            elif row == 5:
                st["upload_test"] = not st["upload_test"]
        elif k == "ENTER":
            if not st["config_url"].strip():
                st["config_url"] = prompt_line("Paste Your VLESS Config URL (vless://...)", st["config_url"])
                if not st["config_url"].strip():
                    continue
            save_state(st)
            return True
        elif k == "ESC":
            save_state(st)
            return False


def screen_about():
    clear_screen()
    print(HEADER_ART)
    print(f"  {TEAL}╭─ About Fastly Edge Scanner ──────────────────────────────────────────────╮{RESET}")
    print(f"  {TEAL}│{RESET}  {MINT}• Designed specifically for VLESS + XHTTP + TLS on Port 443 (Fastly CDN).{RESET}")
    print(f"  {TEAL}│{RESET}  {WHITE}• Standalone Windows & Ubuntu/Linux x64 binary — zero Python required.{RESET}")
    print(f"  {TEAL}│{RESET}  {WHITE}• Bundled Xray 26+ core with native PCS / VCN / XHTTP support.{RESET}")
    print(f"  {TEAL}│{RESET}  {WHITE}• Phase 1: Parallel real Xray config ping across Random or ips.txt ranges.{RESET}")
    print(f"  {TEAL}│{RESET}  {WHITE}• Phase 2: Sequential 1-by-1 speed validation with live visual speed bars.{RESET}")
    print(f"  {TEAL}│{RESET}  {WHITE}• Instant auto-save from the very first healthy ping (even if closed).{RESET}")
    print(f"  {TEAL}│{RESET}  {WHITE}• Press [ESC] anywhere to cancel or step back cleanly.{RESET}")
    print(f"  {TEAL}╰──────────────────────────────────────────────────────────────────────────╯{RESET}\n")
    print(f"  {DIM}Press any key to return...{RESET}")
    read_key()


def main_menu():
    xray = find_xray()
    if not xray:
        print(f"{CORAL}[ERROR] Embedded xray.exe not found! Place xray.exe next to the executable.{RESET}")
        if "--auto" not in sys.argv:
            input("Press Enter to exit...")
        sys.exit(1)

    ver_str = xray_version_str(xray)
    st = load_state()

    # Optional CLI test mode: AlphaFastlyScanner.exe --auto --config "vless://..." --ips 1.2.3.4 5.6.7.8
    if "--auto" in sys.argv:
        args = sys.argv[1:]
        if "--config" in args:
            i = args.index("--config")
            if i + 1 < len(args):
                st["config_url"] = args[i + 1]
        if "--ips" in args:
            i = args.index("--ips")
            ips_arg = [a for a in args[i + 1:] if not a.startswith("--")]
            orig = IPS_FILE.read_text(encoding="utf-8") if IPS_FILE.exists() else None
            try:
                IPS_FILE.write_text("\n".join(ips_arg) + "\n", encoding="utf-8")
                st["source_idx"] = 1
                run_scan(st, xray, ver_str)
            finally:
                if orig is not None:
                    IPS_FILE.write_text(orig, encoding="utf-8")
                elif IPS_FILE.exists():
                    IPS_FILE.unlink()
            return
        run_scan(st, xray, ver_str)
        return

    isp_str = detect_isp()
    items = [
        ("Start New Scan", "Configure IP ranges, SNI, VLESS link & launch 2-phase scan"),
        ("Retry Last Scan", "Re-run using your last saved configuration"),
        ("About & Help", "Features, keyboard shortcuts & usage tips"),
        ("Exit", "Close scanner"),
    ]
    sel = 0
    while True:
        clear_screen()
        print(HEADER_ART)
        print(f"  {DIM}  Version : {VERSION}    │    Core: {ver_str}{RESET}")
        print(f"  {DIM}  Folder  : {APP_DIR}{RESET}")
        print(f"  {CYAN}  Network : {BOLD}{isp_str}{RESET}\n")

        print(f"  {TEAL}╭──────────────────────────────────────────────────────────────────────────╮{RESET}")
        for i, (title, desc) in enumerate(items):
            if i == sel:
                print(f"  {TEAL}│{RESET} {BG_PILL}{MINT}{BOLD} ▶ {title:17s} {RESET}  {WHITE}{desc:<48s}{RESET} {TEAL}│{RESET}")
            else:
                print(f"  {TEAL}│{RESET}   {GRAY} {title:17s} {RESET}  {DIM}{desc:<48s}{RESET} {TEAL}│{RESET}")
        print(f"  {TEAL}╰──────────────────────────────────────────────────────────────────────────╯{RESET}")
        print(f"\n  {CYAN}↑/↓{RESET} {DIM}Navigate   {MINT}Enter{RESET} {DIM}Select   {CORAL}Esc / Q{RESET} {DIM}Quit{RESET}")

        k = read_key()
        if k == "UP":
            sel = (sel - 1) % len(items)
        elif k == "DOWN":
            sel = (sel + 1) % len(items)
        elif k in ("ESC", "q"):
            clear_screen()
            return
        elif k == "ENTER":
            if sel == 0:
                step = 1
                while step > 0:
                    if step == 1:
                        step = 2 if screen_step1(st, isp_str) else 0
                    elif step == 2:
                        step = 3 if screen_step2(st, isp_str) else 1
                    elif step == 3:
                        res = run_scan(st, xray, ver_str)
                        step = 2 if res == "BACK" else 0
            elif sel == 1:
                if not st["config_url"].strip():
                    screen_step2(st, isp_str)
                if st["config_url"].strip():
                    run_scan(st, xray, ver_str)
            elif sel == 2:
                screen_about()
            elif sel == 3:
                clear_screen()
                return


if __name__ == "__main__":
    try:
        main_menu()
    except KeyboardInterrupt:
        _cleanup_all()
        print(f"\n{GOLD}Saved & exited cleanly.{RESET}")
