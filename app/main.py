import asyncio
import os
import csv
import io
from contextlib import asynccontextmanager
from typing import Optional
from fastapi import FastAPI, Query, BackgroundTasks, UploadFile, File, Response
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse, FileResponse
from fastapi.templating import Jinja2Templates
from starlette.requests import Request

from app.database import (
    init_db,
    upsert_devices,
    query_devices,
    get_stats,
    get_db_connection,
    create_device,
    update_device,
    delete_device
)
from app.parser import parse_inventory_workbook, parse_device_csv
from app.monitor import run_scan_cycle, probe_device

EXCEL_PATH = os.environ.get("EXCEL_PATH", os.path.join(os.path.dirname(os.path.dirname(__file__)), "devices.xlsx"))
# Check fallback locations if default EXCEL_PATH is not found
if not os.path.isfile(EXCEL_PATH):
    base_dir = os.path.dirname(os.path.dirname(__file__))
    for candidate in ["devices.xlsx", "device-inventory.xlsx", "inventory.xlsx"]:
        cand_path = os.path.join(base_dir, candidate)
        if os.path.isfile(cand_path):
            EXCEL_PATH = cand_path
            break

SCAN_INTERVAL = int(os.environ.get("SCAN_INTERVAL", "60"))
DEFAULT_REMOTE_PASSWORD = os.environ.get("DEFAULT_REMOTE_PASSWORD", "")
KIOSK_REMOTE_PASSWORD = os.environ.get("KIOSK_REMOTE_PASSWORD", "")

templates = Jinja2Templates(directory=os.path.join(os.path.dirname(__file__), "templates"))

is_scanning = False
active_sse_queues = set()

async def background_monitoring_loop():
    """Periodic background scan of all devices in the database."""
    global is_scanning
    # Wait for app startup
    await asyncio.sleep(2)
    while True:
        try:
            if not is_scanning:
                is_scanning = True
                devices = query_devices()
                if devices:
                    summary = await run_scan_cycle(devices)
                    # Broadcast to SSE clients if any
                    stats = get_stats()
                    for q in list(active_sse_queues):
                        try:
                            await q.put({"type": "scan_completed", "summary": summary, "stats": stats})
                        except Exception:
                            active_sse_queues.discard(q)
                is_scanning = False
        except Exception as e:
            print(f"Error in background monitor: {e}")
            is_scanning = False
        await asyncio.sleep(SCAN_INTERVAL)

@asynccontextmanager
async def lifespan(app: FastAPI):
    # 1. Initialize database schema
    init_db()

    # 2. Check if database has devices; if empty, import from Excel
    existing_count = get_db_connection().execute("SELECT COUNT(*) FROM devices").fetchone()[0]
    if existing_count == 0 and os.path.isfile(EXCEL_PATH):
        print(f"Initial load: parsing devices from {EXCEL_PATH}...")
        parsed = parse_inventory_workbook(EXCEL_PATH)
        upsert_devices(parsed)
        print(f"Successfully loaded {len(parsed)} devices into database.")

    # 3. Start background monitoring task
    monitor_task = asyncio.create_task(background_monitoring_loop())
    yield
    monitor_task.cancel()

from fastapi.middleware.gzip import GZipMiddleware

app = FastAPI(
    title="Network Infrastructure Monitor",
    description="High-performance async device monitoring and dashboard for branch networks",
    version="1.0.0",
    lifespan=lifespan
)
app.add_middleware(GZipMiddleware, minimum_size=1000)

@app.get("/", response_class=HTMLResponse)
async def serve_dashboard(request: Request):
    return templates.TemplateResponse("index.html", {"request": request})

@app.get("/api/devices")
async def get_devices_api(
    region: Optional[str] = Query(None),
    branch: Optional[str] = Query(None),
    device_type: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    search: Optional[str] = Query(None)
):
    devices = query_devices(
        region=region,
        branch=branch,
        device_type=device_type,
        status=status,
        search=search
    )
    return {"total": len(devices), "devices": devices}

