from pyModbusTCP.client import ModbusClient
import hmac
import sqlite3
import os
import time
import base64
from datetime import timedelta
import pandas as pd
import altair as alt
import streamlit as st
from dotenv import load_dotenv

load_dotenv()

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PLC_IP = os.getenv("PLC_IP", "127.0.0.1")
PLC_PORT = int(os.getenv("PLC_PORT", "502"))
FACILITY_NAME = os.getenv("FACILITY_NAME", "Transfer Pump Station")
CONTROL_PIN = os.getenv("CONTROL_PIN", "")
DB_PATH = os.getenv("DB_PATH", os.path.join(BASE_DIR, "plc_data.db"))
ASSET_DIR = os.getenv("ASSET_DIR", os.path.join(BASE_DIR, "assets"))

st.title(f"Dashboard Monitoring Pompa - {FACILITY_NAME}")

# Sidebar Kontrol
auto_refresh = st.sidebar.checkbox("Auto-refresh (15 detik)", value=True)
st.sidebar.divider()


def verify_control_pin(pin_input: str) -> bool:
    """Verifikasi PIN kontrol remote menggunakan constant-time comparison."""
    if not CONTROL_PIN:
        return False
    return hmac.compare_digest(pin_input.strip(), CONTROL_PIN.strip())


if not os.path.exists(DB_PATH):
    st.warning("Database SQLite plc_data.db belum terbentuk. Tunggu beberapa detik hingga logger mencatat data.")
    st.stop()

conn = sqlite3.connect(DB_PATH, timeout=10)
dates_df = pd.read_sql_query(
    "SELECT DISTINCT Tanggal_WIB FROM pump_logs WHERE Tanggal_WIB IS NOT NULL ORDER BY id DESC",
    conn,
)
if dates_df.empty:
    conn.close()
    st.info("Database SQLite masih kosong.")
    st.stop()

date_list = dates_df["Tanggal_WIB"].tolist()
selected_date = st.sidebar.selectbox("Pilih Tanggal Log", date_list)
selected_name = f"pump_log_{selected_date}.csv"

df = pd.read_sql_query(
    "SELECT * FROM pump_logs WHERE Tanggal_WIB = ? ORDER BY id ASC",
    conn,
    params=(selected_date,),
)

min_id_row = conn.execute(
    "SELECT MIN(id), MAX(id) FROM pump_logs WHERE Tanggal_WIB = ?",
    (selected_date,),
).fetchone()
min_id = min_id_row[0] if min_id_row and min_id_row[0] is not None else 0
max_id = min_id_row[1] if min_id_row and min_id_row[1] is not None else 0

prev_df = pd.read_sql_query(
    "SELECT * FROM pump_logs WHERE id < ? AND Log_Type != 'DISCONNECTED' ORDER BY id DESC LIMIT 1500",
    conn,
    params=(min_id,),
)
if not prev_df.empty:
    prev_df = prev_df.iloc[::-1].reset_index(drop=True)

hist_df = pd.read_sql_query(
    "SELECT id, P1_TRIP_COUNT, P2_TRIP_COUNT, P1_RUN_MINUTES, P2_RUN_MINUTES "
    "FROM pump_logs WHERE Log_Type != 'DISCONNECTED' AND id <= ? ORDER BY id ASC",
    conn,
    params=(max_id,),
)
conn.close()

tot_map = {}
for col in ["P1_TRIP_COUNT", "P2_TRIP_COUNT", "P1_RUN_MINUTES", "P2_RUN_MINUTES"]:
    vals = pd.to_numeric(hist_df[col], errors="coerce").fillna(0).astype(int).tolist()
    ids = hist_df["id"].tolist()
    prev_v = None
    off_v = 0
    col_tot = {}
    for rid, v in zip(ids, vals):
        if prev_v is not None and v < prev_v:
            off_v += prev_v
        prev_v = v
        col_tot[rid] = off_v + v
    tot_map[col] = col_tot

for raw_col, tot_col in [
    ("P1_RUN_MINUTES", "P1_TOTAL_MINUTES"),
    ("P2_RUN_MINUTES", "P2_TOTAL_MINUTES"),
    ("P1_TRIP_COUNT", "P1_TOTAL_TRIP"),
    ("P2_TRIP_COUNT", "P2_TOTAL_TRIP"),
]:
    df[tot_col] = df["id"].map(tot_map[raw_col]).fillna(df[raw_col])

df = df.drop(columns=["id"], errors="ignore")

if df.empty:
    st.info("Data log pada tanggal ini masih kosong.")
    st.stop()


def normalize_ts(frame):
    out = frame.copy()
    if "Tanggal_WIB" in out.columns and "Waktu_WIB" in out.columns:
        out["_waktu"] = out["Waktu_WIB"].astype(str)
        out["_ts"] = out["Tanggal_WIB"].astype(str) + " " + out["Waktu_WIB"].astype(str)
    else:
        out["_ts"] = out["Timestamp_WIB"].astype(str)
        out["_waktu"] = out["_ts"].str.split(" ").str[-1]
    return out


df = normalize_ts(df)
valid_df = df[df["Log_Type"] != "DISCONNECTED"].copy()

if valid_df.empty:
    st.error("Semua baris pada file ini berstatus DISCONNECTED.")
    st.stop()

num_cols = [
    "SYS_READY", "P1_TRIP", "P2_TRIP", "S1_AUTO", "WLC_OK", "WLC_GWT",
    "P1_RUN", "P2_RUN", "FS_P1", "FS_P2", "PFR_OK",
    "P1_TRIP_COUNT", "P2_TRIP_COUNT", "P1_RUN_MINUTES", "P2_RUN_MINUTES",
    "P1_TOTAL_TRIP", "P2_TOTAL_TRIP", "P1_TOTAL_MINUTES", "P2_TOTAL_MINUTES",
]
for col in num_cols:
    if col in valid_df.columns:
        valid_df[col] = pd.to_numeric(valid_df[col], errors="coerce").fillna(0)

