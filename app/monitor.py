import asyncio
import os
import platform
import re
import socket
import time
from typing import Dict, Any, List, Optional
from app.database import update_device_status_batch, log_scan_summary

IS_WINDOWS = platform.system().lower() == "windows"
MAX_CONCURRENCY = int(os.environ.get("MAX_CONCURRENCY", "100"))
PING_TIMEOUT_SEC = float(os.environ.get("PING_TIMEOUT", "1.5"))
DEMO_MODE = os.environ.get("DEMO_MODE", "false").lower() in ("true", "1", "yes")

# Optional known ports for TCP probe fallback if ICMP is blocked
SERVICE_PORTS = {
    'Network Printer': 9100,
    'Card Printer (Fargo)': 9100,
    'NVR/CCTV': 80,
    'Self-Service Kiosk': 80,
    'Android Box (Queue)': 80
}

async def ping_host(ip: str, timeout_sec: float = PING_TIMEOUT_SEC) -> tuple[bool, float]:
    """
    Pings a single IP host asynchronously.
    Returns (is_online, latency_ms).
    """
    if DEMO_MODE:
        # In demo mode, simulate realistic network responses for testing
        await asyncio.sleep(0.01 + (hash(ip) % 30) / 1000.0)
        # 95% of devices online with realistic latency
        is_online = (hash(ip) % 20) != 0
        latency = round(5.0 + (hash(ip) % 45), 1) if is_online else -1.0
        return is_online, latency

    start_time = time.perf_counter()
    try:
        if IS_WINDOWS:
            # Windows ping: -n 1 (1 packet), -w <ms>
            timeout_ms = int(timeout_sec * 1000)
            proc = await asyncio.create_subprocess_exec(
                "ping", "-n", "1", "-w", str(timeout_ms), ip,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL
            )
        else:
            # Linux ping: -c 1 (1 packet), -W <sec>
            proc = await asyncio.create_subprocess_exec(
                "ping", "-c", "1", "-W", str(int(max(1, timeout_sec))), ip,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL
            )

        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout_sec + 0.5)
        duration_ms = (time.perf_counter() - start_time) * 1000.0

        if proc.returncode == 0:
            out_str = stdout.decode('utf-8', errors='ignore')
            # Extract latency from ping output
            # Linux: time=12.3 ms, Windows: time=12ms or time<1ms
            m = re.search(r'time[=<](\d+(?:\.\d+)?)\s*ms', out_str, re.IGNORECASE)
            if m:
                latency = float(m.group(1))
            else:
                latency = round(duration_ms, 1)
            return True, latency
        return False, -1.0
    except (asyncio.TimeoutError, Exception):
        return False, -1.0

async def tcp_probe(ip: str, port: int, timeout_sec: float = 1.0) -> bool:
    """Fallback TCP connect probe for specific services (e.g. Printer on port 9100)."""
    try:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(ip, port),
            timeout=timeout_sec
        )
        writer.close()
        await writer.wait_closed()
        return True
    except Exception:
        return False

async def probe_device(device: Dict[str, Any], semaphore: asyncio.Semaphore) -> Dict[str, Any]:
    async with semaphore:
        ip = device["ip"]
        dtype = device["device_type"]

        is_online, latency = await ping_host(ip)

        # If ICMP fails but device has a known service port, try TCP fallback
        if not is_online and dtype in SERVICE_PORTS and not DEMO_MODE:
            port = SERVICE_PORTS[dtype]
            if await tcp_probe(ip, port):
                is_online = True
                latency = 20.0

        status = "online" if is_online else "down"
        return {
            "ip": ip,
            "device_type": dtype,
            "status": status,
            "latency_ms": latency if is_online else -1.0
        }

async def run_scan_cycle(devices: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Executes a high-concurrency scan cycle across all devices.
    Updates the database with results.
    """
    if not devices:
        return {"total": 0, "online": 0, "down": 0, "duration": 0.0}

    start_time = time.perf_counter()
    semaphore = asyncio.Semaphore(MAX_CONCURRENCY)

    tasks = [probe_device(d, semaphore) for d in devices]
    results = await asyncio.gather(*tasks, return_exceptions=False)

    update_device_status_batch(results)

    duration = round(time.perf_counter() - start_time, 2)
    online_count = sum(1 for r in results if r["status"] == "online")
    down_count = len(results) - online_count

    log_scan_summary(len(devices), online_count, down_count, duration)

    return {
        "total": len(devices),
        "online": online_count,
        "down": down_count,
        "duration": duration
    }
