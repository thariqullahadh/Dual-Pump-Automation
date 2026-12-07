# -*- coding: utf-8 -*-
import csv
import glob
import json
import os
import socket
import sqlite3
import subprocess
import threading
import time
from datetime import datetime
from zoneinfo import ZoneInfo
from pyModbusTCP.client import ModbusClient
from dotenv import load_dotenv

# Paksa resolusi DNS ke IPv4 agar koneksi keluar di jaringan lokal tetap stabil
_orig_getaddrinfo = socket.getaddrinfo
def _ipv4_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
    return _orig_getaddrinfo(host, port, socket.AF_INET, type, proto, flags)
socket.getaddrinfo = _ipv4_getaddrinfo

load_dotenv()

# ================= KONFIGURASI UTAMA =================
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

PLC_IP = os.getenv("PLC_IP", "127.0.0.1")
PLC_PORT = int(os.getenv("PLC_PORT", "502"))
FACILITY_NAME = os.getenv("FACILITY_NAME", "Transfer Pump Station")

# Konfigurasi Bot Telegram (opsional via Cloudflare Workers Relay)
TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")
TELEGRAM_API_BASE = os.getenv("TELEGRAM_API_BASE", "https://api.telegram.org")

LOG_DIR = os.getenv("LOG_DIR", os.path.join(BASE_DIR, "logs"))
DB_PATH = os.getenv("DB_PATH", os.path.join(BASE_DIR, "plc_data.db"))
HEARTBEAT_INTERVAL = 60  # Catat status rutin setiap 60 detik
WIB = ZoneInfo("Asia/Jakarta")

HEADERS = [
    "Tanggal_WIB",
    "Waktu_WIB",
    "Log_Type",
    "SYS_READY",
    "P1_TRIP",
    "P2_TRIP",
    "S1_AUTO",
    "S2_DUTY",
    "PFR_OK",
    "FS_P2",           # %M13 (%I0.3 - Flow Switch P2)
    "WLC_GWT",         # %M14 (%I0.5 - Kebutuhan Air)
    "FS_P1",           # %M15 (%I0.6 - Flow Switch P1)
    "P1_RUN",          # %M16 (%Q0.0)
    "P2_RUN",          # %M17 (%Q0.1)
    "P1_TRIP_COUNT",   # %MW0
    "P2_TRIP_COUNT",   # %MW1
    "P1_RUN_MINUTES",  # %MW2
    "P2_RUN_MINUTES",  # %MW3
]
# ====================================================

LATEST_STATUS = {
    "connected": False,
    "timestamp": "-",
    "bits": None,
    "regs": None,
}

COUNTER_NAMES = ["P1_TRIP_COUNT", "P2_TRIP_COUNT", "P1_RUN_MINUTES", "P2_RUN_MINUTES"]
COUNTER_STATE = {
    name: {"offset": 0, "last_raw": None, "resets": 0}
    for name in COUNTER_NAMES
}


def kirim_telegram_pesan(pesan):
    if not TELEGRAM_TOKEN or "ISI_" in TELEGRAM_TOKEN:
        return

    def _worker():
        url = f"{TELEGRAM_API_BASE}/bot{TELEGRAM_TOKEN}/sendMessage"
        cmd = [
            "curl", "-4", "-sS", "--max-time", "15",
            "-X", "POST", url,
            "--data-urlencode", f"chat_id={TELEGRAM_CHAT_ID}",
            "--data-urlencode", f"text={pesan}",
            "-d", "parse_mode=Markdown",
        ]
        for percobaan in range(1, 4):
            res = subprocess.run(cmd, capture_output=True, text=True)
            if res.returncode == 0 and '"ok":true' in res.stdout:
                print("Notifikasi Telegram terkirim.", flush=True)
                return
            err_msg = res.stderr.strip() or res.stdout.strip()
            print(f"Gagal kirim notifikasi Telegram ({percobaan}/3): {err_msg}", flush=True)
            time.sleep(3)

    threading.Thread(target=_worker, daemon=True).start()


