import os
import sqlite3
import json
from datetime import datetime
from typing import List, Dict, Optional, Any

DB_PATH = os.environ.get("DB_PATH", os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "monitor.db"))

def get_db_connection() -> sqlite3.Connection:
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn

def init_db():
    conn = get_db_connection()
    with conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS devices (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ip TEXT NOT NULL,
                device_type TEXT NOT NULL,
                device_name TEXT NOT NULL,
                position TEXT,
                branch_code TEXT,
                branch_name TEXT,
                region TEXT,
                anydesk_id TEXT,
                serial_number TEXT,
                asset_tag TEXT,
                supervisor TEXT,
                details TEXT,
                status TEXT DEFAULT 'unknown',
                latency_ms REAL DEFAULT -1,
                last_checked TEXT,
                consecutive_fails INTEGER DEFAULT 0,
                total_checks INTEGER DEFAULT 0,
                successful_checks INTEGER DEFAULT 0,
                uptime_percent REAL DEFAULT 100.0,
                UNIQUE(ip, device_type)
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_devices_ip ON devices(ip)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_devices_region ON devices(region)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_devices_branch ON devices(branch_code)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_devices_branch_name ON devices(branch_name)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_devices_status ON devices(status)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_devices_type ON devices(device_type)")

        conn.execute("""
            CREATE TABLE IF NOT EXISTS scan_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                total_scanned INTEGER,
                online_count INTEGER,
                down_count INTEGER,
                duration_sec REAL
            )
        """)
    conn.close()

def upsert_devices(devices: List[Dict[str, Any]]):
    conn = get_db_connection()
    with conn:
        for d in devices:
            if d["device_type"] == "Workstation PC":
                conn.execute("DELETE FROM devices WHERE ip = ? AND device_type = 'Manager NB'", (d["ip"],))
            elif d["device_type"] == "Manager NB":
                conn.execute("DELETE FROM devices WHERE ip = ? AND device_type = 'Workstation PC'", (d["ip"],))

        for d in devices:
            conn.execute("""
                INSERT INTO devices (
                    ip, device_type, device_name, position,
                    branch_code, branch_name, region,
                    anydesk_id, serial_number, asset_tag,
                    supervisor, details
                ) VALUES (
                    :ip, :device_type, :device_name, :position,
                    :branch_code, :branch_name, :region,
                    :anydesk_id, :serial_number, :asset_tag,
                    :supervisor, :details
                )
                ON CONFLICT(ip, device_type) DO UPDATE SET
                    device_name = excluded.device_name,
                    position = excluded.position,
                    branch_code = excluded.branch_code,
                    branch_name = excluded.branch_name,
                    region = excluded.region,
                    anydesk_id = excluded.anydesk_id,
                    serial_number = excluded.serial_number,
                    asset_tag = excluded.asset_tag,
                    supervisor = excluded.supervisor,
                    details = excluded.details
            """, d)
    conn.close()

def update_device_status_batch(results: List[Dict[str, Any]]):
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn = get_db_connection()
    with conn:
        for r in results:
            ip = r["ip"]
            dtype = r["device_type"]
            status = r["status"]
            latency = r["latency_ms"]
            
            is_success = 1 if status == "online" else 0
            
            conn.execute("""
                UPDATE devices SET
                    status = ?,
                    latency_ms = ?,
                    last_checked = ?,
                    consecutive_fails = CASE WHEN ? = 'down' THEN consecutive_fails + 1 ELSE 0 END,
                    total_checks = total_checks + 1,
                    successful_checks = successful_checks + ?,
                    uptime_percent = ROUND(CAST((successful_checks + ?) AS REAL) / (total_checks + 1) * 100, 1)
                WHERE ip = ? AND device_type = ?
            """, (status, latency, now_str, status, is_success, is_success, ip, dtype))
    conn.close()

def log_scan_summary(total: int, online: int, down: int, duration: float):
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn = get_db_connection()
    with conn:
        conn.execute("""
            INSERT INTO scan_logs (timestamp, total_scanned, online_count, down_count, duration_sec)
            VALUES (?, ?, ?, ?, ?)
        """, (now_str, total, online, down, duration))
    conn.close()

def query_devices(
    region: Optional[str] = None,
    branch: Optional[str] = None,
    device_type: Optional[str] = None,
    status: Optional[str] = None,
    search: Optional[str] = None
) -> List[Dict[str, Any]]:
    conn = get_db_connection()
    sql = "SELECT * FROM devices WHERE 1=1"
    params = []

    if region and region != "all":
        sql += " AND region = ?"
        params.append(region)
    if branch and branch != "all":
        sql += " AND (branch_code = ? OR branch_name = ?)"
        params.extend([branch, branch])
    if device_type and device_type != "all":
        sql += " AND device_type = ?"
        params.append(device_type)
    if status and status != "all":
        sql += " AND status = ?"
        params.append(status)
    if search:
        search_pattern = f"%{search}%"
        sql += """ AND (
            ip LIKE ? OR
            device_name LIKE ? OR
            branch_name LIKE ? OR
            branch_code LIKE ? OR
            position LIKE ? OR
            anydesk_id LIKE ? OR
            serial_number LIKE ? OR
            supervisor LIKE ?
        )"""
        params.extend([search_pattern] * 8)

    sql += """ ORDER BY 
        region ASC, 
        branch_name ASC, 
        CASE device_type 
            WHEN 'Workstation PC' THEN 1 
            WHEN 'Manager NB' THEN 2 
            WHEN 'NVR/CCTV' THEN 3 
            WHEN 'Self-Service Kiosk' THEN 4 
            WHEN 'Network Printer' THEN 5 
            WHEN 'Card Printer (Fargo)' THEN 6 
            ELSE 7 
        END, 
        ip ASC"""
    cursor = conn.execute(sql, params)
    rows = [dict(row) for row in cursor.fetchall()]
    conn.close()
    return rows

def get_stats() -> Dict[str, Any]:
    conn = get_db_connection()
    total = conn.execute("SELECT COUNT(*) FROM devices").fetchone()[0]
    online = conn.execute("SELECT COUNT(*) FROM devices WHERE status = 'online'").fetchone()[0]
    down = conn.execute("SELECT COUNT(*) FROM devices WHERE status = 'down'").fetchone()[0]
    unknown = conn.execute("SELECT COUNT(*) FROM devices WHERE status = 'unknown'").fetchone()[0]

    avg_latency_row = conn.execute("SELECT AVG(latency_ms) FROM devices WHERE status = 'online' AND latency_ms > 0").fetchone()
    avg_latency = round(avg_latency_row[0], 1) if avg_latency_row and avg_latency_row[0] is not None else 0.0

    # Group by region
    region_rows = conn.execute("""
        SELECT region,
               COUNT(*) as total,
               SUM(CASE WHEN status = 'online' THEN 1 ELSE 0 END) as online,
               SUM(CASE WHEN status = 'down' THEN 1 ELSE 0 END) as down
        FROM devices
        GROUP BY region
        ORDER BY total DESC
    """).fetchall()

    # Group by device type
    type_rows = conn.execute("""
        SELECT device_type,
               COUNT(*) as total,
               SUM(CASE WHEN status = 'online' THEN 1 ELSE 0 END) as online,
               SUM(CASE WHEN status = 'down' THEN 1 ELSE 0 END) as down
        FROM devices
        GROUP BY device_type
        ORDER BY total DESC
    """).fetchall()

    # Distinct lists for UI dropdowns
    regions = [r[0] for r in conn.execute("SELECT DISTINCT region FROM devices WHERE region IS NOT NULL AND region != '' ORDER BY region").fetchall()]
    branches = [dict(r) for r in conn.execute("SELECT DISTINCT branch_code, branch_name FROM devices WHERE branch_name IS NOT NULL AND branch_name != '' ORDER BY branch_name").fetchall()]
    device_types = [r[0] for r in conn.execute("SELECT DISTINCT device_type FROM devices ORDER BY device_type").fetchall()]

    # Last scan log
    last_log = conn.execute("SELECT * FROM scan_logs ORDER BY id DESC LIMIT 1").fetchone()

    conn.close()

    health_percent = round((online / total * 100), 1) if total > 0 else 0.0

    return {
        "total": total,
        "online": online,
        "down": down,
        "unknown": unknown,
        "health_percent": health_percent,
        "avg_latency": avg_latency,
        "by_region": [dict(r) for r in region_rows],
        "by_type": [dict(r) for r in type_rows],
        "regions": regions,
        "branches": branches,
        "device_types": device_types,
        "last_scan": dict(last_log) if last_log else None
    }

def update_device(device_id: int, data: Dict[str, Any]) -> bool:
    conn = get_db_connection()
    with conn:
        cursor = conn.execute("""
            UPDATE devices SET
                ip = :ip,
                device_type = :device_type,
                device_name = :device_name,
                position = :position,
                branch_code = :branch_code,
                branch_name = :branch_name,
                region = :region,
                anydesk_id = :anydesk_id,
                serial_number = :serial_number,
                asset_tag = :asset_tag,
                supervisor = :supervisor,
                details = :details
            WHERE id = :id
        """, {
            "id": device_id,
            "ip": str(data.get("ip", "")).strip(),
            "device_type": str(data.get("device_type", "")).strip(),
            "device_name": str(data.get("device_name", "")).strip(),
            "position": str(data.get("position", "")).strip(),
            "branch_code": str(data.get("branch_code", "")).strip(),
            "branch_name": str(data.get("branch_name", "")).strip(),
            "region": str(data.get("region", "")).strip(),
            "anydesk_id": str(data.get("anydesk_id", "")).strip(),
            "serial_number": str(data.get("serial_number", "")).strip(),
            "asset_tag": str(data.get("asset_tag", "")).strip(),
            "supervisor": str(data.get("supervisor", "")).strip(),
            "details": str(data.get("details", "")).strip()
        })
        updated = cursor.rowcount > 0
    conn.close()
    return updated

def create_device(data: Dict[str, Any]) -> int:
    conn = get_db_connection()
    with conn:
        cursor = conn.execute("""
            INSERT INTO devices (
                ip, device_type, device_name, position,
                branch_code, branch_name, region,
                anydesk_id, serial_number, asset_tag,
                supervisor, details, status
            ) VALUES (
                :ip, :device_type, :device_name, :position,
                :branch_code, :branch_name, :region,
                :anydesk_id, :serial_number, :asset_tag,
                :supervisor, :details, 'unknown'
            )
        """, {
            "ip": str(data.get("ip", "")).strip(),
            "device_type": str(data.get("device_type", "")).strip(),
            "device_name": str(data.get("device_name", "")).strip(),
            "position": str(data.get("position", "")).strip(),
            "branch_code": str(data.get("branch_code", "")).strip(),
            "branch_name": str(data.get("branch_name", "")).strip(),
            "region": str(data.get("region", "")).strip(),
            "anydesk_id": str(data.get("anydesk_id", "")).strip(),
            "serial_number": str(data.get("serial_number", "")).strip(),
            "asset_tag": str(data.get("asset_tag", "")).strip(),
            "supervisor": str(data.get("supervisor", "")).strip(),
            "details": str(data.get("details", "")).strip()
        })
        new_id = cursor.lastrowid
    conn.close()
    return new_id

def delete_device(device_id: int) -> bool:
    conn = get_db_connection()
    with conn:
        cursor = conn.execute("DELETE FROM devices WHERE id = ?", (device_id,))
        deleted = cursor.rowcount > 0
    conn.close()
    return deleted