# Hitung Running Hours Akumulasi & Harian
valid_df["P1_RUN_HOURS"] = (valid_df["P1_TOTAL_MINUTES"] / 60.0).round(2)
valid_df["P2_RUN_HOURS"] = (valid_df["P2_TOTAL_MINUTES"] / 60.0).round(2)

base_p1_min = float(valid_df.iloc[0]["P1_TOTAL_MINUTES"])
base_p2_min = float(valid_df.iloc[0]["P2_TOTAL_MINUTES"])
valid_df["P1_DAILY_HOURS"] = ((valid_df["P1_TOTAL_MINUTES"] - base_p1_min).clip(lower=0) / 60.0).round(2)
valid_df["P2_DAILY_HOURS"] = ((valid_df["P2_TOTAL_MINUTES"] - base_p2_min).clip(lower=0) / 60.0).round(2)
valid_df["_dt"] = pd.to_datetime(valid_df["_ts"], format="%d-%m-%Y %H:%M:%S", errors="coerce")

# Domain sumbu X 1 hari penuh: 00:00 sampai 24:00 tanggal terpilih
day_start = pd.to_datetime(selected_date, format="%d-%m-%Y")
day_end = day_start + timedelta(hours=24)
major_ticks = [day_start + timedelta(hours=h) for h in range(25)]
minor_ticks = [day_start + timedelta(minutes=10 * m) for m in range(145)]
minor_df = pd.DataFrame({"_dt": minor_ticks})


def make_daily_line_chart(source_df, value_cols, y_title):
    plot_df = source_df.dropna(subset=["_dt"]).copy()
    if plot_df.empty:
        return None
    long_df = plot_df.melt(
        id_vars=["_dt"],
        value_vars=value_cols,
        var_name="Parameter",
        value_name="Nilai",
    )
    chart = (
        alt.Chart(long_df)
        .mark_line(strokeWidth=2.2)
        .encode(
            x=alt.X(
                "_dt:T",
                title="Waktu (WIB)",
                scale=alt.Scale(domain=[day_start, day_end]),
                axis=alt.Axis(
                    format="%H:%M",
                    values=major_ticks,
                    labelAngle=-45,
                    grid=True,
                    gridOpacity=0.35,
                    tickCount=25,
                ),
            ),
            y=alt.Y("Nilai:Q", title=y_title, scale=alt.Scale(zero=True)),
            color=alt.Color(
                "Parameter:N",
                legend=alt.Legend(orient="top", title=None),
            ),
            tooltip=[
                alt.Tooltip("_dt:T", title="Waktu", format="%H:%M:%S"),
                alt.Tooltip("Parameter:N", title="Parameter"),
                alt.Tooltip("Nilai:Q", title="Nilai"),
            ],
        )
        .properties(height=280)
    )
    minor_rules = (
        alt.Chart(minor_df)
        .mark_rule(color="#888888", opacity=0.10, strokeWidth=1)
        .encode(x="_dt:T")
    )
    return (minor_rules + chart).interactive(bind_y=False)


# --- HEADER STATUS REAL-TIME ---
latest = valid_df.iloc[-1]
first = valid_df.iloc[0]
st.caption(f"Update Terakhir: {latest['_ts']} WIB")


def status_badge(text, color="gray"):
    palette = {
        "green": ("#15803d", "#dcfce7", "#22c55e"),
        "red": ("#b91c1c", "#fee2e2", "#ef4444"),
        "amber": ("#b45309", "#fef3c7", "#f59e0b"),
        "gray": ("#374151", "#f3f4f6", "#9ca3af"),
    }
    fg, bg, border = palette.get(color, palette["gray"])
    return (
        f"<span style='display:inline-block;padding:2px 10px;border-radius:999px;"
        f"font-weight:700;font-size:0.85rem;color:{fg};background:{bg};"
        f"border:1px solid {border};'>{text}</span>"
    )


m1, m2, m3, m4 = st.columns(4)
is_auto = int(latest.get("S1_AUTO", 1)) == 0
mode_str = "AUTO" if is_auto else "MANUAL / OFF"
mode_color = "gray" if is_auto else "amber"

wlc_val = int(latest.get("WLC_GWT", latest.get("WLC_OK", 0)))
wlc_str = "BUTUH AIR" if wlc_val == 1 else "PENUH / CUKUP"
wlc_color = "green" if wlc_val == 1 else "gray"

pfr_ok = int(latest.get("PFR_OK", 0)) == 1
p1_trip = int(latest.get("P1_TRIP", 0)) == 1
p2_trip = int(latest.get("P2_TRIP", 0)) == 1
p1_run = int(latest.get("P1_RUN", 0)) == 1
p2_run = int(latest.get("P2_RUN", 0)) == 1
fs1_on = int(latest.get("FS_P1", 0)) == 1
fs2_on = int(latest.get("FS_P2", 0)) == 1

p1_stat = "TRIP" if p1_trip else ("RUN" if p1_run else "STANDBY")
p1_color = "red" if p1_trip else ("green" if p1_run else "gray")

p2_stat = "TRIP" if p2_trip else ("RUN" if p2_run else "STANDBY")
p2_color = "red" if p2_trip else ("green" if p2_run else "gray")

if p1_trip and p2_trip:
    sys_stat, sys_color = "POMPA 1 & 2 TRIP", "red"
elif p1_trip:
    sys_stat, sys_color = "POMPA 1 TRIP", "red"
elif p2_trip:
    sys_stat, sys_color = "POMPA 2 TRIP", "red"
elif p1_run and p2_run:
    sys_stat, sys_color = "POMPA 1 & 2 RUNNING", "green"
