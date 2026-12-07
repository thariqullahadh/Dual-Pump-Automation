import os
import time
import sqlite3
import builtins
import pandas as pd
import streamlit as st
from streamlit.web.server.websocket_headers import _get_websocket_headers

st.set_page_config(page_title="Monitoring Pompa Air - ITB", layout="wide")


def get_client_ip() -> str:
    headers = _get_websocket_headers()
    if not headers:
        return "Local/LAN"
    forwarded = headers.get("X-Forwarded-For", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return headers.get("X-Real-Ip", headers.get("Host", "Local/LAN"))


@st.cache_resource
def get_online_tracker() -> dict:
    return {}


now = time.time()
client_ip = get_client_ip()
tracker = get_online_tracker()
tracker[client_ip] = now

stale_ips = [ip for ip, ts in tracker.items() if now - ts > 25]
for ip in stale_ips:
    del tracker[ip]

online_ips = list(tracker.keys())
st.session_state["online_ips"] = online_ips
st.session_state["client_ip"] = client_ip
builtins.ONLINE_IPS = online_ips
builtins.CLIENT_IP = client_ip


def home_page():
    st.title("Overview Sistem Pompa Kampus — ITB")
    st.caption("Monitoring Terpusat Utilitas Air Bersih & Booster Pump")

    base_dir = os.path.dirname(os.path.abspath(__file__))
    labtek_db = os.path.join(base_dir, "plc_data.db")
    kimia_db = os.path.join(base_dir, "plc_kimia.db")

    col_a, col_b = st.columns(2)

    with col_a:
        with st.container(border=True):
            st.subheader("?? Labtek IX C")
            st.caption("Transfer Pump GWT ? Rooftank (PLC Omron CP2E)")
            if os.path.exists(labtek_db):
                try:
                    conn = sqlite3.connect(labtek_db, timeout=5)
                    row = pd.read_sql_query(
                        "SELECT * FROM pump_logs WHERE Log_Type != 'DISCONNECTED' ORDER BY id DESC LIMIT 1",
                        conn,
                    )
                    conn.close()
                    if not row.empty:
                        r = row.iloc[0]
                        p1_run = int(r.get("P1_RUN", 0)) == 1
                        p2_run = int(r.get("P2_RUN", 0)) == 1
                        p1_trip = int(r.get("P1_TRIP", 0)) == 1
                        p2_trip = int(r.get("P2_TRIP", 0)) == 1
                        if p1_trip or p2_trip:
                            status_txt = "?? ALARM / TRIP"
                        elif p1_run or p2_run:
                            status_txt = "? RUNNING"
                        else:
                            status_txt = "? STANDBY / READY"
                        st.metric("Status Operasional", status_txt, f"Update: {r['Tanggal_WIB']} {r['Waktu_WIB']} WIB")
                    else:
                        st.info("Database terbentuk, menunggu data log pertama.")
                except Exception as e:
                    st.warning(f"Gagal membaca database Labtek IX C: {e}")
            else:
                st.warning("Database `plc_data.db` belum ditemukan.")

    with col_b:
        with st.container(border=True):
            st.subheader("?? Gedung Kimia")
            st.caption("Multi-Pump Booster VSD Schneider ATV12HU22M2")
            if os.path.exists(kimia_db):
                st.metric("Status Operasional", "? ONLINE", "Database Telemetry Aktif")
            else:
                st.metric("Status Operasional", "?? INSTALASI & PEMROGRAMAN", "Menunggu Koneksi Panel ke Jaringan ITB")


pg = st.navigation([
    st.Page(home_page, title="Home", icon="??", default=True),
    st.Page("view_labtek.py", title="Dashboard Pompa Labtek IX C", icon="??"),
    st.Page("view_kimia.py", title="Dashboard Pompa Gedung Kimia", icon="??"),
])

st.sidebar.divider()
st.sidebar.markdown(f"**Pengunjung Aktif ({len(online_ips)} IP)**")
for item in online_ips:
    st.sidebar.markdown(f"- `{item}`" + (" *(Anda)*" if item == client_ip else ""))

pg.run()