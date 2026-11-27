---
name: network-monitor
description: Automated network monitoring, asset inventory parsing, and containerized dashboard deployment for multi-branch IT infrastructure. Analyzes enterprise subnets, executes high-concurrency async ICMP/TCP probing, serves a real-time web dashboard, provides 1-click AnyDesk remote control & file transfer, dynamic RDP file downloads, SMB folder path generation, and live port diagnostics across nationwide branch networks. Trigger on /network-monitor, branch infrastructure audits, or network monitoring setup.
---

# Network Infrastructure Monitor

Operate, monitor, troubleshoot, and remotely control multi-branch IT infrastructure and network endpoints using high-concurrency asynchronous probing and containerized web dashboards.

## Core Capabilities

1. **Excel / CSV Asset Extraction & Subnet Mapping**: Parse multi-sheet branch inventories (`devices.xlsx` / `Device_Import_Template.csv`) without proprietary dependencies, mapping hundreds of devices across multiple centers to their respective VLAN subnets, with precise device type classification separating Workstations, Manager Notebooks, Servers, Printers, NVRs, and Kiosks.
2. **Unified Branch Card Grouping**: Automatically groups Workstation PCs, Manager NBs, NVR cameras, Self-Service Kiosks, and Network Printers under canonical branch cards with live status counts.
3. **Interactive Device Modal & File Transfer**:
   - **AnyDesk 1-Click Launch & Auto-Password**: Triggers `anydesk:<id>` directly from browser, integrates with protocol launcher, copies device ID / computer name to clipboard, and generates unattended access helpers.
   - **Windows RDP (.rdp) Generator**: Dynamically downloads pre-configured Remote Desktop connection files with clipboard and drive redirection enabled.
   - **Network Folder / SMB Share**: Instant 1-click copy of `\\<IP>\c$` for pasting into File Explorer (Win+R) to copy and send files directly.
   - **Live Port & Service Diagnostics**: Real-time async testing of AnyDesk (7070), SMB (445), RDP (3389), Web (80), and Raw Print (9100).
4. **High-Concurrency Probing Engine**: Asynchronously ping 600+ endpoints simultaneously via Python `asyncio` + ICMP/TCP with controlled semaphores (completing full network sweeps in seconds).
5. **Containerized Web Dashboard**: Production-ready Docker Compose deployment with live SSE updates, audio alerts with visible Mute / Unmute state toggle, responsive modal controls, and Admin Import/Export capabilities.

---

## Generic Subnet Architecture Specification

Branch environments typically operate on structured subnet slices (e.g. `10.<branch_id>.<vlan>.<host>` or `192.168.<branch_id>.<host>`):

| Equipment Type | Typical Role | Monitoring Protocol | Port (if TCP) | Remote & Diagnostic Tools |
|---|---|---|---|---|
| **Workstation PCs** | Counter & Operations | ICMP Echo (Ping) | AnyDesk (7070) | AnyDesk / RDP / SMB Share (`\\IP\c$`) |
| **Branch Manager Laptops** | Management & Admin | ICMP Echo (Ping) | SMB (445), RDP (3389) | AnyDesk / RDP / SMB Share (`\\IP\c$`) |
| **Self-Service Kiosks** | Interactive Customer Kiosk | ICMP Echo / TCP | 80 / HTTP | AnyDesk / Web Portal |
| **Display / Queue Boxes** | Information Displays | ICMP Echo / TCP | 80 / HTTP | Web Admin |
| **NVR & CCTV Security** | Video Surveillance | ICMP Echo / RTSP / Web | 80 / 554 / 8000 | RTSP / Web Browser |
| **Document Printers** | Office Printing | ICMP Echo / RAW Port | 9100 / JetDirect | RAW IP 9100 / Web JetAdmin |
| **Specialized Card Printers** | ID / Card Printing | ICMP Echo / RAW Port | 9100 / JetDirect | Diagnostic Utility |

---

## Deployment Workflow (Best Practice)

### 1. Prerequisites Check
Ensure Docker with Compose V2 is active on the host machine:
```bash
docker --version
docker compose version
```

### 2. Configure Environment
Copy `.env.example` to `.env` and set desired passwords:
```bash
cp .env.example .env
```

### 3. Launch the Stack
Run in detached mode from the project root:
```bash
docker compose up -d
```

### 4. Verify Health & Logs
Check container initialization and health check status:
```bash
docker compose ps
docker compose logs -f network-monitor
```

Access the dashboard at: **`http://localhost:8085`** *(Configured via `PORT=8085` in `.env`)*

---

## Operational Commands & APIs

### Device Detail & Remote Tools
- **Get Device Specs**: `GET /api/devices/{id}`
- **Download RDP File**: `GET /api/devices/{id}/rdp`
- **Download AnyDesk Auto-Login Script**: `GET /api/devices/{id}/anydesk-cmd`
- **Probe Open Ports**: `POST /api/devices/{id}/probe-ports`
- **Detailed 3-Packet Ping**: `POST /api/devices/{id}/ping-detailed`
- **Network-wide Instant Scan**: `POST /api/scan`
- **Download Standard Import Template**: `GET /api/template/download`
- **Export Health Report**: `GET /api/export/csv`

---

## Remote File Transfer Methods

### Method 1: AnyDesk Instant 1-Click Launch with Auto-Password
1. Click on any device card on the dashboard.
2. In the modal, click the green **"เปิด AnyDesk ทันที"** button or copy AnyDesk ID / Computer Name.
3. If using unattended password launcher scripts (`NetworkMonitor_AnyDesk_Setup.bat`), AnyDesk opens and authenticates automatically using the configured remote passwords in `.env`.
4. In AnyDesk, select the **File Transfer** mode to upload/download files to the branch computer.

### Method 2: Windows File Sharing (SMB Direct)
1. Click **"คัดลอก Path ส่งไฟล์"** (e.g. `\\10.32.12.11\c$`).
2. Press `Win + R` on Windows, paste the path, and press Enter.
3. Drag and drop files directly into the destination directory.

### Method 3: Remote Desktop (RDP) with Drive Redirection
1. Click **"ดาวน์โหลดไฟล์ .RDP"**.
2. Open the downloaded `.rdp` file. Your local drives and clipboard are shared with the remote machine for copy-paste file transfers.