@app.get("/api/stats")
async def get_stats_api():
    stats = get_stats()
    stats["is_scanning"] = is_scanning
    return stats

@app.post("/api/scan")
async def trigger_scan(background_tasks: BackgroundTasks):
    global is_scanning
    if is_scanning:
        return JSONResponse({"status": "already_running", "message": "Scan already in progress."}, status_code=409)

    async def _scan_job():
        global is_scanning
        is_scanning = True
        try:
            devices = query_devices()
            await run_scan_cycle(devices)
        finally:
            is_scanning = False

    background_tasks.add_task(_scan_job)
    return {"status": "started", "message": "Scan initiated in background."}

@app.get("/api/devices/{device_id}")
async def get_device_by_id(device_id: int):
    conn = get_db_connection()
    row = conn.execute("SELECT * FROM devices WHERE id = ?", (device_id,)).fetchone()
    conn.close()
    if not row:
        return JSONResponse({"status": "not_found", "message": f"Device {device_id} not found"}, status_code=404)
    return dict(row)

@app.get("/api/devices/{device_id}/rdp")
async def download_rdp_file(device_id: int):
    conn = get_db_connection()
    row = conn.execute("SELECT * FROM devices WHERE id = ?", (device_id,)).fetchone()
    conn.close()
    if not row:
        return JSONResponse({"status": "not_found", "message": f"Device {device_id} not found"}, status_code=404)
    dev = dict(row)
    ip = dev["ip"]
    name = dev["device_name"] or "RemotePC"
    safe_name = "".join(c for c in name if c.isalnum() or c in (' ', '_', '-')).strip()
    rdp_content = f"""screen mode id:i:2
use multimon:i:0
desktopwidth:i:1920
desktopheight:i:1080
session bpp:i:32
winposstr:s:0,1,0,0,800,600
compression:i:1
keyboardhook:i:2
audiomode:i:0
redirectprinters:i:1
redirectclipboard:i:1
drivestoredirect:s:*
displayconnectionbar:i:1
autoreconnection enabled:i:1
prompt for credentials:i:1
full address:s:{ip}
administrative session:i:1
"""
    safe_name = "".join(c for c in name if c.isascii() and (c.isalnum() or c in ('_', '-'))).strip() or "Device"
    return Response(
        content=rdp_content,
        media_type="application/x-rdp",
        headers={"Content-Disposition": f'attachment; filename="connect_{safe_name}_{ip}.rdp"'}
    )

@app.get("/api/devices/{device_id}/anydesk-cmd")
@app.get("/api/devices/{device_id}/anydesk-bat")
async def download_anydesk_cmd(device_id: int):
    conn = get_db_connection()
    row = conn.execute("SELECT * FROM devices WHERE id = ?", (device_id,)).fetchone()
    conn.close()
    if not row:
        return JSONResponse({"status": "not_found", "message": f"Device {device_id} not found"}, status_code=404)
    dev = dict(row)
    anydesk_id = (dev.get("anydesk_id") or "").strip()
    clean_id = anydesk_id.replace(" ", "")
    name = dev.get("device_name") or "Device"
    safe_name = "".join(c for c in name if c.isascii() and (c.isalnum() or c in ('_', '-'))).strip() or "Device"
    is_kiosk = "kiosk" in (dev.get("device_type") or "").lower() or "kiosk" in (dev.get("device_name") or "").lower()
    pwd = KIOSK_REMOTE_PASSWORD if is_kiosk else DEFAULT_REMOTE_PASSWORD
    
    cmd_content = f"""@echo off
chcp 65001 >nul
title Network Monitor AnyDesk - {safe_name} ({clean_id})
set "id={clean_id}"
if "%id%"=="" (
    if not "%~1"=="" (set "id=%~1") else (set /p id= Type destination : )
)

set "ANYDESK_PATH=C:\\Program Files (x86)\\AnyDesk\\AnyDesk.exe"
if not exist "%ANYDESK_PATH%" (
    if exist "C:\\Program Files\\AnyDesk\\AnyDesk.exe" set "ANYDESK_PATH=C:\\Program Files\\AnyDesk\\AnyDesk.exe"
    if exist "%LOCALAPPDATA%\\Programs\\AnyDesk\\AnyDesk.exe" set "ANYDESK_PATH=%LOCALAPPDATA%\\Programs\\AnyDesk\\AnyDesk.exe"
    if exist "%LOCALAPPDATA%\\AnyDesk\\AnyDesk.exe" set "ANYDESK_PATH=%LOCALAPPDATA%\\AnyDesk\\AnyDesk.exe"
)

powershell -ep bypass -WindowStyle Hidden -Command "'{pwd}' | &'%ANYDESK_PATH%' %id% --with-password"
"""
    cmd_content = cmd_content.replace("\n", "\r\n")
    return Response(
        content=cmd_content,
        media_type="application/x-bat",
        headers={"Content-Disposition": f'attachment; filename="Anydesk_{safe_name}_{clean_id}.bat"'}
    )