elif p1_run:
    sys_stat, sys_color = "POMPA 1 RUNNING", "green"
elif p2_run:
    sys_stat, sys_color = "POMPA 2 RUNNING", "green"
elif pfr_ok and mode_str == "AUTO":
    if wlc_val == 1:
        sys_stat, sys_color = "WLC ON (BUTUH AIR)", "green"
    else:
        sys_stat, sys_color = "SYSTEM READY", "green"
else:
    sys_stat, sys_color = "NOT READY", "amber"

with m1:
    st.caption("Mode Panel")
    st.markdown(status_badge(mode_str, mode_color), unsafe_allow_html=True)
    st.markdown(f"<div style='margin-top:6px;'>WLC Rooftank: {status_badge(wlc_str, wlc_color)}</div>", unsafe_allow_html=True)

with m2:
    st.caption("Status Pompa 1")
    st.markdown(status_badge(p1_stat, p1_color), unsafe_allow_html=True)
    fs1_badge = status_badge("ON", "green") if fs1_on else status_badge("OFF", "gray")
    st.markdown(f"<div style='margin-top:6px;'>Flow Switch: {fs1_badge}</div>", unsafe_allow_html=True)

with m3:
    st.caption("Status Pompa 2")
    st.markdown(status_badge(p2_stat, p2_color), unsafe_allow_html=True)
    fs2_badge = status_badge("ON", "green") if fs2_on else status_badge("OFF", "gray")
    st.markdown(f"<div style='margin-top:6px;'>Flow Switch: {fs2_badge}</div>", unsafe_allow_html=True)

with m4:
    st.caption("System Ready")
    st.markdown(status_badge(sys_stat, sys_color), unsafe_allow_html=True)

st.divider()


# --- EKSTRAKSI SESI OPERASI & JARAK ANTAR SESI ---
def format_hms(total_seconds):
    mnt, sec = divmod(max(0, int(total_seconds)), 60)
    hr, mnt = divmod(mnt, 60)
    if hr > 0:
        return f"{hr}j {mnt}m {sec}d"
    return f"{mnt}m {sec}d"


def extract_pump_sessions(df_today, df_prev=None):
    frames = []
    if df_prev is not None and not df_prev.empty:
        frames.append(normalize_ts(df_prev))
    frames.append(df_today)
    combined = pd.concat(frames, ignore_index=True)

    sessions = []
    for pump_label, run_col, fs_col, trip_col in [
        ("Pompa 1", "P1_RUN", "FS_P1", "P1_TRIP"),
        ("Pompa 2", "P2_RUN", "FS_P2", "P2_TRIP"),
    ]:
        if run_col not in combined.columns:
            continue
        start_ts = None
        start_str = None
        start_date_str = None
        fs_ok_seen = False
        ended_by_trip = False
        prev_stop_ts = None

        for _, r in combined.iterrows():
            ts_str = str(r.get("_ts", ""))
            try:
                ts_dt = pd.to_datetime(ts_str, format="%d-%m-%Y %H:%M:%S")
            except Exception:
                continue

            is_run = int(pd.to_numeric(r.get(run_col, 0), errors="coerce") or 0) == 1
            is_fs = int(pd.to_numeric(r.get(fs_col, 0), errors="coerce") or 0) == 1
            is_trip = int(pd.to_numeric(r.get(trip_col, 0), errors="coerce") or 0) == 1

            if is_run and start_ts is None:
                start_ts = ts_dt
                start_str = str(r.get("_waktu", ts_str))
                start_date_str = ts_str.split(" ")[0]
                fs_ok_seen = is_fs
                ended_by_trip = is_trip

                if prev_stop_ts is not None:
                    gap_sec = max(0, int((start_ts - prev_stop_ts).total_seconds()))
                    gap_fmt = format_hms(gap_sec)
                    gap_min_val = round(gap_sec / 60.0, 2)
                else:
                    gap_fmt = "-"
                    gap_min_val = None

            elif is_run and start_ts is not None:
                if is_fs:
                    fs_ok_seen = True
                if is_trip:
                    ended_by_trip = True

            elif not is_run and start_ts is not None:
                if is_trip:
                    ended_by_trip = True
                dur_sec = max(0, int((ts_dt - start_ts).total_seconds()))
                dur_fmt = format_hms(dur_sec)

                if start_date_str == selected_date:
                    sessions.append({
                        "Pompa": pump_label,
                        "Waktu Start": start_str,
                        "Waktu Stop": str(r.get("_waktu", ts_str)),
                        "Durasi Sesi": dur_fmt,
                        "Jarak Antar Sesi": gap_fmt,
                        "Flow Switch": "OK (ON)" if fs_ok_seen else "NO FLOW (OFF)",
                        "Status Akhir": "STOP (TRIP)" if ended_by_trip else "NORMAL STOP",
                        "_dur_min": round(dur_sec / 60.0, 2),
                        "_gap_min": gap_min_val,
                        "_sort": start_ts,
                    })
                prev_stop_ts = ts_dt
                start_ts = None

        if start_ts is not None and start_date_str == selected_date:
            last_str = str(combined.iloc[-1].get("_ts", ""))
            try:
                last_dt = pd.to_datetime(last_str, format="%d-%m-%Y %H:%M:%S")
                dur_sec = max(0, int((last_dt - start_ts).total_seconds()))
            except Exception:
                dur_sec = 0
            dur_fmt = format_hms(dur_sec)
            sessions.append({
                "Pompa": pump_label,
                "Waktu Start": start_str,
                "Waktu Stop": "Masih Running...",
                "Durasi Sesi": dur_fmt,
                "Jarak Antar Sesi": gap_fmt,
                "Flow Switch": "OK (ON)" if fs_ok_seen else "NO FLOW (OFF)",
                "Status Akhir": "RUNNING",
                "_dur_min": round(dur_sec / 60.0, 2),
                "_gap_min": gap_min_val,
                "_sort": start_ts,
            })

    if not sessions:
        return pd.DataFrame()
    return pd.DataFrame(sessions).sort_values("_sort", ascending=False).reset_index(drop=True)


