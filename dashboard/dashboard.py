import base64
import json
import os
import sqlite3
import time
import pandas as pd
import streamlit as st
from dotenv import load_dotenv

load_dotenv(os.path.expanduser("~/.env"))

st.set_page_config(page_title="Monitoring Pompa Terpusat ITB", layout="wide")
st.markdown("""
<style>
    section[data-testid="stSidebar"] div[data-testid="stVerticalBlock"] { gap: 0.45rem; }
</style>
""", unsafe_allow_html=True)

# --- PENGUNJUNG AKTIF REAL-TIME ---
@st.cache_resource
def get_visitors():
    return {}

def track_ip():
    store = get_visitors()
    now = time.time()
    sid, ip = "default", "Unknown"
    try:
        from streamlit.runtime.scriptrunner import get_script_run_ctx
        from streamlit.runtime import get_instance
        ctx = get_script_run_ctx()
        if ctx:
            sid = ctx.session_id
            rt = get_instance()
            c = rt.get_client(sid)
            for obj in (c, getattr(c, "_session", None), getattr(c, "ws", None)):
                req = getattr(obj, "request", None)
                if req and getattr(req, "remote_ip", None):
                    ip = req.remote_ip
                    break
    except Exception:
        pass
    if ip == "Unknown":
        try:
            for h in ["X-Forwarded-For", "X-Real-Ip", "CF-Connecting-IP"]:
                v = st.context.headers.get(h)
                if v:
                    ip = v.split(",")[0].strip()
                    break
        except Exception:
            pass
    if ip == "Unknown":
        try:
            import subprocess
            out = subprocess.check_output(["ss", "-tnH", "state", "established", f"( sport = :{os.getenv('Labtek9C_Streamlit_Port', '8501')} )"], text=True, timeout=1)
            peers = [ln.split()[3].rsplit(":", 1)[0].strip("[]") for ln in out.splitlines() if len(ln.split()) >= 4]
            if peers:
                ip = peers[-1]
        except Exception:
            pass
    store[sid] = {"ip": ip, "ts": now}
    for k in [k for k, v in store.items() if now - v["ts"] > 25]:
        del store[k]
    return ip, sorted({v["ip"] for v in store.values()})

CLIENT_IP, ONLINE_IPS = track_ip()


# --- PROTEKSI LOGIN DASHBOARD ---
DASHBOARD_PASSWORD = os.getenv("Labtek9C_Dashboard_Pass", "")
if "authenticated" not in st.session_state:
    st.session_state.authenticated = False

if not st.session_state.authenticated:
    st.title("Monitoring Pompa Terpusat ITB")
    with st.form("login_form"):
        pwd = st.text_input("Masukkan Password Akses:", type="password")
        submitted = st.form_submit_button("Masuk")
        if submitted:
            if pwd == DASHBOARD_PASSWORD:
                st.session_state.authenticated = True
                st.rerun()
            else:
                st.error("Password salah.")
    st.stop()

# --- LOAD KONFIGURASI GEDUNG ---
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SITES = [
    {"id": "labtek", "name": "Labtek IX C", "short_name": "Labtek IX C", "status": "active", "ip": os.getenv("Labtek9C_IP", ""), "db_file": "plc_data.db", "view_script": "view_labtek.py"},
    {"id": "kimia", "name": "Gedung Kimia", "short_name": "Gedung Kimia", "status": "planned", "ip": "10.9.x.x", "db_file": "plc_kimia.db", "view_script": "view_kimia.py"},
]

@st.cache_data
def get_gif_b64(filename):
    path = os.path.join(BASE_DIR, filename)
    if not os.path.exists(path):
        return ""
    with open(path, "rb") as f:
        return base64.b64encode(f.read()).decode("utf-8")

if "main_nav_radio" not in st.session_state:
    st.session_state.main_nav_radio = "🏠 Overview Semua Gedung"

def go_to_site(target_label):
    st.session_state.main_nav_radio = target_label

# --- NAVIGASI SIDEBAR ---
st.sidebar.markdown("### 🏢 Navigasi Gedung")
nav_options = ["🏠 Overview Semua Gedung"] + [f"💧 {s['short_name']}" for s in SITES]
selected_nav = st.sidebar.radio(
    "Pilih Tampilan:",
    nav_options,
    label_visibility="collapsed",
    key="main_nav_radio"
)
st.sidebar.markdown("<hr style='margin: 8px 0; border-color: rgba(128,128,128,0.25);'>", unsafe_allow_html=True)