@app.get("/api/tools/anydesk-auto-login-setup")
@app.get("/api/tools/anydesk-setup")
async def download_anydesk_setup():
    setup_bat = """@echo off
chcp 65001 >nul
title ติดตั้งระบบ AnyDesk Auto-Login สำหรับ Network Monitor
color 0A
echo =====================================================================
echo    Network Infrastructure Monitor - AnyDesk Auto-Login Setup
echo    ติดตั้งระบบส่งรหัสผ่านอัตโนมัติเข้า AnyDesk
echo =====================================================================
echo.
echo กำลังติดตั้งและตั้งค่าระบบ AnyDesk Auto-Launcher ใน Windows (HKCU)...

set "TARGET_DIR=%LOCALAPPDATA%\\NetworkMonitor"
if not exist "%TARGET_DIR%" mkdir "%TARGET_DIR%"
set "LAUNCHER=%TARGET_DIR%\\anydesk_auto_launcher.bat"

(
echo @echo off
echo setlocal enabledelayedexpansion
echo set "RAW=%%~1"
echo set "RAW=!RAW:anydesk:=!"
echo set "RAW=!RAW:/=!"
echo for /f "tokens=1 delims=?" %%%%a in ("!RAW!"^) do set "TARGET_ID=%%%%a"
echo set "TARGET_ID=!TARGET_ID: =!"
echo set "TARGET_ID=!TARGET_ID:/=!"
echo set "PWD="
echo echo !RAW! ^| findstr /i "kiosk" ^>nul 2^>^&1
echo set "ANYDESK_PATH=C:\\Program Files (x86)\\AnyDesk\\AnyDesk.exe"
echo if not exist "!ANYDESK_PATH!" (
echo     if exist "C:\\Program Files\\AnyDesk\\AnyDesk.exe" set "ANYDESK_PATH=C:\\Program Files\\AnyDesk\\AnyDesk.exe"
echo     if exist "%%LOCALAPPDATA%%\\Programs\\AnyDesk\\AnyDesk.exe" set "ANYDESK_PATH=%%LOCALAPPDATA%%\\Programs\\AnyDesk\\AnyDesk.exe"
echo     if exist "%%LOCALAPPDATA%%\\AnyDesk\\AnyDesk.exe" set "ANYDESK_PATH=%%LOCALAPPDATA%%\\AnyDesk\\AnyDesk.exe"
echo )
echo if "!PWD!"=="" (
echo     start "" "!ANYDESK_PATH!" !TARGET_ID!
echo ) else (
echo     powershell -ep bypass -WindowStyle Hidden -Command "'!PWD!' | &'!ANYDESK_PATH!' !TARGET_ID! --with-password"
echo )
) > "%LAUNCHER%"

reg add "HKCU\\Software\\Classes\\anydesk" /ve /d "URL:AnyDesk Protocol (Network Monitor)" /f >nul
reg add "HKCU\\Software\\Classes\\anydesk" /v "URL Protocol" /d "" /f >nul
reg add "HKCU\\Software\\Classes\\anydesk\\shell\\open\\command" /ve /d "\"%LAUNCHER%\" \"%%1\"" /f >nul

echo.
echo =====================================================================
echo [สำเร็จ] ติดตั้งระบบ AnyDesk Auto-Login เรียบร้อยแล้ว!
echo =====================================================================
echo.
pause
"""
    setup_bat = setup_bat.replace("\n", "\r\n")
    return Response(
        content=setup_bat,
        media_type="application/x-bat",
        headers={"Content-Disposition": 'attachment; filename="NetworkMonitor_AnyDesk_Setup.bat"'}
    )