sess_df = extract_pump_sessions(valid_df, prev_df)

# --- 5 TAB UTAMA ---
tab_rh, tab_save, tab_trip, tab_ops, tab_query = st.tabs([
    "Running Hours",
    "Potensi Penghematan",
    "Total Trip & Alarm",
    "Operasi & Flow Switch",
    "Query Data Log",
])

# --- TAB 1: RUNNING HOURS ---
with tab_rh:
    p1_acc_val = float(latest["P1_RUN_HOURS"])
    p2_acc_val = float(latest["P2_RUN_HOURS"])

    c1, c2 = st.columns(2)
    c1.metric("Pompa 1 — Hari Ini", f"{float(latest['P1_DAILY_HOURS']):.2f} Jam", f"Akumulasi Total: {p1_acc_val:.2f} Jam")
    c2.metric("Pompa 2 — Hari Ini", f"{float(latest['P2_DAILY_HOURS']):.2f} Jam", f"Akumulasi Total: {p2_acc_val:.2f} Jam")
    st.divider()

    st.markdown(f"**Tren Jarak Waktu Antar-Sesi ({selected_date} | Skala 00:00 – 24:00 WIB)**")
    gap_df = sess_df.dropna(subset=["_gap_min"]).copy() if not sess_df.empty and "_gap_min" in sess_df.columns else pd.DataFrame()
    if not gap_df.empty:
        gap_df = gap_df.sort_values("_sort", ascending=True)
        gap_df["_ts_plot"] = pd.to_datetime(gap_df["_sort"]).dt.tz_localize(None)
        gap_df["_label_min"] = gap_df["_gap_min"].map(lambda v: f"{v:.1f} mnt")

        base_gap = alt.Chart(gap_df).encode(
            x=alt.X(
                "_ts_plot:T",
                title="Waktu Start Sesi (WIB)",
                scale=alt.Scale(domain=[day_start, day_end]),
                axis=alt.Axis(
                    format="%H:%M",
                    values=major_ticks,
                    labelAngle=-45,
                    grid=True,
                    gridOpacity=0.35,
                    tickCount=25,
                ),
            ),
            y=alt.Y(
                "_gap_min:Q",
                title="Jeda dari Sesi Sebelumnya (Menit)",
                scale=alt.Scale(zero=True, padding=15),
            ),
            tooltip=[
                alt.Tooltip("Pompa:N", title="Pompa"),
                alt.Tooltip("Waktu Start:N", title="Waktu Start"),
                alt.Tooltip("Jarak Antar Sesi:N", title="Jeda Antar-Sesi"),
                alt.Tooltip("_gap_min:Q", title="Total Menit", format=".1f"),
            ],
        )

        hover_gap = alt.selection_point(
            fields=["_ts_plot"],
            nearest=True,
            on="mouseover",
            empty=False,
        )
        gap_line = base_gap.mark_line(strokeWidth=2.5, color="#3b82f6")
        gap_pts = base_gap.mark_point(filled=True, color="#2563eb").encode(
            size=alt.condition(hover_gap, alt.value(140), alt.value(75)),
            opacity=alt.value(1),
        )
        gap_hover_target = base_gap.mark_point(size=250, opacity=0).add_params(hover_gap)
        minor_rules = (
            alt.Chart(minor_df)
            .mark_rule(color="#888888", opacity=0.10, strokeWidth=1)
            .encode(x="_dt:T")
        )
        st.altair_chart((minor_rules + gap_line + gap_pts + gap_hover_target).properties(height=270).interactive(bind_y=False), use_container_width=True)
    else:
        st.info("Belum cukup data sesi untuk menghitung jarak interval antar-sesi.")

    st.markdown(f"**Riwayat Sesi Operasi ({selected_date})**")
    if sess_df.empty:
        st.info("Tidak ada siklus pompa RUN tercatat pada tanggal ini.")
    else:
        disp_cols = [c for c in sess_df.columns if not c.startswith("_")]
        st.dataframe(sess_df[disp_cols], use_container_width=True, hide_index=True)

