# Network Infrastructure Monitor 🌐

> High-performance real-time network device monitoring and branch infrastructure dashboard with async probing, remote diagnostics, and containerized Docker deployment.

---

## 🚀 Overview

**Network Infrastructure Monitor** is a modern, lightweight, high-concurrency network monitoring platform designed for multi-branch organizations, IT operations teams, and enterprise environments.

It continuously tracks the availability, latency, and status of hundreds of network endpoints (Workstations, Servers, Laptops, Printers, Cameras/NVRs, and Kiosks) across diverse branch subnets, providing an intuitive web dashboard, live alerts, and instant remote administration tools.

---

## ✨ Features

- **⚡ High-Concurrency Async Probing Engine**: Powered by Python `asyncio` with semaphore control, capable of sweeping 600+ IP addresses in under 3 seconds with minimal CPU and memory usage.
- **📊 Real-time Modern Dashboard**: Dark-mode web interface styled with Tailwind CSS and Lucide icons, featuring live Server-Sent Events (SSE) status updates.
- **📁 Excel & CSV Import/Export**:
  - Automatically loads and parses Excel workbooks (`devices.xlsx`, `inventory.xlsx`) or CSV files.
  - Built-in **Admin Control Center** with a downloadable standardized template (`/api/template/download`).
  - Supports live synchronization and CSV export of network health reports.
- **🛠️ Integrated Remote Access Tools**:
  - **1-Click AnyDesk Launch**: Open AnyDesk sessions directly from the browser, with one-click copy for AnyDesk ID and Computer Name.
  - **RDP File Generator**: Dynamically generates and downloads pre-configured Windows Remote Desktop (`.rdp`) files with clipboard and drive sharing.
  - **SMB Network Share**: Instant one-click copy of Administrative UNC share paths (`\\<IP>\c$`) for rapid file transfers.
  - **Live Port Diagnostics**: Quick TCP port connectivity testing (AnyDesk 7070, SMB 445, RDP 3389, HTTP 80, JetDirect 9100).
- **🔊 Visual & Audio Alerts**: Notification chime when devices go down or recover, complete with toggleable sound controls.
- **🐳 Docker Ready**: Zero-configuration deployment with Docker Compose and persistent SQLite storage.

---

## 🏗️ Architecture & Project Structure

```text
network-monitor/
├── docker-compose.yml          # Production Docker Compose specification
├── Dockerfile                  # Container build instructions (Python 3.11 slim)
├── requirements.txt            # Python dependencies (FastAPI, Uvicorn, OpenPyXL, etc.)
├── .env.example                # Configuration template
├── .gitignore                  # Git ignore rules for databases and local Excel files
├── README.md                   # Project documentation
├── app/
│   ├── __init__.py
│   ├── main.py                 # FastAPI REST APIs, SSE endpoints, and lifecycle
│   ├── monitor.py              # High-concurrency async ICMP/TCP probing engine
│   ├── parser.py               # Flexible Excel & CSV workbook parser
│   ├── database.py             # SQLite WAL persistence and analytics
│   └── templates/
│       └── index.html          # Responsive single-page web dashboard
├── data/
│   └── .gitkeep                # SQLite database persistent storage volume
└── skills/
    └── network-monitor/
        └── SKILL.md            # Agent skill specification
```

---

## 🚦 Quick Start

### 1. Clone the Repository
```bash
git clone https://github.com/kemops/network-monitor.git
cd network-monitor
```

### 2. Configure Environment
Create your `.env` configuration file:
```bash
cp .env.example .env
```

Edit `.env` to set your custom parameters (e.g., ports, ping timeout, scan interval, and optional remote passwords).

### 3. Launch with Docker Compose
```bash
docker compose up -d
```

### 4. Access the Dashboard
Open your web browser and navigate to:
```text
http://localhost:8085
```

---

## ⚙️ Configuration Reference (`.env`)

| Variable | Default | Description |
|---|---|---|
| `PORT` | `8085` | Web dashboard port on host |
| `SCAN_INTERVAL` | `60` | Frequency of automatic background ping sweeps (seconds) |
| `MAX_CONCURRENCY` | `100` | Maximum simultaneous async ping probes |
| `PING_TIMEOUT` | `1.5` | ICMP probe timeout before marking host Down (seconds) |
| `DEMO_MODE` | `false` | Set to `true` to simulate mock latency/statuses for testing |
| `DB_PATH` | `/app/data/monitor.db` | Path to persistent SQLite database inside container |
| `EXCEL_PATH` | `/app/devices.xlsx` | Path to inventory Excel file (optional fallback) |
| `DEFAULT_REMOTE_PASSWORD` | | Default password for remote desktop / launcher helpers |
| `KIOSK_REMOTE_PASSWORD` | | Specific password for kiosk devices |

---

## 📋 REST API Endpoints

| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/api/stats` | Retrieve aggregate network health statistics |
| `GET` | `/api/devices` | Query devices with filters (region, status, type, search) |
| `GET` | `/api/devices/{id}` | Get detailed specification and status for a single device |
| `POST` | `/api/scan` | Trigger an immediate full network sweep |
| `POST` | `/api/devices/{id}/probe-ports` | Test connectivity to critical remote ports |
| `POST` | `/api/devices/{id}/ping-detailed` | Run 3-packet ICMP latency and loss test |
| `GET` | `/api/devices/{id}/rdp` | Download auto-generated `.rdp` file |
| `GET` | `/api/template/download` | Download standardized CSV device import template |
| `POST` | `/api/upload-excel` | Upload and import an Excel/CSV inventory file |
| `GET` | `/api/export/csv` | Export current network status report as CSV |
| `GET` | `/api/events` | Server-Sent Events (SSE) live update stream |

---

## 🛡️ License

This project is licensed under the MIT License - see the LICENSE file for details.