@app.get("/api/tools/anydesk-restore")
async def download_anydesk_restore():
    restore_bat = """@echo off
chcp 65001 >nul
title คืนค่า AnyDesk Protocol เป็นค่าเริ่มต้น
reg delete "HKCU\\Software\\Classes\\anydesk" /f >nul 2>&1
echo =====================================================================
echo [สำเร็จ] คืนค่า AnyDesk Protocol ดั้งเดิมของ Windows เรียบร้อยแล้ว
echo =====================================================================
pause
"""
    restore_bat = restore_bat.replace("\n", "\r\n")
    return Response(
        content=restore_bat,
        media_type="application/x-bat",
        headers={"Content-Disposition": 'attachment; filename="NetworkMonitor_AnyDesk_Restore.bat"'}
    )

@app.post("/api/devices/{device_id}/probe-ports")
async def probe_device_ports(device_id: int):
    import time
    conn = get_db_connection()
    row = conn.execute("SELECT * FROM devices WHERE id = ?", (device_id,)).fetchone()
    conn.close()
    if not row:
        return JSONResponse({"status": "not_found", "message": f"Device {device_id} not found"}, status_code=404)
    dev = dict(row)
    ip = dev["ip"]

    target_ports = [
        {"port": 7070, "name": "AnyDesk Remote / File Transfer", "tag": "anydesk", "protocol": "TCP"},
        {"port": 445, "name": "SMB File Share (แชร์ไฟล์ Windows)", "tag": "smb", "protocol": "TCP"},
        {"port": 3389, "name": "Windows Remote Desktop (RDP)", "tag": "rdp", "protocol": "TCP"},
        {"port": 80, "name": "HTTP Web Interface", "tag": "http", "protocol": "TCP"},
        {"port": 9100, "name": "Printer RAW Port", "tag": "printer", "protocol": "TCP"}
    ]

    async def _test_port(p_info):
        port = p_info["port"]
        start = time.perf_counter()
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(ip, port),
                timeout=1.0
            )
            writer.close()
            await writer.wait_closed()
            dur = round((time.perf_counter() - start) * 1000, 1)
            return {**p_info, "open": True, "latency_ms": dur}
        except Exception:
            return {**p_info, "open": False, "latency_ms": -1.0}

    results = await asyncio.gather(*[_test_port(p) for p in target_ports])
    return {
        "status": "ok",
        "ip": ip,
        "device_name": dev["device_name"],
        "ports": results
    }