# --- TAB 2: POTENSI PENGHEMATAN ---
with tab_save:
    st.subheader("Estimasi Pemborosan & Perbandingan 2 Skenario Penghematan")
    with st.expander("⚙️ Atur Parameter Pompa & Tarif (Default: 2.2 kW | 85% | Rp 1.300/kWh | 120 LPM | Rp 8.500/m³)", expanded=False):
        p1, p2, p3, p4, p5 = st.columns(5)
        motor_kw = p1.number_input("Daya Motor (kW)", 0.37, 30.0, 2.2, 0.1)
        load_factor = p2.number_input("Faktor Beban (%)", 50, 100, 85, 5)
        tarif_listrik = p3.number_input("Tarif Listrik (Rp/kWh)", 500, 5000, 1300, 50)
        debit_lpm = p4.number_input("Debit Pompa (LPM)", 10, 1000, 120, 10)
        tarif_air = p5.number_input("Tarif Air (Rp/m³)", 0, 50000, 8500, 500)

    total_cycles_day, wasted_hours_day = 15.5, 3.1
    if not sess_df.empty and len(sess_df) >= 2:
        avg_d = float(sess_df["_dur_min"].mean())
        vg = sess_df["_gap_min"].dropna()
        avg_g = float(vg.mean()) if not vg.empty else 86.0
        total_cycles_day = 1440.0 / (avg_g + avg_d)
        wasted_hours_day = (max(1.0, total_cycles_day - 1.5) * avg_d) / 60.0

    wasted_hours_month, wasted_hours_year = wasted_hours_day * 30.0, wasted_hours_day * 365.0
    eff_kw = motor_kw * (load_factor / 100.0)
    kwh_month, kwh_year = wasted_hours_month * eff_kw, wasted_hours_year * eff_kw
    cost_elec_month, cost_elec_year = kwh_month * tarif_listrik, kwh_year * tarif_listrik
    m3_day = wasted_hours_day * ((debit_lpm * 60.0) / 1000.0)
    m3_month, m3_year = m3_day * 30.0, m3_day * 365.0
    cost_water_month, cost_water_year = m3_month * tarif_air, m3_year * tarif_air
    scen1_month, scen1_year = cost_elec_month, cost_elec_year
    scen2_month, scen2_year = cost_elec_month + cost_water_month, cost_elec_year + cost_water_year

    s1, s2, s3, s4 = st.columns(4)
    s1.metric("Proyeksi Frekuensi Start", "1 – 2x / hari", f"Turun ~88% (dari ~{total_cycles_day:.0f}x/hari)")
    s2.metric("Jam Jalan Pompa Dihemat", f"{wasted_hours_month:.1f} Jam / bln", f"±{wasted_hours_day:.2f} jam/hari ({wasted_hours_year:.0f} jam/thn)")
    s3.metric("Skenario 1: Check Valve (per Tahun)", f"Rp {scen1_year:,.0f}".replace(",", "."), f"Rp {scen1_month:,.0f} / bln (Listrik saja)".replace(",", "."))
    s4.metric("Skenario 2: Bocor Sanitair (per Tahun)", f"Rp {scen2_year:,.0f}".replace(",", "."), f"Rp {scen2_month:,.0f} / bln (Listrik + Air)".replace(",", "."))

    st.markdown("**Perbandingan Detail Skenario Penghematan**")
    comp_df = pd.DataFrame([
        {
            "Komponen Evaluasi": "Penyebab Fisik Utama",
            "Skenario 1: Backflow Check Valve ke GWT": "Air naik ke rooftank lalu turun kembali ke GWT (sirkulasi ulang)",
            "Skenario 2: Kebocoran Sanitair / Pipa Keluar": "Air keluar lewat kloset/urinoir/keran & terbuang ke drainase",
        },
        {
            "Komponen Evaluasi": "Jam Jalan Pompa Dihemat",
            "Skenario 1: Backflow Check Valve ke GWT": f"±{wasted_hours_day:.2f} jam/hari (±{wasted_hours_month:.0f} jam/bulan)",
            "Skenario 2: Kebocoran Sanitair / Pipa Keluar": f"±{wasted_hours_day:.2f} jam/hari (±{wasted_hours_month:.0f} jam/bulan)",
        },
        {
            "Komponen Evaluasi": "Energi Listrik Dihemat",
            "Skenario 1: Backflow Check Valve ke GWT": f"±{kwh_month:.0f} kWh/bulan ({kwh_year:,.0f} kWh/tahun)".replace(",", "."),
            "Skenario 2: Kebocoran Sanitair / Pipa Keluar": f"±{kwh_month:.0f} kWh/bulan ({kwh_year:,.0f} kWh/tahun)".replace(",", "."),
        },
        {
            "Komponen Evaluasi": "Penghematan Biaya Listrik",
            "Skenario 1: Backflow Check Valve ke GWT": f"Rp {cost_elec_month:,.0f} / bln (Rp {cost_elec_year:,.0f} / thn)".replace(",", "."),
            "Skenario 2: Kebocoran Sanitair / Pipa Keluar": f"Rp {cost_elec_month:,.0f} / bln (Rp {cost_elec_year:,.0f} / thn)".replace(",", "."),
        },
        {
            "Komponen Evaluasi": "Volume Air Bersih Dihemat",
            "Skenario 1: Backflow Check Valve ke GWT": "0 m³ (air tetap berada di dalam sistem GWT)",
            "Skenario 2: Kebocoran Sanitair / Pipa Keluar": f"±{m3_day:.1f} m³/hari (±{m3_month:.0f} m³/bulan)".replace(",", "."),
        },
        {
            "Komponen Evaluasi": "Penghematan Biaya Air",
            "Skenario 1: Backflow Check Valve ke GWT": "Rp 0",
            "Skenario 2: Kebocoran Sanitair / Pipa Keluar": f"Rp {cost_water_month:,.0f} / bln (Rp {cost_water_year:,.0f} / thn)".replace(",", "."),
        },
        {
            "Komponen Evaluasi": "TOTAL PENGHEMATAN RUPIAH",
            "Skenario 1: Backflow Check Valve ke GWT": f"Rp {scen1_month:,.0f} / bln | Rp {scen1_year:,.0f} / thn".replace(",", "."),
            "Skenario 2: Kebocoran Sanitair / Pipa Keluar": f"Rp {scen2_month:,.0f} / bln | Rp {scen2_year:,.0f} / thn".replace(",", "."),
        },
    ])
    st.dataframe(comp_df, use_container_width=True, hide_index=True)

    st.divider()
    st.subheader("Kalkulator Penghematan Mekanis & Komponen (Custom Item)")
    st.caption(
        "Tambah atau edit item komponen langsung di tabel bawah (klik tanda '+' di baris terbawah untuk menambah item baru). "
        "Perhitungan otomatis menarik data jam kerja & siklus start yang dihemat dari log PLC."
    )

    cycles_year_before = total_cycles_day * 365.0
    cycles_year_after = 1.5 * 365.0
    saved_cycles_year = max(0.0, cycles_year_before - cycles_year_after)
    saved_hours_year = wasted_hours_year

    st.info(
        f"Baseline Penghematan Terukur: **±{saved_cycles_year:,.0f} siklus start/tahun** "
        f"dan **±{saved_hours_year:,.0f} jam operasi/tahun**.".replace(",", ".")
    )

    default_items = pd.DataFrame([
        {"Nama Item / Komponen": "Mechanical Seal & Bearing Pompa", "Basis Umur Pakai": "Siklus Start", "Umur Standar": 15000, "Harga + Jasa (Rp)": 3500000},
        {"Nama Item / Komponen": "Kontaktor Magnetik Panel", "Basis Umur Pakai": "Siklus Start", "Umur Standar": 50000, "Harga + Jasa (Rp)": 850000},
        {"Nama Item / Komponen": "Check Valve Jalur Discharge", "Basis Umur Pakai": "Siklus Start", "Umur Standar": 30000, "Harga + Jasa (Rp)": 1200000},
        {"Nama Item / Komponen": "Rewinding / Overhaul Motor", "Basis Umur Pakai": "Jam Operasi", "Umur Standar": 15000, "Harga + Jasa (Rp)": 4500000},
    ])

    edited_items = st.data_editor(
        default_items,
        num_rows="dynamic",
        use_container_width=True,
        hide_index=True,
        column_config={
            "Nama Item / Komponen": st.column_config.TextColumn("Nama Item / Komponen", required=True),
            "Basis Umur Pakai": st.column_config.SelectboxColumn("Basis Umur Pakai", options=["Siklus Start", "Jam Operasi"], required=True),
            "Umur Standar": st.column_config.NumberColumn("Umur Standar (Siklus / Jam)", min_value=1, step=500, format="%d", required=True),
            "Harga + Jasa (Rp)": st.column_config.NumberColumn("Harga + Jasa (Rp)", min_value=0, step=50000, format="Rp %d", required=True),
        },
        key="mech_rab_editor",
    )

    calc_rows = []
    mech_save_year = 0.0
    for _, row in edited_items.iterrows():
        nama = str(row.get("Nama Item / Komponen", "")).strip()
        basis = str(row.get("Basis Umur Pakai", "Siklus Start"))
        umur = float(pd.to_numeric(row.get("Umur Standar", 0), errors="coerce") or 0)
        harga = float(pd.to_numeric(row.get("Harga + Jasa (Rp)", 0), errors="coerce") or 0)
        if not nama or umur <= 0:
            continue

        if basis == "Jam Operasi":
            hemat_beban = saved_hours_year
            satuan = "jam/thn"
        else:
            hemat_beban = saved_cycles_year
            satuan = "siklus/thn"

        hemat_rp_thn = (hemat_beban / umur) * harga
        mech_save_year += hemat_rp_thn
        calc_rows.append({
            "Item Komponen": nama,
            "Beban Dihemat / Tahun": f"{hemat_beban:,.0f} {satuan}".replace(",", "."),
            "Umur Standar": f"{umur:,.0f} {satuan.split('/')[0]}".replace(",", "."),
            "Harga Satuan": f"Rp {harga:,.0f}".replace(",", "."),
            "Penghematan / Tahun": f"Rp {hemat_rp_thn:,.0f}".replace(",", "."),
        })

    mech_save_month = mech_save_year / 12.0

    mm1, mm2, mm3 = st.columns(3)
    mm1.metric("Penghematan Mekanis (per Tahun)", f"Rp {mech_save_year:,.0f}".replace(",", "."), f"Rp {mech_save_month:,.0f} / bln (Total semua item)".replace(",", "."))
    mm2.metric("Grand Total Skenario 1 (per Tahun)", f"Rp {(scen1_year + mech_save_year):,.0f}".replace(",", "."), "Listrik + Mekanis (Backflow Check Valve)")
    mm3.metric("Grand Total Skenario 2 (per Tahun)", f"Rp {(scen2_year + mech_save_year):,.0f}".replace(",", "."), "Listrik + Air + Mekanis (Bocor Sanitair)")

    if calc_rows:
        st.markdown("**Rincian Hasil Perhitungan Penghematan Mekanis**")
        st.dataframe(pd.DataFrame(calc_rows), use_container_width=True, hide_index=True)