def get_labtek_summary(db_file):
    db_path = os.path.join(BASE_DIR, db_file)
    if not os.path.exists(db_path):
        return "OFFLINE", "OFFLINE", "-"
    try:
        conn = sqlite3.connect(db_path)
        tbls = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall()]
        target_tbl = "pump_logs" if "pump_logs" in tbls else (tbls[0] if tbls else None)
        if not target_tbl:
            conn.close()
            return "OFFLINE", "OFFLINE", "-"
        df = pd.read_sql_query(f"SELECT * FROM {target_tbl} ORDER BY id DESC LIMIT 1", conn)
        conn.close()
        if df.empty:
            return "OFFLINE", "OFFLINE", "-"
        row = df.iloc[0]
        ts = f"{row.get('Tanggal_WIB', '')} {row.get('Waktu_WIB', '')}".strip()
        log_type = str(row.get("Log_Type", ""))
        if "DISCONNECTED" in log_type:
            return "DISCONNECTED", "DISCONNECTED", ts
        if row.get("P1_TRIP", 0) == 1 or row.get("P2_TRIP", 0) == 1:
            return "TRIP", "TRIP", ts
        if row.get("P1_RUN", 0) == 1:
            return "RUNNING", "RUNNING (Pompa 1)", ts
        if row.get("P2_RUN", 0) == 1:
            return "RUNNING", "RUNNING (Pompa 2)", ts
        return "STANDBY", "STANDBY", ts
    except Exception as e:
        return "ERROR", f"ERROR: {e}", "-"

# --- ROUTING HALAMAN ---
main_canvas = st.empty()
with main_canvas.container():
    if selected_nav == "🏠 Overview Semua Gedung":
        auto_refresh_ov = st.sidebar.checkbox("Auto-refresh (15 detik)", value=True, key="ar_overview")

        st.title("🏢 Overview Sistem Pompa Kampus ITB")
        st.caption(f"Pemantauan Terpusat Multi-Gedung • Pengunjung Aktif: {len(ONLINE_IPS)} IP")

        @st.fragment(run_every=15 if auto_refresh_ov else None)
        def render_overview_cards():
            cols = st.columns(len(SITES))

            for idx, site in enumerate(SITES):
                with cols[idx]:
                    with st.container(border=True):
                        st.subheader(site["name"])
                        st.caption(f"IP PLC: `{site['ip']}`")

                        if site["status"] == "planned":
                            st.warning("🚧 **Dalam Tahap Instalasi**")
                            st.write("Update Terakhir: *Menunggu komisioning*")
                            site_gif, site_cap = None, None
                        else:
                            state, label, ts = get_labtek_summary(site["db_file"])
                            if state == "RUNNING":
                                st.info(f"🔵 **{label}**")
                                site_gif, site_cap = "kucing_kerja.gif", "💦 Pompa Sedang Bekerja Mengisi Toren"
                            elif state == "STANDBY":
                                st.success(f"🟢 **{label}**")
                                site_gif, site_cap = "kucing_tidur.gif", "💤 Semua Sistem Standby — Aman"
                            elif state in ("TRIP", "DISCONNECTED", "ERROR"):
                                st.error(f"🔴 **{label}**")
                                site_gif, site_cap = "kucing_panik.gif", "🚨 Perhatian — Ada Gangguan Pompa / Koneksi!"
                            else:
                                st.warning(f"🟡 **{label}**")
                                site_gif, site_cap = "kucing_tidur.gif", "💤 Semua Sistem Standby — Aman"
                            st.write(f"Update Terakhir: `{ts}`")

                        if st.button(
                            f"Buka Detail {site['short_name']} →",
                            key=f"btn_{site['id']}",
                            on_click=go_to_site,
                            args=(f"💧 {site['short_name']}",),
                            use_container_width=True
                        ):
                            st.rerun(scope="app")

                    b64 = get_gif_b64(site_gif) if site_gif else None
                    if b64:
                        st.markdown(
                            f"""
                            <div style="display:flex; flex-direction:column; align-items:center; justify-content:center; margin-top:12px; padding:14px; border-radius:12px; border:1px solid rgba(128,128,128,0.2);">
                                <img src="data:image/gif;base64,{b64}" width="110" style="border-radius:8px;" />
                                <p style="margin-top:8px; margin-bottom:0; font-weight:600; font-size:13px; text-align:center;">{site_cap}</p>
                            </div>
                            """,
                            unsafe_allow_html=True,
                        )

        render_overview_cards()

    else:
        target_site = next((s for s in SITES if f"💧 {s['short_name']}" == selected_nav), None)
        if target_site and target_site.get("view_script"):
            script_name = target_site["view_script"]
            with open(os.path.join(BASE_DIR, script_name), "r") as f:
                code = f.read()
            exec(compile(code, script_name, "exec"), globals())