@app.post("/api/devices/{device_id}/ping-detailed")
async def ping_detailed(device_id: int):
    import time, platform, re
    conn = get_db_connection()
    row = conn.execute("SELECT * FROM devices WHERE id = ?", (device_id,)).fetchone()
    conn.close()
    if not row:
        return JSONResponse({"status": "not_found", "message": f"Device {device_id} not found"}, status_code=404)
    dev = dict(row)
    ip = dev["ip"]

    is_win = platform.system().lower() == "windows"
    cmd = ["ping", "-n", "3", "-w", "1000", ip] if is_win else ["ping", "-c", "3", "-W", "2", ip]
    
    start_time = time.perf_counter()
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL
        )
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=5.0)
        out_str = stdout.decode('utf-8', errors='ignore')
        is_ok = proc.returncode == 0

        # Parse avg latency
        latencies = [float(x) for x in re.findall(r'time[=<](\d+(?:\.\d+)?)\s*ms', out_str, re.I)]
        avg_lat = round(sum(latencies) / len(latencies), 1) if latencies else (-1.0 if not is_ok else 15.0)

        # Update database with new ping result
        from app.database import update_device_status_batch
        status_val = "online" if is_ok else "down"
        update_device_status_batch([{
            "ip": ip,
            "device_type": dev["device_type"],
            "status": status_val,
            "latency_ms": avg_lat
        }])

        return {
            "status": "ok",
            "ip": ip,
            "is_online": is_ok,
            "latency_ms": avg_lat,
            "latencies": latencies,
            "raw_output": out_str.strip()
        }
    except Exception as e:
        return {
            "status": "error",
            "ip": ip,
            "is_online": False,
            "latency_ms": -1.0,
            "error": str(e)
        }

@app.post("/api/scan/device/{ip}")
async def scan_single_device(ip: str):
    conn = get_db_connection()
    dev_row = conn.execute("SELECT * FROM devices WHERE ip = ? LIMIT 1", (ip,)).fetchone()
    conn.close()

    if not dev_row:
        return JSONResponse({"status": "not_found", "message": f"IP {ip} not found"}, status_code=404)

    dev_dict = dict(dev_row)
    semaphore = asyncio.Semaphore(1)
    res = await probe_device(dev_dict, semaphore)
    from app.database import update_device_status_batch
    update_device_status_batch([res])

    conn = get_db_connection()
    updated = dict(conn.execute("SELECT * FROM devices WHERE ip = ? AND device_type = ?", (ip, dev_dict["device_type"])).fetchone())
    conn.close()
    return {"status": "ok", "device": updated}

@app.post("/api/scan/branch/{branch_identifier}")
async def scan_branch_devices(branch_identifier: str):
    from urllib.parse import unquote
    clean_identifier = unquote(branch_identifier).strip()

    # Query devices for this branch
    devices = query_devices(branch=clean_identifier)
    if not devices:
        conn = get_db_connection()
        rows = conn.execute(
            "SELECT * FROM devices WHERE branch_name LIKE ? OR branch_code LIKE ?",
            (f"%{clean_identifier}%", f"%{clean_identifier}%")
        ).fetchall()
        conn.close()
        devices = [dict(r) for r in rows]

    if not devices:
        return JSONResponse({"status": "not_found", "message": f"Branch '{clean_identifier}' not found"}, status_code=404)

    semaphore = asyncio.Semaphore(50)
    tasks = [probe_device(d, semaphore) for d in devices]
    results = await asyncio.gather(*tasks)

    from app.database import update_device_status_batch
    update_device_status_batch(results)

    # Re-query updated devices
    ids = [d["id"] for d in devices]
    conn = get_db_connection()
    placeholders = ",".join("?" for _ in ids)
    updated_rows = conn.execute(f"SELECT * FROM devices WHERE id IN ({placeholders})", ids).fetchall()
    conn.close()

    updated_devices = [dict(r) for r in updated_rows]
    online_count = sum(1 for d in updated_devices if d.get("status") == "online")
    down_count = len(updated_devices) - online_count

    stats = get_stats()
    # Broadcast to SSE clients
    for q in list(active_sse_queues):
        try:
            await q.put({
                "type": "branch_scanned",
                "branch": clean_identifier,
                "summary": {"total": len(updated_devices), "online": online_count, "down": down_count},
                "stats": stats
            })
        except Exception:
            active_sse_queues.discard(q)

    return {
        "status": "ok",
        "branch": clean_identifier,
        "count": len(updated_devices),
        "online": online_count,
        "down": down_count,
        "devices": updated_devices,
        "stats": stats
    }