# --- TAB 3: TOTAL TRIP & ALARM ---
with tab_trip:
    st.subheader("Statistik Trip & Riwayat Gangguan")
    t1_now = int(latest["P1_TOTAL_TRIP"])
    t2_now = int(latest["P2_TOTAL_TRIP"])
    t1_plc = int(latest["P1_TRIP_COUNT"])
    t2_plc = int(latest["P2_TRIP_COUNT"])
    t1_delta = t1_now - int(first["P1_TOTAL_TRIP"])
    t2_delta = t2_now - int(first["P2_TOTAL_TRIP"])

    tc1, tc2, tc3 = st.columns(3)
    tc1.metric("Total Trip Pompa 1", f"{t1_now} Kali", f"+{t1_delta} hari ini | Sesi PLC: {t1_plc}x")
    tc2.metric("Total Trip Pompa 2", f"{t2_now} Kali", f"+{t2_delta} hari ini | Sesi PLC: {t2_plc}x")
    tc3.metric("Total Gabungan Trip", f"{t1_now + t2_now} Kali")

    st.markdown("**Kontrol Remote Reset Trip (%M20)**")
    if not CONTROL_PIN:
        st.warning("Fitur kontrol remote dinonaktifkan karena `CONTROL_PIN` belum diatur di file `.env`.")
    rcol1, rcol2, rcol3 = st.columns([1.2, 1.5, 1])
    with rcol1:
        pin_rst = st.text_input("PIN Otorisasi", type="password", key="pin_rst_trip", placeholder="Masukkan PIN")
    with rcol2:
        confirm_rst = st.checkbox("Konfirmasi: Kondisi fisik panel/pompa aman untuk Reset Trip", key="chk_rst_trip")
    with rcol3:
        st.markdown("<div style='height:28px;'></div>", unsafe_allow_html=True)
        can_reset = bool(CONTROL_PIN) and confirm_rst and bool(pin_rst.strip())
        if st.button("Reset Trip PLC Sekarang", type="primary", disabled=not can_reset, use_container_width=True):
            if not verify_control_pin(pin_rst):
                st.error("PIN otorisasi salah. Perintah Reset dibatalkan.")
            else:
                try:
                    rc = ModbusClient(host=PLC_IP, port=PLC_PORT, auto_open=True, auto_close=True, timeout=3.0)
                    if rc.write_single_coil(20, True):
                        time.sleep(0.5)
                        rc.write_single_coil(20, False)
                        st.success("Sinyal Reset (%M20) berhasil dikirim ke PLC! Klik Refresh / tunggu auto-refresh.")
                    else:
                        st.error("Gagal menulis ke PLC (coil %M20). Periksa koneksi jaringan.")
                except Exception as e:
                    st.error(f"Error Modbus: {e}")

    st.markdown(f"**Grafik Kejadian Trip Pompa ({selected_date} | Skala 00:00 – 24:00 WIB)**")
    trip_chart = make_daily_line_chart(valid_df, ["P1_TRIP", "P2_TRIP"], "Status Digital")
    if trip_chart is not None:
        st.altair_chart(trip_chart, use_container_width=True)

    st.markdown("**Daftar Kejadian Trip pada File Ini**")
    trip_events = valid_df[(valid_df["P1_TRIP"] == 1) | (valid_df["P2_TRIP"] == 1)]
    if trip_events.empty:
        st.success("Tidak ada kejadian TRIP tercatat pada file log ini.")
    else:
        cols_show = [c for c in ["Tanggal_WIB", "Waktu_WIB", "P1_TRIP", "P2_TRIP", "FS_P1", "FS_P2", "P1_TRIP_COUNT", "P2_TRIP_COUNT"] if c in trip_events.columns]
        st.dataframe(trip_events[cols_show].iloc[::-1], use_container_width=True)

