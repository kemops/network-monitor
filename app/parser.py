import zipfile
import xml.etree.ElementTree as ET
import re
from typing import List, Dict, Any

NS = {
    'm': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main',
    'r': 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
}

IP_REGEX = re.compile(r'(\b\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}\b)')
SUBNET_REGEX = re.compile(r'^10\.(\d+)\.')

def parse_inventory_workbook(filepath: str) -> List[Dict[str, Any]]:
    """
    Parses multi-sheet device inventory Excel files (.xlsx) directly via OpenXML without external heavy dependencies.
    Canonicalizes every device to its official branch name and branch code so that
    PC, NB (Manager Notebook), NVR, Kiosks, and Printers are unified under the exact same branch.
    """
    with zipfile.ZipFile(filepath) as z:
        strings = []
        if 'xl/sharedStrings.xml' in z.namelist():
            tree = ET.fromstring(z.read('xl/sharedStrings.xml'))
            for si in tree.findall('m:si', NS):
                t_elem = si.find('m:t', NS)
                if t_elem is not None:
                    strings.append(t_elem.text or '')
                else:
                    parts = [t.text for t in si.findall('.//m:t', NS) if t.text]
                    strings.append(''.join(parts))

        wb_rels = ET.fromstring(z.read('xl/_rels/workbook.xml.rels'))
        rel_map = {r.attrib['Id']: r.attrib['Target'] for r in wb_rels.findall('{http://schemas.openxmlformats.org/package/2006/relationships}Relationship')}

        wb_tree = ET.fromstring(z.read('xl/workbook.xml'))
        sheets = {s.attrib['name']: rel_map[s.attrib['{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id']] for s in wb_tree.findall('.//m:sheet', NS)}

        # -------------------------------------------------------------
        # Pass 1: Build Canonical Branch Code Master Map (from ⚙️Branch Code)
        # -------------------------------------------------------------
        branch_metadata = {}
        target_bcode = sheets.get('⚙️Branch Code', '')
        if target_bcode and not target_bcode.startswith('xl/'): target_bcode = 'xl/' + target_bcode
        if target_bcode in z.namelist():
            grid = _load_sheet_grid(z.read(target_bcode), strings)
            max_r = max((r for r, c in grid.keys()), default=0)
            for r in range(2, max_r + 1):
                prov = grid.get((r, 1), '').strip()
                bcode = grid.get((r, 2), '').strip()
                size = grid.get((r, 3), '').strip()
                reg = grid.get((r, 4), '').strip()
                if bcode:
                    branch_metadata[bcode] = {
                        'province': prov,
                        'branch_code': bcode,
                        'size': size,
                        'region': reg
                    }

        # -------------------------------------------------------------
        # Pass 2: Build Subnet to Branch Code Map (10.X. -> Branch Code)
        # -------------------------------------------------------------
        subnet_to_bcode = {}
        target_nvr = sheets.get('🛜IP 📹NVR', '')
        if target_nvr and not target_nvr.startswith('xl/'): target_nvr = 'xl/' + target_nvr
        if target_nvr in z.namelist():
            grid = _load_sheet_grid(z.read(target_nvr), strings)
            max_r = max((r for r, c in grid.keys()), default=0)
            for r in range(2, max_r + 1):
                bcode = grid.get((r, 5), '').strip() or grid.get((r, 1), '').strip()
                # Clean suffixes like _1, _2
                bcode = re.sub(r'_\d+$', '', bcode)
                nvr_ip = grid.get((r, 7), '').strip() or grid.get((r, 3), '').strip()
                m_sub = SUBNET_REGEX.search(nvr_ip)
                if m_sub and bcode:
                    subnet_to_bcode[int(m_sub.group(1))] = bcode

        # Add Mobile units subnets (10.85 - 10.92) and special taskforces
        for i in range(1, 9):
            subnet_to_bcode[84 + i] = f"MOB-SC-S-00{i}"
        subnet_to_bcode[28] = "MOB-SC-S-001" # วัดป้อม สมุทรสาคร
        subnet_to_bcode[27] = "MOB-SC-S-001" # ราชพฤกษ์

        # -------------------------------------------------------------
        # Pass 3: Load Manager Notebook details (from Computer Manager)
        # -------------------------------------------------------------
        manager_info_by_ip = {}
        target_mgr = sheets.get('Computer Manager', '')
        if target_mgr and not target_mgr.startswith('xl/'): target_mgr = 'xl/' + target_mgr
        if target_mgr in z.namelist():
            grid = _load_sheet_grid(z.read(target_mgr), strings)
            max_r = max((r for r, c in grid.keys()), default=0)
            for r in range(2, max_r + 1):
                m_prov = grid.get((r, 1), '').strip()
                m_name = grid.get((r, 3), '').strip()
                m_anydesk = grid.get((r, 4), '').strip()
                m_ip = grid.get((r, 5), '').strip()
                m_sn = grid.get((r, 6), '').strip()
                m_sup = re.sub(r'\s+', ' ', grid.get((r, 8), '')).strip()
                m_tel = re.sub(r'\s+', ' ', grid.get((r, 9), '')).strip().strip("() ")
                m_bcode = grid.get((r, 11), '').strip()

                sup_str = f"{m_sup} ({m_tel})" if (m_sup and m_tel) else (m_sup or "")
                if m_ip and IP_REGEX.search(m_ip):
                    clean_ip = IP_REGEX.search(m_ip).group(1)
                    manager_info_by_ip[clean_ip] = {
                        'name': m_name or 'Manager NB',
                        'anydesk': m_anydesk,
                        'serial_number': m_sn,
                        'supervisor': sup_str,
                        'branch_code': m_bcode
                    }

        def resolve_canonical_branch(ip: str, raw_bcode: str = '', raw_prov: str = '', sheet_reg: str = ''):
            """Returns (canonical_branch_code, canonical_branch_name, canonical_region)"""
            bcode = ''
            m_sub = SUBNET_REGEX.search(ip)
            if m_sub:
                sub_num = int(m_sub.group(1))
                if sub_num in subnet_to_bcode:
                    bcode = subnet_to_bcode[sub_num]

            if not bcode and raw_bcode and '-' in raw_bcode:
                bcode = re.sub(r'_\d+$', '', raw_bcode.strip())

            # Fetch canonical data from branch_metadata
            meta = branch_metadata.get(bcode, {})
            c_name = meta.get('province', '')
            c_reg = meta.get('region', '')

            # If not in metadata, sanitize raw province (filter out phone extensions or addresses)
            if not c_name:
                is_invalid = (
                    not raw_prov or
                    raw_prov.isdigit() or
                    any(k in raw_prov for k in ['เวลาให้', 'Gateway', 'DHCP', 'PORT 1', 'Subnet', 'Switch', 'สจก', 'ชั้น', 'ถนน'])
                )
                if not is_invalid:
                    c_name = raw_prov
                else:
                    c_name = bcode or 'Unknown Branch'

            if not c_reg:
                c_reg = sheet_reg or 'ภาคกลาง'

            return bcode or raw_bcode, c_name, c_reg

        all_devices: List[Dict[str, Any]] = []

        # -------------------------------------------------------------
        # Pass 4: Extract devices from Regional sheets
        # -------------------------------------------------------------
        regional_sheets = ['ภาคกลาง', 'ภาคตะวันออก', 'ภาคตะวันตก', 'ภาคเหนือ', 'ภาคใต้', 'ภาคอีสาน', '🚍Mobile Unit', 'หน่วยเฉพาะกิจ']
        for s_name in regional_sheets:
            target = sheets.get(s_name, '')
            if not target: continue
            if not target.startswith('xl/'): target = 'xl/' + target
            if target not in z.namelist(): continue

            grid = _load_sheet_grid(z.read(target), strings)
            max_r = max((r for r, c in grid.keys()), default=0)

            cur_branch_code = ''
            cur_branch_name = ''
            cur_supervisor = ''
            cur_nickname = ''

            for r in range(2, max_r + 1):
                p = grid.get((r, 1), '').strip()
                b = grid.get((r, 2), '').strip()
                sup = grid.get((r, 13), '').strip()
                nick = grid.get((r, 14), '').strip()

                # Detect new branch header
                if b and '-' in b:
                    cur_branch_code = re.sub(r'_\d+$', '', b)
                    if cur_branch_code in branch_metadata:
                        cur_branch_name = branch_metadata[cur_branch_code]['province']
                    elif p and not p.isdigit() and not any(k in p for k in ['เวลาให้', 'Gateway', 'DHCP', 'PORT']):
                        cur_branch_name = p
                elif p and not p.isdigit() and not any(k in p for k in ['เวลาให้', 'Gateway', 'DHCP', 'PORT 1', 'Subnet', 'Switch', 'ชั้น', 'ถนน']):
                    # Province name update without explicit branch code
                    cur_branch_name = p

                # Supervisor detection: only update if it looks like a person's name (not network devices or counters)
                is_invalid_sup = any(k in sup.lower() for k in ['gateway', 'counter', 'dns', 'subnet', 'switch', 'ip', 'port', 'เวลา']) or any(c.isdigit() for c in sup)
                if sup and not is_invalid_sup:
                    cur_supervisor = re.sub(r'\s+', ' ', sup).strip()
                if nick and not any(k in nick.lower() for k in ['gateway', 'counter', 'dns', 'port']):
                    cur_nickname = re.sub(r'\s+', ' ', nick).strip().strip("() ")

                # Format supervisor with full ()
                if cur_supervisor and cur_nickname:
                    sup_display = f"{cur_supervisor} ({cur_nickname})"
                elif cur_supervisor:
                    sup_display = cur_supervisor
                elif cur_nickname:
                    sup_display = f"({cur_nickname})"
                else:
                    sup_display = ""

                trackmo = grid.get((r, 3), '').strip()
                sn = grid.get((r, 4), '').strip()
                pc_ip = grid.get((r, 5), '').strip()
                pos = grid.get((r, 6), '').strip()
                pc_name = grid.get((r, 7), '').strip()
                anydesk = grid.get((r, 8), '').strip()
                printer_ip = grid.get((r, 9), '').strip()
                android_ip = grid.get((r, 10), '').strip()
                kiosk_ip = grid.get((r, 11), '').strip()
                kiosk_anydesk = grid.get((r, 12), '').strip()

                # 1. PC / Workstation or Manager NB
                m_pc = IP_REGEX.search(pc_ip)
                if m_pc:
                    ip_clean = m_pc.group(1)
                    bc, bn, reg = resolve_canonical_branch(ip_clean, cur_branch_code, cur_branch_name, s_name)

                    # Determine if PC or Manager NB
                    pc_lower = (pc_name or '').lower().strip()
                    pos_lower = (pos or '').lower().strip()

                    # Workstation PCs: explicit PC prefix or Counter/Doe position or workstation IP (.11 - .29)
                    is_explicit_pc = (
                        pc_lower.startswith('pc-') or
                        pc_lower.startswith('pc') or
                        pos_lower.startswith('counter') or
                        'counter' in pos_lower or
                        pos_lower.startswith('workstation')
                    )

                    is_mgr_nb = not is_explicit_pc and (
                        ip_clean.endswith('.30') or
                        ip_clean.endswith('.31') or
                        ip_clean.endswith('.32') or
                        ip_clean.endswith('.33') or
                        pc_lower.startswith('nb-') or
                        pc_lower.startswith('nb') or
                        'notebook' in pos_lower or
                        'training' in pos_lower or
                        pos_lower == 'manager'
                    )

                    if is_mgr_nb:
                        dtype = 'Manager NB'
                        mgr_meta = manager_info_by_ip.get(ip_clean, {})
                        dname = pc_name or mgr_meta.get('name') or f"Manager NB ({bn})"
                        anydesk_final = anydesk or mgr_meta.get('anydesk', '')
                        sn_final = sn or mgr_meta.get('serial_number', '')
                        sup_final = mgr_meta.get('supervisor') or sup_display
                        asset_final = trackmo if not trackmo.lower().startswith('pc-') else ''
                    else:
                        dtype = 'Workstation PC'
                        dname = pc_name or (f"{pos} ({bn})" if pos else "Workstation")
                        anydesk_final = anydesk
                        asset_final = '' if trackmo.lower().startswith('nb-') else trackmo
                        sn_final = sn if not (trackmo.lower().startswith('nb-') and is_explicit_pc) else ''
                        sup_final = sup_display

                    all_devices.append({
                        'ip': ip_clean,
                        'device_type': dtype,
                        'device_name': dname,
                        'position': pos or ('Manager NB' if is_mgr_nb else 'Counter'),
                        'branch_code': bc,
                        'branch_name': bn,
                        'region': reg,
                        'anydesk_id': anydesk_final,
                        'serial_number': sn_final,
                        'asset_tag': asset_final,
                        'supervisor': sup_final,
                        'details': f"S/N: {sn_final}" if sn_final else ""
                    })

                # 2. Network Printer
                m_prn = IP_REGEX.search(printer_ip)
                if m_prn:
                    ip_clean = m_prn.group(1)
                    bc, bn, reg = resolve_canonical_branch(ip_clean, cur_branch_code, cur_branch_name, s_name)
                    all_devices.append({
                        'ip': ip_clean,
                        'device_type': 'Network Printer',
                        'device_name': f"Printer {pos or 'Counter'}",
                        'position': pos or 'Counter Printer',
                        'branch_code': bc,
                        'branch_name': bn,
                        'region': reg,
                        'anydesk_id': '',
                        'serial_number': '',
                        'asset_tag': '',
                        'supervisor': sup_display,
                        'details': printer_ip.replace('\n', ' ')
                    })

                # 3. Android Box (Queue Display)
                m_box = IP_REGEX.search(android_ip)
                if m_box:
                    ip_clean = m_box.group(1)
                    bc, bn, reg = resolve_canonical_branch(ip_clean, cur_branch_code, cur_branch_name, s_name)
                    last_octet = ip_clean.split('.')[-1]
                    if last_octet in ('12', '91', '50'):
                        box_num = " 1"
                    elif last_octet in ('13', '92', '51'):
                        box_num = " 2"
                    else:
                        box_num = ""

                    all_devices.append({
                        'ip': ip_clean,
                        'device_type': 'Android Box (Queue)',
                        'device_name': f"Android Box{box_num}",
                        'position': 'Android Box',
                        'branch_code': bc,
                        'branch_name': bn,
                        'region': reg,
                        'anydesk_id': '',
                        'serial_number': '',
                        'asset_tag': '',
                        'supervisor': sup_display,
                        'details': 'Digital Signage / Queue Display'
                    })

                # 4. Self-Service Kiosk
                m_kiosk = IP_REGEX.search(kiosk_ip)
                if m_kiosk:
                    ip_clean = m_kiosk.group(1)
                    bc, bn, reg = resolve_canonical_branch(ip_clean, cur_branch_code, cur_branch_name, s_name)
                    all_devices.append({
                        'ip': ip_clean,
                        'device_type': 'Self-Service Kiosk',
                        'device_name': f"Kiosk ({bn})",
                        'position': 'Kiosk',
                        'branch_code': bc,
                        'branch_name': bn,
                        'region': reg,
                        'anydesk_id': kiosk_anydesk,
                        'serial_number': '',
                        'asset_tag': '',
                        'supervisor': sup_display,
                        'details': f"AnyDesk: {kiosk_anydesk}" if kiosk_anydesk else ""
                    })

        # -------------------------------------------------------------
        # Pass 5: NVR / CCTV Cameras
        # -------------------------------------------------------------
        if target_nvr in z.namelist():
            grid = _load_sheet_grid(z.read(target_nvr), strings)
            max_r = max((r for r, c in grid.keys()), default=0)
            for r in range(2, max_r + 1):
                raw_bcode = grid.get((r, 5), '').strip() or grid.get((r, 1), '').strip()
                raw_bname = grid.get((r, 6), '').strip() or grid.get((r, 2), '').strip()
                nvr_ip = grid.get((r, 7), '').strip()
                channels = grid.get((r, 8), '').strip()
                cameras = grid.get((r, 9), '').strip()
                m_nvr = IP_REGEX.search(nvr_ip)
                if m_nvr:
                    clean_ip = m_nvr.group(1)
                    bc, bn, reg = resolve_canonical_branch(clean_ip, raw_bcode, raw_bname, 'NVR/CCTV')
                    all_devices.append({
                        'ip': clean_ip,
                        'device_type': 'NVR/CCTV',
                        'device_name': f"NVR ({channels}Ch / {cameras}Cam)",
                        'position': 'Security NVR',
                        'branch_code': bc,
                        'branch_name': bn,
                        'region': reg,
                        'anydesk_id': '',
                        'serial_number': '',
                        'asset_tag': '',
                        'supervisor': '',
                        'details': f"Channels: {channels}, Active Cameras: {cameras}"
                    })

        # -------------------------------------------------------------
        # Pass 6: Card Printers (Fargo)
        # -------------------------------------------------------------
        target_card = sheets.get('Print Card', '')
        if target_card and not target_card.startswith('xl/'): target_card = 'xl/' + target_card
        if target_card in z.namelist():
            grid = _load_sheet_grid(z.read(target_card), strings)
            max_r = max((r for r, c in grid.keys()), default=0)
            for r in range(3, max_r + 1):
                prov = grid.get((r, 1), '').strip()
                p_ip = grid.get((r, 2), '').strip()
                sn = grid.get((r, 3), '').strip() or grid.get((r, 4), '').strip()
                mac = grid.get((r, 5), '').strip()
                model = grid.get((r, 9), '').strip() or grid.get((r, 10), '').strip() or 'Card Printer (Fargo)'
                m_card = IP_REGEX.search(p_ip)
                if m_card:
                    clean_ip = m_card.group(1)
                    bc, bn, reg = resolve_canonical_branch(clean_ip, '', prov, 'Print Card System')
                    all_devices.append({
                        'ip': clean_ip,
                        'device_type': 'Card Printer (Fargo)',
                        'device_name': f"{model}",
                        'position': 'Card Printing Center',
                        'branch_code': bc,
                        'branch_name': bn,
                        'region': reg,
                        'anydesk_id': '',
                        'serial_number': sn,
                        'asset_tag': '',
                        'supervisor': '',
                        'details': f"MAC: {mac}" if mac else ""
                    })

        # Deduplicate by (IP, Device Type)
        seen = set()
        unique_devices: List[Dict[str, Any]] = []
        for dev in all_devices:
            key = (dev['ip'], dev['device_type'])
            if key not in seen:
                seen.add(key)
                unique_devices.append(dev)

        # Fallback: if no devices found via multi-sheet structure, check if workbook is a flat template
        if not unique_devices and sheets:
            first_sheet_target = list(sheets.values())[0]
            if not first_sheet_target.startswith('xl/'):
                first_sheet_target = 'xl/' + first_sheet_target
            if first_sheet_target in z.namelist():
                grid = _load_sheet_grid(z.read(first_sheet_target), strings)
                unique_devices = _parse_flat_grid(grid)

        return unique_devices