@app.post("/api/sync-excel")
async def sync_excel(file: Optional[UploadFile] = File(None)):
    filepath = EXCEL_PATH
    if file:
        filepath = os.path.join(os.path.dirname(EXCEL_PATH), "uploaded_" + file.filename)
        with open(filepath, "wb") as f:
            content = await file.read()
            f.write(content)

    if not os.path.isfile(filepath):
        return JSONResponse({"status": "error", "message": f"File not found or is a directory: {filepath}"}, status_code=404)

    parsed = parse_inventory_workbook(filepath)
    upsert_devices(parsed)
    return {"status": "ok", "imported_count": len(parsed)}

# ==========================================
# ADMIN MANAGEMENT APIS (CRUD, IMPORT, EXPORT)
# ==========================================

@app.post("/api/admin/devices")
async def admin_create_device(request: Request):
    try:
        data = await request.json()
        if not data.get("ip"):
            return JSONResponse({"status": "error", "message": "กรุณาระบุ IP Address"}, status_code=400)
        
        new_id = create_device(data)
        
        # Broadcast update
        stats = get_stats()
        for q in list(active_sse_queues):
            try:
                await q.put({"type": "device_created", "stats": stats, "device_id": new_id})
            except Exception:
                active_sse_queues.discard(q)
                
        return {"status": "ok", "id": new_id, "message": "เพิ่มอุปกรณ์สำเร็จ"}
    except Exception as e:
        return JSONResponse({"status": "error", "message": str(e)}, status_code=500)

@app.put("/api/admin/devices/{device_id}")
async def admin_update_device(device_id: int, request: Request):
    try:
        data = await request.json()
        success = update_device(device_id, data)
        if not success:
            return JSONResponse({"status": "error", "message": "ไม่พบอุปกรณ์ที่ต้องการแก้ไข"}, status_code=404)
        
        # Broadcast update
        stats = get_stats()
        for q in list(active_sse_queues):
            try:
                await q.put({"type": "device_updated", "stats": stats, "device_id": device_id})
            except Exception:
                active_sse_queues.discard(q)
                
        return {"status": "ok", "message": "อัปเดตข้อมูลอุปกรณ์สำเร็จ"}
    except Exception as e:
        return JSONResponse({"status": "error", "message": str(e)}, status_code=500)

@app.delete("/api/admin/devices/{device_id}")
async def admin_delete_device(device_id: int):
    try:
        success = delete_device(device_id)
        if not success:
            return JSONResponse({"status": "error", "message": "ไม่พบอุปกรณ์ที่ต้องการลบ"}, status_code=404)
        
        # Broadcast update
        stats = get_stats()
        for q in list(active_sse_queues):
            try:
                await q.put({"type": "device_deleted", "stats": stats, "device_id": device_id})
            except Exception:
                active_sse_queues.discard(q)
                
        return {"status": "ok", "message": "ลบอุปกรณ์สำเร็จ"}
    except Exception as e:
        return JSONResponse({"status": "error", "message": str(e)}, status_code=500)

# ==========================================
# STANDARD IMPORT & EXPORT TEMPLATES
# ==========================================

TEMPLATE_HEADERS = [
    "IP Address*",
    "ประเภทอุปกรณ์ (Device Type)*",
    "ชื่ออุปกรณ์ (Device Name)",
    "ตำแหน่ง (Position)",
    "รหัสสาขา (Branch Code)",
    "ชื่อสาขา (Branch Name)*",
    "ภูมิภาค (Region)*",
    "AnyDesk ID",
    "Serial Number (S/N)",
    "รหัสทรัพย์สิน (Asset Tag)",
    "หัวหน้าศูนย์ / ผู้ดูแล (Supervisor)",
    "หมายเหตุ (Details)"
]