def kirim_telegram_file(filepath, caption=""):
    if not TELEGRAM_TOKEN or "ISI_" in TELEGRAM_TOKEN or not os.path.exists(filepath):
        return
    url = f"{TELEGRAM_API_BASE}/bot{TELEGRAM_TOKEN}/sendDocument"
    cmd = [
        "curl", "-4", "-sS", "--max-time", "20",
        "-X", "POST", url,
        "-F", f"chat_id={TELEGRAM_CHAT_ID}",
        "-F", f"caption={caption}",
        "-F", f"document=@{filepath};type=text/csv",
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode == 0 and '"ok":true' in res.stdout:
        print(f"Arsip CSV {os.path.basename(filepath)} terkirim ke Telegram.", flush=True)
    else:
        print(f"Gagal kirim file CSV ke Telegram: {res.stderr.strip() or res.stdout.strip()}", flush=True)


def get_csv_filepath(dt_wib):
    os.makedirs(LOG_DIR, exist_ok=True)
    return os.path.join(LOG_DIR, f"pump_log_{dt_wib:%d-%m-%Y}.csv")


def get_db_conn():
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    return conn


def insert_sqlite_row(conn, row):
    clean_row = [None if v == "" else v for v in row]
    placeholders = ",".join(["?"] * len(HEADERS))
    cols = ",".join(HEADERS)
    conn.execute(f"INSERT INTO pump_logs ({cols}) VALUES ({placeholders})", clean_row)


def sync_counters(regs, ts_str):
    changed = False
    conn = None
    for idx, name in enumerate(COUNTER_NAMES):
        val = int(regs[idx] or 0)
        st_c = COUNTER_STATE[name]
        if st_c["last_raw"] is None:
            st_c["last_raw"] = val
            changed = True
        elif val != st_c["last_raw"]:
            if val < st_c["last_raw"]:
                st_c["offset"] += st_c["last_raw"]
                st_c["resets"] += 1
                print(
                    f"[COUNTER] Reset terdeteksi pada {name}: {st_c['last_raw']} -> {val} "
                    f"(Offset akumulasi: {st_c['offset']})",
                    flush=True,
                )
            st_c["last_raw"] = val
            changed = True

    if changed:
        try:
            conn = get_db_conn()
            for name in COUNTER_NAMES:
                st_c = COUNTER_STATE[name]
                conn.execute(
                    """
                    INSERT INTO counter_offsets (metric, offset_val, last_raw, reset_count, updated_at)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(metric) DO UPDATE SET
                        offset_val=excluded.offset_val,
                        last_raw=excluded.last_raw,
                        reset_count=excluded.reset_count,
                        updated_at=excluded.updated_at
                    """,
                    (name, st_c["offset"], st_c["last_raw"] or 0, st_c["resets"], ts_str),
                )
            conn.commit()
        except Exception as e:
            print(f"[COUNTER] Warning simpan offset: {e}", flush=True)
        finally:
            if conn:
                conn.close()


def init_db():
    conn = get_db_conn()
    conn.execute("""
        CREATE TABLE IF NOT EXISTS pump_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            Tanggal_WIB TEXT,
            Waktu_WIB TEXT,
            Log_Type TEXT,
            SYS_READY INTEGER,
            P1_TRIP INTEGER,
            P2_TRIP INTEGER,
            S1_AUTO INTEGER,
            S2_DUTY INTEGER,
            PFR_OK INTEGER,
            FS_P2 INTEGER,
            WLC_GWT INTEGER,
            FS_P1 INTEGER,
            P1_RUN INTEGER,
            P2_RUN INTEGER,
            P1_TRIP_COUNT INTEGER,
            P2_TRIP_COUNT INTEGER,
            P1_RUN_MINUTES INTEGER,
            P2_RUN_MINUTES INTEGER
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_pump_logs_tanggal ON pump_logs(Tanggal_WIB)")
    cur = conn.execute("SELECT COUNT(*) FROM pump_logs")
    if cur.fetchone()[0] == 0:
        csv_files = sorted(glob.glob(os.path.join(LOG_DIR, "pump_log_*.csv")))
        imported = 0
        for cf in csv_files:
            with open(cf, "r", encoding="utf-8", errors="ignore") as f:
                reader = csv.reader(f)
                next(reader, None)
                for r in reader:
                    if len(r) == len(HEADERS):
                        insert_sqlite_row(conn, r)
                        imported += 1
        print(f"Migrasi awal SQLite selesai: {imported} baris diimpor dari CSV.", flush=True)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS counter_offsets (
            metric TEXT PRIMARY KEY,
            offset_val INTEGER NOT NULL DEFAULT 0,
            last_raw INTEGER NOT NULL DEFAULT 0,
            reset_count INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT
        )
    """)
    off_cnt = conn.execute("SELECT COUNT(*) FROM counter_offsets").fetchone()[0]
    if off_cnt == 0:
        hist_rows = conn.execute(
            "SELECT P1_TRIP_COUNT, P2_TRIP_COUNT, P1_RUN_MINUTES, P2_RUN_MINUTES "
            "FROM pump_logs WHERE Log_Type != 'DISCONNECTED' ORDER BY id ASC"
        ).fetchall()
        prev_vals = [None, None, None, None]
        offs = [0, 0, 0, 0]
        rsts = [0, 0, 0, 0]
        for hr in hist_rows:
            for i in range(4):
                v = int(hr[i] or 0)
                if prev_vals[i] is not None and v < prev_vals[i]:
                    offs[i] += prev_vals[i]
                    rsts[i] += 1
                prev_vals[i] = v
        now_str = datetime.now(WIB).strftime("%d-%m-%Y %H:%M:%S")
        for i, name in enumerate(COUNTER_NAMES):
            conn.execute(
                "INSERT INTO counter_offsets (metric, offset_val, last_raw, reset_count, updated_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (name, offs[i], prev_vals[i] or 0, rsts[i], now_str),
            )
        print(f"[COUNTER] Backfill offset selesai: {dict(zip(COUNTER_NAMES, offs))}", flush=True)

    for m_name, off_v, last_v, rst_v in conn.execute(
        "SELECT metric, offset_val, last_raw, reset_count FROM counter_offsets"
    ).fetchall():
        if m_name in COUNTER_STATE:
            COUNTER_STATE[m_name]["offset"] = int(off_v or 0)
            COUNTER_STATE[m_name]["last_raw"] = int(last_v or 0)
            COUNTER_STATE[m_name]["resets"] = int(rst_v or 0)

    conn.commit()
    conn.close()


def write_csv_row(filepath, row):
    file_exists = os.path.exists(filepath)
    with open(filepath, mode="a", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        if not file_exists:
            writer.writerow(HEADERS)
        writer.writerow(row)
    try:
        conn = get_db_conn()
        insert_sqlite_row(conn, row)
        conn.commit()
        conn.close()
    except Exception as db_err:
        print(f"Warning gagal simpan ke SQLite: {db_err}", flush=True)


def format_status_telegram():
    bits = LATEST_STATUS.get("bits")
    regs = LATEST_STATUS.get("regs")
    ts = LATEST_STATUS.get("timestamp", "-")
    conn_str = "ONLINE" if LATEST_STATUS.get("connected") else "DISCONNECTED (Cek Panel/LAN)"

    if bits is None or regs is None:
        try:
            conn = get_db_conn()
            cur = conn.execute(
                "SELECT Tanggal_WIB, Waktu_WIB, SYS_READY, P1_TRIP, P2_TRIP, S1_AUTO, S2_DUTY, "
                "PFR_OK, FS_P2, WLC_GWT, FS_P1, P1_RUN, P2_RUN, P1_TRIP_COUNT, P2_TRIP_COUNT, "
                "P1_RUN_MINUTES, P2_RUN_MINUTES FROM pump_logs WHERE Log_Type != 'DISCONNECTED' "
                "ORDER BY id DESC LIMIT 1"
            )
            r = cur.fetchone()
            conn.close()
            if r:
                ts = f"{r[0]} {r[1]}"
                bits = [int(x or 0) for x in r[2:13]]
                regs = [int(x or 0) for x in r[13:17]]
        except Exception:
            pass

    if bits is None or regs is None:
        return "
".join([
            f"*STATUS POMPA - {FACILITY_NAME.upper()}*",
            "Belum ada data telemetri yang terekam."
        ])

    _, p1_trip, p2_trip, s1_auto, _, pfr_ok, fs_p2, wlc_gwt, fs_p1, p1_run, p2_run = bits
    p1_trip_cnt, p2_trip_cnt, p1_min, p2_min = regs

    mode_str = "AUTO" if s1_auto == 0 else "MANUAL / OFF"
    wlc_str = "BUTUH AIR (ON)" if wlc_gwt == 1 else "PENUH / CUKUP (OFF)"
    pfr_str = "OK (ON)" if pfr_ok == 1 else "FAULT (OFF)"
    p1_stat = "TRIP" if p1_trip == 1 else ("RUNNING" if p1_run == 1 else "STANDBY")
    p2_stat = "TRIP" if p2_trip == 1 else ("RUNNING" if p2_run == 1 else "STANDBY")

    if p1_trip == 1 and p2_trip == 1:
        sys_stat = "POMPA 1 & 2 TRIP"
    elif p1_trip == 1:
        sys_stat = "POMPA 1 TRIP"
    elif p2_trip == 1:
        sys_stat = "POMPA 2 TRIP"
    elif p1_run == 1 and p2_run == 1:
        sys_stat = "POMPA 1 & 2 RUNNING"
    elif p1_run == 1:
        sys_stat = "POMPA 1 RUNNING"
    elif p2_run == 1:
        sys_stat = "POMPA 2 RUNNING"
    elif pfr_ok == 1 and mode_str == "AUTO":
        sys_stat = "WLC ON (STANDBY)" if wlc_gwt == 1 else "SYSTEM READY"
    else:
        sys_stat = "NOT READY"

    p1_tot_min = COUNTER_STATE["P1_RUN_MINUTES"]["offset"] + p1_min
    p2_tot_min = COUNTER_STATE["P2_RUN_MINUTES"]["offset"] + p2_min
    p1_tot_trip = COUNTER_STATE["P1_TRIP_COUNT"]["offset"] + p1_trip_cnt
    p2_tot_trip = COUNTER_STATE["P2_TRIP_COUNT"]["offset"] + p2_trip_cnt

    lines = [
        f"*STATUS POMPA - {FACILITY_NAME.upper()}*",
        f"Waktu: `{ts} WIB`",
        f"Koneksi PLC: `{conn_str}`",
        f"Status Sistem: *{sys_stat}*",
        "",
        "*Panel & Sensor:*",
        f"- Mode Panel: `{mode_str}`",
        f"- PFR: `{pfr_str}`",
        f"- WLC Rooftank: `{wlc_str}`",
        "",
        f"*Pompa 1:* `{p1_stat}` | Flow Switch: `{'ON' if fs_p1 == 1 else 'OFF'}`",
        f"- Total Run: `{p1_tot_min / 60.0:.2f} jam` (`{p1_tot_min} mnt`)",
        f"- Sesi PLC: `{p1_min / 60.0:.2f} jam` | Total Trip: `{p1_tot_trip}x` (PLC: `{p1_trip_cnt}x`)",
        "",
        f"*Pompa 2:* `{p2_stat}` | Flow Switch: `{'ON' if fs_p2 == 1 else 'OFF'}`",
        f"- Total Run: `{p2_tot_min / 60.0:.2f} jam` (`{p2_tot_min} mnt`)",
        f"- Sesi PLC: `{p2_min / 60.0:.2f} jam` | Total Trip: `{p2_tot_trip}x` (PLC: `{p2_trip_cnt}x`)",
    ]
    return "