# --- TAB 4: OPERASI & FLOW SWITCH ---
with tab_ops:
    st.subheader("Kontrol Remote Pompa 1 & Pompa 2")
    rem_state = {}
    try:
        rc_read = ModbusClient(host=PLC_IP, port=PLC_PORT, auto_open=True, auto_close=True, timeout=2.0)
        m_bits = rc_read.read_coils(21, 7)
        if m_bits is not None and len(m_bits) >= 7:
            rem_state = {
                "EFF_DUTY": int(m_bits[0]),
                "REM_RUN_P1": int(m_bits[2]),
                "REM_STOP_P1": int(m_bits[3]),
                "REM_RUN_P2": int(m_bits[4]),
                "REM_STOP_P2": int(m_bits[5]),
                "WEEKLY_P2": int(m_bits[6]),
            }
    except Exception:
        rem_state = {}

    if rem_state:
        duty_txt = "Pompa 2 (Backup / Exercise)" if rem_state["EFF_DUTY"] == 1 else "Pompa 1 (Utama)"
        wk_txt = "AKTIF (Minggu)" if rem_state["WEEKLY_P2"] == 1 else "Tidak Aktif (Senin – Sabtu)"
        st.caption(f"Giliran Operasi Saat Ini: **{duty_txt}**  |  Jadwal Exercise Mingguan: **{wk_txt}**")

    def format_mode_label(run_bit, stop_bit):
        if stop_bit == 1:
            return "⛔ Terkunci Stop (Nonaktif)"
        if run_bit == 1:
            return "▶️ Remote Run (Aktif)"
        return "🔄 Otomatis (Normal)"

    def send_pump_cmd(p_num, mode, pin_val):
        if not verify_control_pin(pin_val):
            st.error("PIN otorisasi salah. Perintah tidak dikirim ke PLC.")
            return
        try:
            rc = ModbusClient(host=PLC_IP, port=PLC_PORT, auto_open=True, auto_close=True, timeout=3.0)
            r_coil = 23 if p_num == 1 else 25
            s_coil = 24 if p_num == 1 else 26
            if mode == "run":
                ok = rc.write_single_coil(s_coil, False) and rc.write_single_coil(r_coil, True)
                msg = f"Perintah Remote Run untuk Pompa {p_num} berhasil diaktifkan."
            elif mode == "stop":
                ok = rc.write_single_coil(r_coil, False) and rc.write_single_coil(s_coil, True)
                msg = f"Pompa {p_num} berhasil dikunci Stop (Nonaktif). Tekan Auto untuk mengaktifkan kembali."
            else:
                ok = rc.write_single_coil(r_coil, False) and rc.write_single_coil(s_coil, False)
                msg = f"Pompa {p_num} telah dikembalikan ke mode Otomatis (Normal)."
            if ok:
                st.success(msg)
            else:
                st.error(f"Gagal mengirim perintah ke PLC untuk Pompa {p_num}.")
        except Exception as e:
            st.error(f"Gangguan koneksi ke PLC: {e}")

    if not CONTROL_PIN:
        st.warning("Tombol kontrol remote terkunci karena `CONTROL_PIN` belum diatur di file `.env`.")

    auth_c1, auth_c2 = st.columns([1, 2])
    with auth_c1:
        pin_ops = st.text_input("PIN Otorisasi Kontrol", type="password", key="pin_ops_ctrl", placeholder="Masukkan PIN")
    with auth_c2:
        st.markdown("<div style='height:28px;'></div>", unsafe_allow_html=True)
        chk_rem = st.checkbox("Aktifkan tombol kontrol remote (pengaman agar tidak tertekan tanpa sengaja)", key="chk_rem_ctrl")

    ops_unlocked = bool(CONTROL_PIN) and chk_rem and bool(pin_ops.strip())

    c_p1, c_p2 = st.columns(2)
    with c_p1:
        st.markdown("**Kontrol Pompa 1**")
        if rem_state:
            st.caption(f"Status Remote P1: **{format_mode_label(rem_state['REM_RUN_P1'], rem_state['REM_STOP_P1'])}**")
        b1a, b1b, b1c = st.columns(3)
        if b1a.button("▶ Run P1", key="btn_run_p1", type="primary", disabled=not ops_unlocked, use_container_width=True):
            send_pump_cmd(1, "run", pin_ops)
        if b1b.button("⛔ Stop P1", key="btn_stop_p1", disabled=not ops_unlocked, use_container_width=True):
            send_pump_cmd(1, "stop", pin_ops)
        if b1c.button("🔄 Auto P1", key="btn_auto_p1", disabled=not ops_unlocked, use_container_width=True):
            send_pump_cmd(1, "auto", pin_ops)

    with c_p2:
        st.markdown("**Kontrol Pompa 2**")
        if rem_state:
            st.caption(f"Status Remote P2: **{format_mode_label(rem_state['REM_RUN_P2'], rem_state['REM_STOP_P2'])}**")
        b2a, b2b, b2c = st.columns(3)
        if b2a.button("▶ Run P2", key="btn_run_p2", type="primary", disabled=not ops_unlocked, use_container_width=True):
            send_pump_cmd(2, "run", pin_ops)
        if b2b.button("⛔ Stop P2", key="btn_stop_p2", disabled=not ops_unlocked, use_container_width=True):
            send_pump_cmd(2, "stop", pin_ops)
        if b2c.button("🔄 Auto P2", key="btn_auto_p2", disabled=not ops_unlocked, use_container_width=True):
            send_pump_cmd(2, "auto", pin_ops)

    st.info(
        "**Catatan Pengoperasian:**
"
        "- **Stop:** Mengunci pompa agar tetap mati dan tidak akan menyala otomatis pada siklus berikutnya hingga tombol **Auto** ditekan kembali (atau tombol Reset pada panel fisik ditekan).
"
        "- **Run:** Memaksa pompa menyala secara remote selama panel berada pada posisi Auto, tegangan listrik normal, dan tangki membutuhkan air.
"
        "- **Auto:** Melepas perintah remote dan mengembalikan kendali pompa sepenuhnya ke jadwal otomatis panel."
    )

    st.divider()
    st.subheader(f"Status Operasi & Flow Switch ({selected_date} | Skala 00:00 – 24:00 WIB)")
    st.markdown("**Pompa 1: Command RUN vs Flow Switch (FS_P1)**")
    ops1_chart = make_daily_line_chart(valid_df, ["P1_RUN", "FS_P1", "P1_TRIP"], "Status Digital")
    if ops1_chart is not None:
        st.altair_chart(ops1_chart, use_container_width=True)

    st.markdown("**Pompa 2: Command RUN vs Flow Switch (FS_P2)**")
    ops2_chart = make_daily_line_chart(valid_df, ["P2_RUN", "FS_P2", "P2_TRIP"], "Status Digital")
    if ops2_chart is not None:
        st.altair_chart(ops2_chart, use_container_width=True)