TEMPLATE_SAMPLE_ROWS = [
    [
        "10.10.1.10", "Workstation PC", "PC-001", "Counter 1", "BR-001",
        "Branch 01 (Central)", "Central", "123456789", "SN10001", "AST-0001",
        "John Doe (Supervisor)", "Front-office Counter Workstation"
    ],
    [
        "10.10.1.20", "Manager NB", "NB-001", "Notebook Manager", "BR-001",
        "Branch 01 (Central)", "Central", "123456790", "SN10002", "AST-0002",
        "John Doe (Supervisor)", "Branch Manager Notebook"
    ],
    [
        "10.10.2.10", "Network Printer", "Printer-01", "Counter Area", "BR-001",
        "Branch 01 (Central)", "Central", "", "", "AST-0003",
        "John Doe (Supervisor)", "Office Network Laser Printer"
    ],
    [
        "10.10.2.11", "Card Printer (Fargo)", "CardPrinter-01", "Card Printing Unit", "BR-001",
        "Branch 01 (Central)", "Central", "", "HDP-9872", "",
        "John Doe (Supervisor)", "ID Card Production Printer"
    ],
    [
        "10.10.3.10", "NVR/CCTV", "NVR-01", "Security Room", "BR-001",
        "Branch 01 (Central)", "Central", "", "", "",
        "John Doe (Supervisor)", "Branch Security CCTV Recorder"
    ],
    [
        "10.10.4.10", "Self-Service Kiosk", "Kiosk-01", "Self-Service Lobby", "BR-001",
        "Branch 01 (Central)", "Central", "123456791", "", "",
        "John Doe (Supervisor)", "Customer Self-Service Kiosk"
    ],
    [
        "10.10.4.11", "Android Box (Queue)", "QueueBox-01", "Display Screen 1", "BR-001",
        "Branch 01 (Central)", "Central", "", "", "",
        "John Doe (Supervisor)", "Public Queue Display Unit"
    ]
]

@app.get("/api/template/download")
async def download_import_template():
    """Download standardized import template with sample records (UTF-8 BOM for Microsoft Excel)."""
    output = io.StringIO()
    output.write('\ufeff')
    writer = csv.writer(output)
    writer.writerow(TEMPLATE_HEADERS)
    for row in TEMPLATE_SAMPLE_ROWS:
        writer.writerow(row)

    csv_data = output.getvalue()
    return Response(
        content=csv_data,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="Device_Import_Template.csv"'}
    )

@app.post("/api/admin/import-excel")
async def admin_import_excel(file: UploadFile = File(...)):
    try:
        fn = file.filename.lower()
        if not (fn.endswith('.xlsx') or fn.endswith('.csv')):
            return JSONResponse({"status": "error", "message": "กรุณาอัปโหลดไฟล์สกุล Excel (.xlsx) หรือ Template (.csv)"}, status_code=400)
        
        content = await file.read()
        if len(content) == 0:
            return JSONResponse({"status": "error", "message": "ไฟล์ที่อัปโหลดว่างเปล่า"}, status_code=400)
            
        if fn.endswith('.csv'):
            text = content.decode('utf-8-sig', errors='ignore')
            parsed = parse_device_csv(text)
        else:
            with open(EXCEL_PATH, "wb") as f:
                f.write(content)
            parsed = parse_inventory_workbook(EXCEL_PATH)

        if not parsed:
            return JSONResponse({"status": "error", "message": "ไม่พบข้อมูลอุปกรณ์ที่ถูกต้องในไฟล์ กรุณาตรวจสอบว่ามีข้อมูล IP Address และคอลัมน์ตรงตาม Template"}, status_code=400)
        
        upsert_devices(parsed)
        
        # Trigger background probe/stats
        stats = get_stats()
        for q in list(active_sse_queues):
            try:
                await q.put({"type": "data_imported", "stats": stats, "imported_count": len(parsed)})
            except Exception:
                active_sse_queues.discard(q)
                
        return {
            "status": "ok",
            "imported_count": len(parsed),
            "message": f"นำเข้าข้อมูลเรียบร้อยแล้ว (รวม {len(parsed)} อุปกรณ์)"
        }
    except Exception as e:
        return JSONResponse({"status": "error", "message": f"เกิดข้อผิดพลาดในการประมวลผลไฟล์: {str(e)}"}, status_code=500)