".join(lines)


def set_remote_pump_control(pump_num, action):
    """action: 'run', 'stop', 'auto', or 'auto_all'"""
    try:
        rc = ModbusClient(host=PLC_IP, port=PLC_PORT, auto_open=True, auto_close=True, timeout=3.0)
        if action == "auto_all":
            ok = rc.write_multiple_coils(23, [False, False, False, False])
            if not ok:
                return False, "Gagal menulis ke coil %M23-%M26 PLC."
            time.sleep(0.3)
            return True, "Semua perintah remote dilepas. Pompa 1 & Pompa 2 kembali ke mode AUTO panel."

        run_coil = 23 if pump_num == 1 else 25
        stop_coil = 24 if pump_num == 1 else 26

        if action == "run":
            ok1 = rc.write_single_coil(stop_coil, False)
            ok2 = rc.write_single_coil(run_coil, True)
            label = f"REMOTE RUN Pompa {pump_num} (%M{run_coil}=1, %M{stop_coil}=0)"
        elif action == "stop":
            ok1 = rc.write_single_coil(run_coil, False)
            ok2 = rc.write_single_coil(stop_coil, True)
            label = f"REMOTE STOP / INHIBIT Pompa {pump_num} (%M{stop_coil}=1, %M{run_coil}=0)"
        else:
            ok1 = rc.write_single_coil(run_coil, False)
            ok2 = rc.write_single_coil(stop_coil, False)
            label = f"MODE AUTO Pompa {pump_num} (%M{run_coil}=0, %M{stop_coil}=0)"

        if not (ok1 and ok2):
            return False, f"Gagal menulis perintah ke PLC ({label})."

        time.sleep(0.4)
        st_bits = rc.read_coils(0, 28)
        extra = ""
        if st_bits is not None and len(st_bits) >= 28:
            sys_r = int(st_bits[0])
            p_run = int(st_bits[16 if pump_num == 1 else 17])
            p_flt = int(st_bits[1 if pump_num == 1 else 2])
            extra = f"