# --- TAB 5: QUERY DATA LOG ---
with tab_query:
    st.subheader("Query & Filter Data Log Mentah")
    qf1, qf2, qf3 = st.columns(3)
    log_filter = qf1.multiselect(
        "Tipe Log",
        options=df["Log_Type"].unique().tolist(),
        default=df["Log_Type"].unique().tolist(),
    )
    only_trip = qf2.checkbox("Hanya baris TRIP aktif")
    jam_cari = qf3.text_input("Filter Jam (contoh: 15: atau 08:30)", "")

    q_df = df[df["Log_Type"].isin(log_filter)]
    if only_trip and "P1_TRIP" in q_df.columns:
        q_df = q_df[(q_df["P1_TRIP"] == 1) | (q_df["P2_TRIP"] == 1)]
    if jam_cari.strip():
        q_df = q_df[q_df["_waktu"].str.contains(jam_cari.strip(), na=False)]

    clean_table = q_df.drop(columns=["_ts", "_waktu"], errors="ignore").iloc[::-1]
    st.dataframe(clean_table, use_container_width=True)

    csv_bytes = clean_table.to_csv(index=False).encode("utf-8")
    st.download_button(
        label="Download Hasil Query (CSV)",
        data=csv_bytes,
        file_name=f"query_{selected_name}",
        mime="text/csv",
    )

# --- WIDGET GIF STATUS KUCING ---
if p1_trip or p2_trip or sys_color in ("red", "amber"):
    cat_file = os.path.join(ASSET_DIR, "kucing_panik.gif")
    cat_caption = "🚨 ALARM / TRIP! Petugas Panik!"
    cat_border = "#ef4444"
elif p1_run or p2_run:
    cat_file = os.path.join(ASSET_DIR, "kucing_kerja.gif")
    cat_caption = "⚡ Pompa RUN — Sedang Mengisi..."
    cat_border = "#22c55e"
else:
    cat_file = os.path.join(ASSET_DIR, "kucing_tidur.gif")
    cat_caption = "💤 Pompa Standby — Aman"
    cat_border = "#6b7280"

if os.path.exists(cat_file):
    with open(cat_file, "rb") as cf:
        cat_b64 = base64.b64encode(cf.read()).decode("utf-8")

    st.sidebar.divider()
    st.sidebar.markdown(
        f"""
        <div style="text-align:center;padding:8px;border-radius:12px;border:1px solid {cat_border};">
            <img src="data:image/gif;base64,{cat_b64}" style="width:150px;border-radius:8px;" alt="status-kucing">
            <div style="font-size:0.8rem;font-weight:600;margin-top:6px;">{cat_caption}</div>
        </div>
        """,
        unsafe_allow_html=True,
    )

if auto_refresh:
    time.sleep(15)
    st.rerun()