def _parse_flat_grid(grid: Dict[tuple, str]) -> List[Dict[str, Any]]:
    """Parses a flat standardized table grid where row 1 contains headers."""
    max_r = max((r for r, c in grid.keys()), default=0)
    max_c = max((c for r, c in grid.keys()), default=0)
    if max_r < 2:
        return []

    col_map = {}
    for c in range(1, max_c + 1):
        col_name = grid.get((1, c), '').strip().lower()
        if 'ip' in col_name:
            col_map['ip'] = c
        elif 'ประเภท' in col_name or 'type' in col_name:
            col_map['device_type'] = c
        elif 'รหัสสาขา' in col_name or 'branch_code' in col_name:
            col_map['branch_code'] = c
        elif 'สาขา' in col_name or 'branch' in col_name:
            col_map['branch_name'] = c
        elif 'ชื่อ' in col_name or 'name' in col_name or 'host' in col_name:
            col_map['device_name'] = c
        elif 'ตำแหน่ง' in col_name or 'pos' in col_name:
            col_map['position'] = c
        elif 'ภาค' in col_name or 'region' in col_name:
            col_map['region'] = c
        elif 'anydesk' in col_name:
            col_map['anydesk_id'] = c
        elif 'serial' in col_name or 's/n' in col_name:
            col_map['serial_number'] = c
        elif 'asset' in col_name or 'ทรัพย์สิน' in col_name or 'trackmo' in col_name:
            col_map['asset_tag'] = c
        elif 'หัวหน้า' in col_name or 'ผู้ดูแล' in col_name or 'supervisor' in col_name:
            col_map['supervisor'] = c
        elif 'หมายเหตุ' in col_name or 'detail' in col_name or 'note' in col_name:
            col_map['details'] = c

    devices = []
    seen = set()
    for r in range(2, max_r + 1):
        ip_val = grid.get((r, col_map.get('ip', 1)), '').strip() if 'ip' in col_map else ''
        m_ip = IP_REGEX.search(ip_val)
        if not m_ip:
            continue
        clean_ip = m_ip.group(1)
        dtype = grid.get((r, col_map.get('device_type', 0)), '').strip() if 'device_type' in col_map else 'Workstation PC'
        if not dtype:
            dtype = 'Workstation PC'

        key = (clean_ip, dtype)
        if key in seen:
            continue
        seen.add(key)

        devices.append({
            'ip': clean_ip,
            'device_type': dtype,
            'device_name': grid.get((r, col_map.get('device_name', 0)), '').strip() if 'device_name' in col_map else f"{dtype} ({clean_ip})",
            'position': grid.get((r, col_map.get('position', 0)), '').strip() if 'position' in col_map else '',
            'branch_code': grid.get((r, col_map.get('branch_code', 0)), '').strip() if 'branch_code' in col_map else '',
            'branch_name': grid.get((r, col_map.get('branch_name', 0)), '').strip() if 'branch_name' in col_map else 'Unknown Branch',
            'region': grid.get((r, col_map.get('region', 0)), '').strip() if 'region' in col_map else 'ภาคกลาง',
            'anydesk_id': grid.get((r, col_map.get('anydesk_id', 0)), '').strip() if 'anydesk_id' in col_map else '',
            'serial_number': grid.get((r, col_map.get('serial_number', 0)), '').strip() if 'serial_number' in col_map else '',
            'asset_tag': grid.get((r, col_map.get('asset_tag', 0)), '').strip() if 'asset_tag' in col_map else '',
            'supervisor': grid.get((r, col_map.get('supervisor', 0)), '').strip() if 'supervisor' in col_map else '',
            'details': grid.get((r, col_map.get('details', 0)), '').strip() if 'details' in col_map else ''
        })
    return devices