Status Aktual -> SYS_READY: {sys_r} | RUN_P{pump_num}: {p_run} | FAULT_P{pump_num}: {p_flt}"
            if action == "run" and p_run == 0:
                extra += "
Catatan: Pompa belum berputar karena SYS_READY=0 (tunggu WATER_REQ aktif / cek PFR_OK & AUTO) atau FAULT aktif."
        return True, f"{label} berhasil dikirim ke PLC.{extra}"
    except Exception as e:
        return False, f"Error komunikasi Modbus: {e}"


def trigger_remote_reset():
    try:
        rc = ModbusClient(host=PLC_IP, port=PLC_PORT, auto_open=True, auto_close=True, timeout=3.0)
        ok = rc.write_single_coil(20, True)
        if not ok:
            return False, "Gagal menulis ke coil %M20 PLC (cek koneksi/izin write Modbus)."
        time.sleep(0.5)
        rc.write_single_coil(20, False)
        bits_after = rc.read_coils(1, 2)
        if bits_after is not None:
            p1_t, p2_t = int(bits_after[0]), int(bits_after[1])
            if p1_t == 0 and p2_t == 0:
                return True, "Trip berhasil di-reset. Status P1_FAULT=0, P2_FAULT=0."
            return False, f"Pulsa terkirim, namun fault masih aktif (P1={p1_t}, P2={p2_t}). Cek kondisi fisik sensor/panel."
        return True, "Perintah reset (%M20) terkirim ke PLC."
    except Exception as e:
        return False, f"Error komunikasi Modbus saat reset: {e}"


