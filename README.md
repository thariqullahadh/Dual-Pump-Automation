# Dual-Pump Automation & IoT Monitoring System (Labtek IX C)

An end-to-end industrial automation, electrical control, and real-time telemetry solution designed for the water transfer pump system at **Labtek IX C, Institut Teknologi Bandung (ITB)**. 

This project bridges Operational Technology (OT) and Information Technology (IT) by integrating a **Schneider Modicon M221 PLC** with a lightweight Python/SQLite data logger, a **Streamlit** analytics dashboard, and automated **Telegram/WhatsApp** alerting.

![Dashboard Preview](docs/photos/dashboard-preview.png)

---

## Key Features

### 1. Industrial Control & Protection (PLC & Panel)
* **Duty / Backup Alternation:** Automated pump alternation logic to balance mechanical wear between Pump 1 and Pump 2.
* **Scheduled Backup Exercise:** Periodic automatic test-run routine to prevent mechanical seizure on the standby pump.
* **Sensor-Based Dry-Run & Trip Protection:** Relies directly on **paddle flow switches** for trip detection (eliminating traditional Thermal Overload Relays for faster dry-run fault response), **Omron 61F-G1** Water Level Controllers (WLC), and **Phase Failure Relays**.
* **Fault Latching & Counters:** Persistent fault latching requiring manual/remote reset, paired with real-time trip and running-hour counters.

### 2. Telemetry & Edge Data Logging
* **Modbus TCP Polling:** A background Python service running on an Ubuntu VM polls PLC coils and holding registers over the local network.
* **Lightweight Storage:** Stores operational states, session intervals, and fault events locally in an **SQLite** database for zero-maintenance persistence.

### 3. Web Dashboard & Remote Alerting
* **Streamlit Analytics UI:** Displays live pump status, running-hour comparisons, pump cycle intervals, and estimated operational cost/energy savings.
* **Resilient Bot Notifications:** Routes instant fault alerts and remote status commands to Telegram via **Cloudflare Workers** (bypassing local API handshake/rate-limit constraints) alongside WhatsApp notifications via **WAHA**.

---

## System Architecture

```text
[Field Sensors: Omron 61F WLC, Flow Switches, Phase Relay]
                          │
                          ▼
         [Schneider TM221CE16R PLC (Ladder Logic)]
                          │ (Modbus TCP / Ethernet)
                          ▼
       [Ubuntu VM: Python Logger ──► SQLite DB]
                 │                     │
                 ▼                     ▼
        [Cloudflare Workers]    [Streamlit Web UI]
                 │                     │
                 ▼                     ▼
         [Telegram Alert]   [Operator Browser / VPN]