def parse_device_csv(content: str) -> List[Dict[str, Any]]:
    """
    Parses a standardized CSV file (UTF-8 or UTF-8 BOM) containing device inventory.
    """
    import csv
    import io

    # Remove BOM if present
    clean_content = content.lstrip('\ufeff')
    reader = csv.reader(io.StringIO(clean_content))
    rows = [r for r in reader if any(f.strip() for f in r)]
    if not rows:
        return []

    header = [h.strip().lower() for h in rows[0]]
    col_map = {}
    for idx, col in enumerate(header):
        if 'ip' in col:
            col_map['ip'] = idx
        elif 'ประเภท' in col or 'type' in col:
            col_map['device_type'] = idx
        elif 'รหัสสาขา' in col or 'branch_code' in col:
            col_map['branch_code'] = idx
        elif 'สาขา' in col or 'branch' in col:
            col_map['branch_name'] = idx
        elif 'ชื่อ' in col or 'host' in col or 'name' in col:
            col_map['device_name'] = idx
        elif 'ตำแหน่ง' in col or 'position' in col or 'pos' in col:
            col_map['position'] = idx
        elif 'ภาค' in col or 'region' in col:
            col_map['region'] = idx
        elif 'anydesk' in col:
            col_map['anydesk_id'] = idx
        elif 'serial' in col or 's/n' in col:
            col_map['serial_number'] = idx
        elif 'asset' in col or 'ทรัพย์สิน' in col or 'trackmo' in col:
            col_map['asset_tag'] = idx
        elif 'หัวหน้า' in col or 'ผู้ดูแล' in col or 'supervisor' in col:
            col_map['supervisor'] = idx
        elif 'หมายเหตุ' in col or 'detail' in col or 'note' in col:
            col_map['details'] = idx

    devices = []
    seen = set()
    for row in rows[1:]:
        ip_raw = row[col_map['ip']].strip() if 'ip' in col_map and col_map['ip'] < len(row) else ''
        m_ip = IP_REGEX.search(ip_raw)
        if not m_ip:
            continue
        clean_ip = m_ip.group(1)
        dtype = row[col_map['device_type']].strip() if 'device_type' in col_map and col_map['device_type'] < len(row) else 'Workstation PC'
        if not dtype:
            dtype = 'Workstation PC'

        key = (clean_ip, dtype)
        if key in seen:
            continue
        seen.add(key)

        devices.append({
            'ip': clean_ip,
            'device_type': dtype,
            'device_name': row[col_map['device_name']].strip() if 'device_name' in col_map and col_map['device_name'] < len(row) else f"{dtype} ({clean_ip})",
            'position': row[col_map['position']].strip() if 'position' in col_map and col_map['position'] < len(row) else '',
            'branch_code': row[col_map['branch_code']].strip() if 'branch_code' in col_map and col_map['branch_code'] < len(row) else '',
            'branch_name': row[col_map['branch_name']].strip() if 'branch_name' in col_map and col_map['branch_name'] < len(row) else 'Unknown Branch',
            'region': row[col_map['region']].strip() if 'region' in col_map and col_map['region'] < len(row) else 'ภาคกลาง',
            'anydesk_id': row[col_map['anydesk_id']].strip() if 'anydesk_id' in col_map and col_map['anydesk_id'] < len(row) else '',
            'serial_number': row[col_map['serial_number']].strip() if 'serial_number' in col_map and col_map['serial_number'] < len(row) else '',
            'asset_tag': row[col_map['asset_tag']].strip() if 'asset_tag' in col_map and col_map['asset_tag'] < len(row) else '',
            'supervisor': row[col_map['supervisor']].strip() if 'supervisor' in col_map and col_map['supervisor'] < len(row) else '',
            'details': row[col_map['details']].strip() if 'details' in col_map and col_map['details'] < len(row) else ''
        })

    return devices

def _load_sheet_grid(sheet_xml: bytes, strings: List[str]) -> Dict[tuple, str]:
    tree = ET.fromstring(sheet_xml)
    rows = tree.findall('.//m:row', NS)
    grid = {}
    for row in rows:
        r_idx = int(row.attrib['r'])
        for c in row.findall('m:c', NS):
            ref = c.attrib['r']
            col_letter = re.match(r'([A-Z]+)', ref).group(1)
            col_idx = 0
            for ch in col_letter:
                col_idx = col_idx * 26 + (ord(ch) - ord('A') + 1)
            t = c.attrib.get('t')
            v = c.find('m:v', NS)
            val = v.text if v is not None else ''
            if t == 's' and val.isdigit():
                idx = int(val)
                val = strings[idx] if idx < len(strings) else val
            grid[(r_idx, col_idx)] = val
    return grid