def telegram_bot_listener():
    if not TELEGRAM_TOKEN or "ISI_" in TELEGRAM_TOKEN:
        return
    api_base = f"{TELEGRAM_API_BASE}/bot{TELEGRAM_TOKEN}"
    curl_base = [
        "curl", "-4", "--http1.1", "--tlsv1.2", "-sS",
        "--connect-timeout", "12", "--max-time", "35",
    ]
    offset = 0

    try:
        subprocess.run(curl_base + ["-X", "POST", f"{api_base}/deleteWebhook"], capture_output=True, text=True)
        res = subprocess.run(
            curl_base + ["-X", "POST", f"{api_base}/getUpdates", "-d", "offset=-1", "-d", "limit=1"],
            capture_output=True, text=True,
        )
        if res.returncode == 0 and res.stdout:
            data = json.loads(res.stdout)
            if data.get("ok") and data.get("result"):
                last_upd = data["result"][-1]
                msg_date = (last_upd.get("message") or last_upd.get("edited_message") or {}).get("date", 0)
                if time.time() - msg_date < 180:
                    offset = last_upd["update_id"]
                else:
                    offset = last_upd["update_id"] + 1
    except Exception as e:
        print(f"[BOT] Init warning: {e}", flush=True)

    print("[BOT] Listener Telegram aktif menunggu perintah...", flush=True)
    while True:
        try:
            res = subprocess.run(
                curl_base + ["-X", "POST", f"{api_base}/getUpdates", "-d", f"offset={offset}", "-d", "timeout=20"],
                capture_output=True, text=True,
            )
            if res.returncode != 0:
                print(f"[BOT] curl error (rc={res.returncode}): {res.stderr.strip()}", flush=True)
                time.sleep(3)
                continue

            raw = res.stdout.strip()
            if not raw:
                time.sleep(3)
                continue

            data = json.loads(raw)
            if data.get("ok"):
                for upd in data.get("result", []):
                    offset = upd["update_id"] + 1
                    msg = upd.get("message") or upd.get("edited_message") or {}
                    chat_id = str(msg.get("chat", {}).get("id", ""))
                    text = msg.get("text", "").strip()
                    if text:
                        print(f"[BOT] Pesan masuk chat_id={chat_id}: {text}", flush=True)

                    if chat_id != str(TELEGRAM_CHAT_ID):
                        continue

                    cmd_clean = text.lower().split("@")[0]
                    if cmd_clean in ("/status", "status", "/cek", "cek", "/start", "/help"):
                        kirim_telegram_pesan(format_status_telegram())
                    elif cmd_clean in ("/reset", "/reset_trip", "reset"):
                        ok_rst, msg_rst = trigger_remote_reset()
                        ikon = "BERHASIL" if ok_rst else "PERINGATAN"
                        kirim_telegram_pesan(f"*REMOTE RESET TRIP ({ikon})*
{msg_rst}")
                    elif cmd_clean in ("/run_p1", "/start_p1", "run_p1"):
                        ok_c, msg_c = set_remote_pump_control(1, "run")
                        kirim_telegram_pesan(f"*KONTROL POMPA 1 ({'OK' if ok_c else 'GAGAL'})*
{msg_c}")
                    elif cmd_clean in ("/stop_p1", "stop_p1"):
                        ok_c, msg_c = set_remote_pump_control(1, "stop")
                        kirim_telegram_pesan(f"*KONTROL POMPA 1 ({'OK' if ok_c else 'GAGAL'})*
{msg_c}")
                    elif cmd_clean in ("/auto_p1", "/normal_p1", "auto_p1"):
                        ok_c, msg_c = set_remote_pump_control(1, "auto")
                        kirim_telegram_pesan(f"*KONTROL POMPA 1 ({'OK' if ok_c else 'GAGAL'})*
{msg_c}")
                    elif cmd_clean in ("/run_p2", "/start_p2", "run_p2"):
                        ok_c, msg_c = set_remote_pump_control(2, "run")
                        kirim_telegram_pesan(f"*KONTROL POMPA 2 ({'OK' if ok_c else 'GAGAL'})*
{msg_c}")
                    elif cmd_clean in ("/stop_p2", "stop_p2"):
                        ok_c, msg_c = set_remote_pump_control(2, "stop")
                        kirim_telegram_pesan(f"*KONTROL POMPA 2 ({'OK' if ok_c else 'GAGAL'})*
{msg_c}")
                    elif cmd_clean in ("/auto_p2", "/normal_p2", "auto_p2"):
                        ok_c, msg_c = set_remote_pump_control(2, "auto")
                        kirim_telegram_pesan(f"*KONTROL POMPA 2 ({'OK' if ok_c else 'GAGAL'})*
{msg_c}")
                    elif cmd_clean in ("/auto_all", "/normal", "auto_all"):
                        ok_c, msg_c = set_remote_pump_control(0, "auto_all")
                        kirim_telegram_pesan(f"*KONTROL POMPA ({'OK' if ok_c else 'GAGAL'})*
{msg_c}")
                    elif cmd_clean in ("/menu", "/perintah", "menu"):
                        menu_txt = (
                            f"*DAFTAR PERINTAH BOT - {FACILITY_NAME.upper()}*
"
                            "• `/status` — Cek status live PLC & pompa
"
                            "• `/run_p1` | `/stop_p1` | `/auto_p1` — Kontrol Pompa 1
"
                            "• `/run_p2` | `/stop_p2` | `/auto_p2` — Kontrol Pompa 2
"
                            "• `/auto_all` — Lepas semua remote override
"
                            "• `/reset` — Reset Fault Trip & Remote (%M20)"
                        )
                        kirim_telegram_pesan(menu_txt)
            else:
                print(f"[BOT] API error: {res.stdout[:200]}", flush=True)
                wait_sec = data.get("parameters", {}).get("retry_after", 8)
                time.sleep(int(wait_sec) + 2)
        except Exception as e:
            print(f"[BOT] Polling error: {e}", flush=True)
            time.sleep(3)


def main():
    init_db()
    threading.Thread(target=telegram_bot_listener, daemon=True).start()
    client = ModbusClient(host=PLC_IP, port=PLC_PORT, unit_id=1, auto_open=True, timeout=3.0)
    print(f"Memulai Modbus Logger ke {PLC_IP}:{PLC_PORT}...", flush=True)

    was_connected = False
    was_double_trip = False
    last_state = None
    last_heartbeat_time = 0.0
    active_date_str = datetime.now(WIB).strftime("%d-%m-%Y")

    while True:
        now_wib = datetime.now(WIB)
        now_mono = time.monotonic()
        today_str = now_wib.strftime("%d-%m-%Y")

        # Cek pergantian hari (00:00 WIB) -> kirim file CSV kemarin ke Telegram
        if today_str != active_date_str:
            yesterday_file = os.path.join(LOG_DIR, f"pump_log_{active_date_str}.csv")
            kirim_telegram_file(
                yesterday_file,
                caption=f"📊 Laporan Harian {FACILITY_NAME} ({active_date_str})",
            )
            active_date_str = today_str

        csv_path = get_csv_filepath(now_wib)

        try:
            coils = client.read_coils(0, 18)
            regs = client.read_holding_registers(0, 4)

            if coils is not None and regs is not None:
                ts_full = now_wib.strftime("%d-%m-%Y %H:%M:%S")
                if not was_connected:
                    print(f"[{ts_full}] Koneksi ke PLC pulih.", flush=True)
                    was_connected = True

                sync_counters(regs, ts_full)

                selected_bits = [
                    int(coils[0]),   # %M0  SYS_READY
                    int(coils[1]),   # %M1  P1_TRIP
                    int(coils[2]),   # %M2  P2_TRIP
                    int(coils[10]),  # %M10 S1_AUTO
                    int(coils[11]),  # %M11 S2_DUTY
                    int(coils[12]),  # %M12 PFR_OK
                    int(coils[13]),  # %M13 FS_P2
                    int(coils[14]),  # %M14 WLC_GWT
                    int(coils[15]),  # %M15 FS_P1
                    int(coils[16]),  # %M16 P1_RUN
                    int(coils[17]),  # %M17 P2_RUN
                ]

                LATEST_STATUS["connected"] = True
                LATEST_STATUS["timestamp"] = ts_full
                LATEST_STATUS["bits"] = list(selected_bits)
                LATEST_STATUS["regs"] = list(regs)

                # Cek kondisi Double Trip (Pompa 1 & Pompa 2 sama-sama Trip)
                is_double_trip = (selected_bits[1] == 1 and selected_bits[2] == 1)
                if is_double_trip and not was_double_trip:
                    pesan = (
                        f"*ALARM KRITIS: KEDUA POMPA TRIP ({FACILITY_NAME.upper()})*
"
                        f"Waktu: `{ts_full} WIB`
"
                        f"Status: P1 & P2 Lockout
"
                        f"Total Trip - P1: `{regs[0]}x` | P2: `{regs[1]}x`"
                    )
                    kirim_telegram_pesan(pesan)
                was_double_trip = is_double_trip

                current_state = tuple(selected_bits + regs)
                is_state_changed = current_state != last_state
                is_heartbeat_due = (now_mono - last_heartbeat_time) >= HEARTBEAT_INTERVAL

                if is_state_changed or is_heartbeat_due:
                    log_type = "EVENT" if is_state_changed else "PERIODIC"
                    tanggal_str = now_wib.strftime("%d-%m-%Y")
                    waktu_str = now_wib.strftime("%H:%M:%S")
                    row = [tanggal_str, waktu_str, log_type] + list(current_state)
                    write_csv_row(csv_path, row)

                    if is_state_changed:
                        print(f"[{tanggal_str} {waktu_str}] [{log_type}] Data tercatat: {list(current_state)}", flush=True)

                    last_state = current_state
                    last_heartbeat_time = now_mono

            else:
                if was_connected:
                    tanggal_str = now_wib.strftime("%d-%m-%Y")
                    waktu_str = now_wib.strftime("%H:%M:%S")
                    print(f"[{tanggal_str} {waktu_str}] Koneksi ke PLC terputus.", flush=True)
                    write_csv_row(csv_path, [tanggal_str, waktu_str, "DISCONNECTED"] + [""] * 15)
                    LATEST_STATUS["connected"] = False
                    LATEST_STATUS["timestamp"] = now_wib.strftime("%d-%m-%Y %H:%M:%S")
                    was_connected = False
                    last_state = None
                client.close()

        except Exception as e:
            print(f"[{now_wib:%d-%m-%Y %H:%M:%S}] Error komunikasi: {e}", flush=True)
            was_connected = False
            last_state = None
            client.close()

        time.sleep(1)


if __name__ == "__main__":
    main()