@app.get("/api/admin/download-excel")
async def admin_download_excel():
    if not os.path.isfile(EXCEL_PATH):
        return JSONResponse({"status": "error", "message": "ไม่พบไฟล์ Excel Master บนเซิร์ฟเวอร์"}, status_code=404)
    return FileResponse(
        path=EXCEL_PATH,
        filename="devices.xlsx",
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )

@app.get("/api/export/csv")
async def export_devices_csv(branch: Optional[str] = Query(None)):
    if branch and branch != "all":
        from urllib.parse import unquote
        clean_branch = unquote(branch).strip()
        devices = query_devices(branch=clean_branch)
        if not devices:
            conn = get_db_connection()
            rows = conn.execute(
                "SELECT * FROM devices WHERE branch_name LIKE ? OR branch_code LIKE ?",
                (f"%{clean_branch}%", f"%{clean_branch}%")
            ).fetchall()
            conn.close()
            devices = [dict(r) for r in rows]
        safe_branch = "".join(c for c in clean_branch if c.isalnum() or c in (' ', '_', '-')).strip() or "Branch"
        filename = f"Branch_{safe_branch}_Report.csv"
    else:
        devices = query_devices()
        filename = "Network_Device_Report.csv"

    output = io.StringIO()
    # Write UTF-8 BOM for Microsoft Excel Thai language compatibility
    output.write('\ufeff')
    writer = csv.writer(output)
    writer.writerow([
        "สถานะ (Status)",
        "IP Address",
        "ประเภทอุปกรณ์ (Device Type)",
        "ชื่ออุปกรณ์ (Device Name)",
        "ตำแหน่ง (Position)",
        "รหัสสาขา (Branch Code)",
        "ชื่อสาขา (Branch Name)",
        "ภูมิภาค (Region)",
        "AnyDesk ID",
        "Serial Number (S/N)",
        "รหัสทรัพย์สิน (Asset Tag)",
        "หัวหน้าศูนย์ / ผู้ดูแล (Supervisor)",
        "ความหน่วง (Latency ms)",
        "อัตราพร้อมใช้งาน (Uptime %)",
        "ตรวจสอบล่าสุด (Last Checked)",
        "หมายเหตุ (Details)"
    ])
    for d in devices:
        writer.writerow([
            d.get("status", "unknown").upper(),
            d.get("ip", ""),
            d.get("device_type", ""),
            d.get("device_name", ""),
            d.get("position", ""),
            d.get("branch_code", ""),
            d.get("branch_name", ""),
            d.get("region", ""),
            d.get("anydesk_id", ""),
            d.get("serial_number", ""),
            d.get("asset_tag", ""),
            d.get("supervisor", ""),
            d.get("latency_ms", -1),
            f"{d.get('uptime_percent', 100.0)}%",
            d.get("last_checked", ""),
            d.get("details", "")
        ])

    csv_data = output.getvalue()
    return Response(
        content=csv_data,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'}
    )

@app.get("/api/stream")
async def sse_event_stream():
    """Server-Sent Events for real-time dashboard updates."""
    queue = asyncio.Queue()
    active_sse_queues.add(queue)

    async def event_generator():
        try:
            while True:
                data = await queue.get()
                import json
                yield f"data: {json.dumps(data, ensure_ascii=False)}\n\n"
        except asyncio.CancelledError:
            active_sse_queues.discard(queue)

    return StreamingResponse(event_generator(), media_type="text/event-stream")
