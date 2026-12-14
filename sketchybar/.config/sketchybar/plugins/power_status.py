#!/usr/bin/env python3
"""Host power and connected peripheral battery discovery, shared by SketchyBar and Waybar.

Discovers:
  - Host power (`host`):
      * Laptop discharging: percentage + remaining minutes (when reported)
      * Laptop charging:    percentage + minutes to full (when reported), lightning icon
      * Laptop on AC hold:  percentage, plug icon
      * Desktop (no system battery): always-on AC (`kind == 'ac'`), plug icon + `AC'
  - Connected peripherals (`devices`):
      * macOS: `ioreg -a -r -k BatteryPercent -d 1' (Magic Trackpad, BLE mice/keyboards)
               plus `system_profiler SPBluetoothDataType -json' (AirPods, headsets, etc.)
      * Linux: `/sys/class/power_supply/*' (`scope == Device' / `hid-*', covering both
               Bluetooth and Logitech HID++ Unifying/Bolt devices) plus `upower -d'

Compatible with Python 3.9+ (macOS system python3) with no third-party dependencies.
"""
import json
import os
from pathlib import Path
import plistlib
import re
import subprocess
import sys

IOREG = '/usr/sbin/ioreg'
PMSET = '/usr/bin/pmset'
SYSTEM_PROFILER = '/usr/sbin/system_profiler'
UPOWER = 'upower'
LINUX_POWER_SUPPLY = Path('/sys/class/power_supply')

PLUG_ICON = '\uf1e6'     # Nerd Font: fa-plug
BOLT_ICON = '\uf0e7'     # Nerd Font: fa-bolt (charging)
BATTERY_ICONS = (
    (90, '\uf240'),      # fa-battery_full
    (60, '\uf241'),      # fa-battery_three_quarters
    (30, '\uf242'),      # fa-battery_half
    (10, '\uf243'),      # fa-battery_quarter
    (0, '\uf244'),       # fa-battery_empty
)
DEVICE_ICONS = {
    'mouse': '\U000F037D',       # md-mouse
    'trackpad': '\U000F07F8',    # md-trackpad
    'keyboard': '\U000F030C',    # md-keyboard
    'headphones': '\uf025',      # fa-headphones
    'gamepad': '\U000F0297',     # md-gamepad_variant
    'bluetooth': '\uf294',       # fa-bluetooth_b
}

WARNING_PERCENT = 20
CRITICAL_PERCENT = 12


# ---- Pure formatting & classification ----

def clamp_percent(value):
    """Return VALUE clamped to 0..100 as int, or None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return max(0, min(100, int(round(value))))


def format_duration(minutes):
    """Return MINUTES as `4h 12m' or `45m', or None if unknown/invalid."""
    if isinstance(minutes, bool) or not isinstance(minutes, (int, float)):
        return None
    total = int(round(minutes))
    if total <= 0 or total >= 60000:  # 65535 (0xFFFF) on macOS means "not calculated"
        return None
    hours, rem = divmod(total, 60)
    return f'{hours}h {rem:02d}m' if hours else f'{rem}m'


def battery_glyph(percent):
    for threshold, glyph in BATTERY_ICONS:
        if percent >= threshold:
            return glyph
    return BATTERY_ICONS[-1][1]


def level_state(percent):
    """Return `critical', `warning', or `normal' for PERCENT."""
    if percent is None:
        return 'normal'
    if percent <= CRITICAL_PERCENT:
        return 'critical'
    if percent <= WARNING_PERCENT:
        return 'warning'
    return 'normal'


def infer_category(name='', hint=''):
    """Classify a peripheral into mouse / trackpad / keyboard / headphones / gamepad / bluetooth."""
    text = f'{hint} {name}'.lower()
    if any(k in text for k in ('trackpad', 'touchpad', 'arjpad')):
        return 'trackpad'
    if any(k in text for k in ('mouse', 'ergo', 'mx master', 'mx anywhere', 'anywhere', 'deathadder', 'superlight')):
        return 'mouse'
    if any(k in text for k in ('keyboard', 'hhkb', 'keychron', 'nuphy', 'realforce')):
        return 'keyboard'
    if any(k in text for k in ('headphone', 'headset', 'airpod', 'earbud', 'beats', 'buds', 'wh-1000', 'wf-1000')):
        return 'headphones'
    if any(k in text for k in ('gamepad', 'controller', 'joystick', 'xbox', 'dualshock', 'dualsense')):
        return 'gamepad'
    return 'bluetooth'


def device_icon(category):
    return DEVICE_ICONS.get(category, DEVICE_ICONS['bluetooth'])


def bar_summary(host):
    """Return (icon, label, state) for the bar item from HOST dict."""
    kind = host['kind']
    pct = host.get('percent')
    dur = format_duration(host.get('minutes'))
    if kind == 'ac' or pct is None:
        return PLUG_ICON, 'AC', 'ac'
    if kind == 'charging':
        label = f'{pct}% · {dur}' if dur else f'{pct}%'
        return BOLT_ICON, label, 'charging'
    if kind == 'plugged':
        return PLUG_ICON, f'{pct}%', 'plugged'
    label = f'{pct}% · {dur}' if dur else f'{pct}%'
    return battery_glyph(pct), label, level_state(pct)


def headline(host):
    """Return the popup's top summary line for HOST."""
    kind = host['kind']
    pct = host.get('percent')
    dur = format_duration(host.get('minutes'))
    if kind == 'ac' or pct is None:
        return 'Power · Always on AC'
    if kind == 'charging':
        return f'Power · Charging · {pct}%' + (f' ({dur} to full)' if dur else '')
    if kind == 'plugged':
        return f'Power · AC power · {pct}%'
    return f'Power · On battery · {pct}%' + (f' ({dur} left)' if dur else '')


def normalize_key(text):
    """Normalize a MAC address, serial, or name for deduplication."""
    cleaned = re.sub(r'[^a-z0-9]', '', (text or '').lower())
    return cleaned


def merge_devices(*device_lists):
    """Deduplicate peripheral dicts across sources, keeping the first seen per address/name."""
    seen_keys = set()
    seen_names = set()
    merged = []
    for devices in device_lists:
        for dev in devices:
            pct = clamp_percent(dev.get('percent'))
            name = (dev.get('name') or '').strip()
            if pct is None or not name:
                continue
            addr_key = normalize_key(dev.get('address'))
            name_key = normalize_key(name)
            if (addr_key and addr_key in seen_keys) or name_key in seen_names:
                continue
            if addr_key:
                seen_keys.add(addr_key)
            seen_names.add(name_key)
            merged.append({
                'name': name,
                'category': dev.get('category') or infer_category(name),
                'percent': pct,
                'charging': bool(dev.get('charging')),
                'detail': dev.get('detail') or '',
            })
    return merged


# ---- macOS parsers ----

_IOREG_PROP = re.compile(r'^\s*"([^"]+)"\s*=\s*(.+?)\s*$')


def parse_ioreg_blocks(text):
    """Parse `ioreg -r ... -d 1 -w 0' text output into a list of property dicts."""
    if isinstance(text, (bytes, bytearray)):
        if text.lstrip().startswith(b'<?xml'):
            try:
                loaded = plistlib.loads(text)
                return [d for d in loaded if isinstance(d, dict)] if isinstance(loaded, list) else []
            except Exception:
                return []
        text = text.decode('utf-8', errors='replace')
    if not text or not text.strip():
        return []
    blocks = []
    for chunk in re.split(r'(?m)^\+-o\s+', text):
        if '{' not in chunk:
            continue
        props = {}
        body = chunk.split('{', 1)[1]
        for line in body.splitlines():
            stripped = line.strip()
            if stripped == '}':
                break
            match = _IOREG_PROP.match(line)
            if not match:
                continue
            key, raw = match.group(1), match.group(2)
            if raw == 'Yes':
                props[key] = True
            elif raw == 'No':
                props[key] = False
            elif re.fullmatch(r'-?\d+', raw):
                props[key] = int(raw)
            elif len(raw) >= 2 and raw.startswith('"') and raw.endswith('"'):
                props[key] = raw[1:-1]
            elif len(raw) >= 2 and raw.startswith('<') and raw.endswith('>'):
                props[key] = raw[1:-1]
        if props:
            blocks.append(props)
    return blocks


def parse_pmset_minutes(text):
    """Extract remaining minutes from `pmset -g batt' output if present."""
    match = re.search(r'(\d+):(\d+)\s+remaining', text or '')
    if not match:
        return None
    return int(match.group(1)) * 60 + int(match.group(2))


def parse_macos_smart_battery(ioreg_output, pmset_text=''):
    """Parse `ioreg -r -c AppleSmartBattery -d 1 -w 0' output into a host dict."""
    items = parse_ioreg_blocks(ioreg_output)
    if not items:
        return {'kind': 'ac', 'percent': None, 'minutes': None}
    bat = items[0]
    cur = bat.get('CurrentCapacity')
    max_cap = bat.get('MaxCapacity')
    if isinstance(cur, int) and isinstance(max_cap, int) and max_cap > 0:
        pct = cur if max_cap == 100 else int(round(100.0 * cur / max_cap))
    else:
        pct = clamp_percent(cur)
    if pct is None:
        return {'kind': 'ac', 'percent': None, 'minutes': None}

    charging = bool(bat.get('IsCharging'))
    external = bool(bat.get('ExternalConnected'))
    if charging:
        kind = 'charging'
        candidates = (bat.get('TimeRemaining'), bat.get('AvgTimeToFull'))
    elif external:
        kind = 'plugged'
        candidates = ()
    else:
        kind = 'discharging'
        candidates = (bat.get('TimeRemaining'), bat.get('AvgTimeToEmpty'))

    minutes = None
    for cand in candidates:
        if format_duration(cand) is not None:
            minutes = int(cand)
            break
    if minutes is None and kind in ('charging', 'discharging'):
        minutes = parse_pmset_minutes(pmset_text)
    return {'kind': kind, 'percent': clamp_percent(pct), 'minutes': minutes}


def parse_macos_ioreg_peripherals(ioreg_output):
    """Parse `ioreg -r -k BatteryPercent -d 1 -w 0' output into peripheral dicts."""
    items = parse_ioreg_blocks(ioreg_output)
    found = []
    for entry in items:
        if entry.get('Built-In') is True or entry.get('IOClass') == 'AppleSmartBattery':
            continue
        pct = clamp_percent(entry.get('BatteryPercent'))
        name = (str(entry.get('Product') or '')).strip()
        if pct is None or not name:
            continue
        bd_addr = entry.get('BD_ADDR')
        addr = (entry.get('DeviceAddress')
                or entry.get('SerialNumber')
                or (bd_addr.hex() if isinstance(bd_addr, (bytes, bytearray)) else str(bd_addr or '')))
        hint = entry.get('Accessory Category') or ''
        charging = bool(entry.get('IsCharging')) or entry.get('BatteryStatusFlags') in (1, 2, 3)
        found.append({
            'name': name,
            'address': str(addr),
            'category': infer_category(name, str(hint)),
            'percent': pct,
            'charging': charging,
        })
    return found


def _parse_pct_str(value):
    if isinstance(value, (int, float)):
        return clamp_percent(value)
    if isinstance(value, str):
        m = re.search(r'(\d+)\s*%', value)
        if m:
            return clamp_percent(int(m.group(1)))
    return None


def parse_macos_bluetooth_profiler(json_text):
    """Parse `system_profiler SPBluetoothDataType -json' into connected battery peripherals."""
    if not json_text or not json_text.strip():
        return []
    try:
        data = json.loads(json_text)
    except ValueError:
        return []
    roots = data.get('SPBluetoothDataType')
    if not isinstance(roots, list):
        return []
    found = []
    for root in roots:
        if not isinstance(root, dict):
            continue
        connected = root.get('device_connected')
        if not isinstance(connected, list):
            continue
        for item in connected:
            if not isinstance(item, dict):
                continue
            for name, info in item.items():
                if not isinstance(info, dict):
                    continue
                main_pct = _parse_pct_str(info.get('device_batteryLevelMain')
                                          or info.get('device_batteryLevel'))
                left = _parse_pct_str(info.get('device_batteryLevelLeft'))
                right = _parse_pct_str(info.get('device_batteryLevelRight'))
                case = _parse_pct_str(info.get('device_batteryLevelCase'))
                parts = []
                if left is not None:
                    parts.append(f'L {left}%')
                if right is not None:
                    parts.append(f'R {right}%')
                if case is not None:
                    parts.append(f'Case {case}%')
                if main_pct is None:
                    bud_levels = [x for x in (left, right) if x is not None]
                    main_pct = min(bud_levels) if bud_levels else case
                if main_pct is None:
                    continue
                found.append({
                    'name': name,
                    'address': info.get('device_address') or '',
                    'category': infer_category(name, info.get('device_minorType') or ''),
                    'percent': main_pct,
                    'charging': False,
                    'detail': ' · '.join(parts),
                })
    return found


# ---- Linux parsers ----

def _read_sysfs_text(path):
    try:
        return path.read_text().strip()
    except OSError:
        return None


def _read_sysfs_int(path):
    text = _read_sysfs_text(path)
    if text is None:
        return None
    try:
        return int(text)
    except ValueError:
        return None


def scan_linux_sysfs(root=LINUX_POWER_SUPPLY):
    """Read `/sys/class/power_supply' into (host_dict, peripheral_list)."""
    try:
        entries = sorted(root.iterdir(), key=lambda p: p.name)
    except OSError:
        return {'kind': 'ac', 'percent': None, 'minutes': None}, []

    sys_bats = []
    mains_online = False
    peripherals = []

    for entry in entries:
        ptype = (_read_sysfs_text(entry / 'type') or '').lower()
        scope = (_read_sysfs_text(entry / 'scope') or '').lower()
        present = _read_sysfs_text(entry / 'present')
        online = _read_sysfs_text(entry / 'online')
        if present == '0' or online == '0':
            continue

        if ptype in ('mains', 'ups') or (ptype == 'usb' and scope != 'device'):
            if online == '1':
                mains_online = True
            continue

        is_device = (
            scope == 'device'
            or entry.name.startswith(('hid-', 'hidpp_battery', 'dev_', 'bluez', 'sony_controller', 'ps-controller'))
        )
        if ptype == 'battery' and not is_device:
            cap = _read_sysfs_int(entry / 'capacity')
            status = (_read_sysfs_text(entry / 'status') or '').lower()
            e_now = _read_sysfs_int(entry / 'energy_now') or _read_sysfs_int(entry / 'charge_now')
            e_full = _read_sysfs_int(entry / 'energy_full') or _read_sysfs_int(entry / 'charge_full')
            p_now = _read_sysfs_int(entry / 'power_now') or _read_sysfs_int(entry / 'current_now')
            t_empty = _read_sysfs_int(entry / 'time_to_empty_now')
            t_full = _read_sysfs_int(entry / 'time_to_full_now')
            if cap is None and e_now is not None and e_full:
                cap = int(round(100.0 * e_now / e_full))
            if cap is not None:
                sys_bats.append({
                    'cap': cap, 'status': status,
                    'e_now': e_now, 'e_full': e_full, 'p_now': p_now,
                    't_empty': t_empty, 't_full': t_full,
                })
        elif is_device:
            cap = _read_sysfs_int(entry / 'capacity')
            if cap is None:
                continue
            model = (_read_sysfs_text(entry / 'model_name')
                     or _read_sysfs_text(entry / 'manufacturer')
                     or entry.name)
            serial = _read_sysfs_text(entry / 'serial_number') or entry.name
            status = (_read_sysfs_text(entry / 'status') or '').lower()
            peripherals.append({
                'name': model,
                'address': serial,
                'category': infer_category(model, entry.name),
                'percent': cap,
                'charging': status == 'charging',
            })

    if not sys_bats:
        return {'kind': 'ac', 'percent': None, 'minutes': None}, peripherals

    # Aggregate across BAT0/BAT1 if a laptop has dual batteries
    statuses = [b['status'] for b in sys_bats]
    total_now = sum(b['e_now'] for b in sys_bats if b['e_now'] is not None)
    total_full = sum(b['e_full'] for b in sys_bats if b['e_full'] is not None)
    total_power = sum(b['p_now'] for b in sys_bats if b['p_now'] and b['p_now'] > 0)
    if total_full > 0 and any(b['e_now'] is not None for b in sys_bats):
        pct = clamp_percent(100.0 * total_now / total_full)
    else:
        pct = clamp_percent(sum(b['cap'] for b in sys_bats) / len(sys_bats))

    if 'charging' in statuses:
        kind = 'charging'
        t_secs = next((b['t_full'] for b in sys_bats if b['t_full'] and b['t_full'] > 0), None)
        minutes = (t_secs // 60) if t_secs else (
            int(round(60.0 * max(0, total_full - total_now) / total_power))
            if total_power > 0 and total_full > total_now else None
        )
    elif 'discharging' in statuses and not mains_online:
        kind = 'discharging'
        t_secs = next((b['t_empty'] for b in sys_bats if b['t_empty'] and b['t_empty'] > 0), None)
        minutes = (t_secs // 60) if t_secs else (
            int(round(60.0 * total_now / total_power)) if total_power > 0 and total_now > 0 else None
        )
    elif 'discharging' in statuses:
        kind = 'discharging'
        minutes = int(round(60.0 * total_now / total_power)) if total_power > 0 and total_now > 0 else None
    else:
        kind = 'plugged'
        minutes = None

    return {'kind': kind, 'percent': pct, 'minutes': minutes}, peripherals


def parse_linux_upower(text):
    """Parse `upower -d' output for connected wireless peripherals."""
    if not text or not text.strip():
        return []
    peripherals = []
    blocks = re.split(r'\n(?=Device:\s+)', text.strip())
    for block in blocks:
        header = block.splitlines()[0] if block else ''
        if not header.startswith('Device:') or 'DisplayDevice' in header:
            continue
        fields = {}
        section = ''
        for raw_line in block.splitlines()[1:]:
            if not raw_line.strip():
                continue
            indent = len(raw_line) - len(raw_line.lstrip(' '))
            line = raw_line.strip()
            if indent <= 2 and line.endswith(':') and ':' not in line[:-1]:
                section = line[:-1].lower()
                continue
            if ':' in line:
                k, _, v = line.partition(':')
                fields[f'{section}.{k.strip().lower()}' if indent > 2 else k.strip().lower()] = v.strip()

        if section not in ('mouse', 'keyboard', 'headset', 'headphones', 'gaming-input',
                           'touchpad', 'tablet', 'media-player', 'phone', 'computer', 'bluetooth-generic'):
            # Check if any recognized peripheral header existed in the block
            block_types = [
                s for s in ('mouse', 'keyboard', 'headset', 'headphones', 'gaming-input',
                            'touchpad', 'tablet', 'bluetooth-generic')
                if re.search(rf'^\s{{2}}{s}:\s*$', block, re.M)
            ]
            if not block_types:
                continue
            dev_type = block_types[0]
        else:
            dev_type = section

        present = fields.get(f'{dev_type}.present') or fields.get('present')
        if present and present.lower() == 'no':
            continue
        pct = _parse_pct_str(fields.get(f'{dev_type}.percentage') or fields.get('percentage'))
        if pct is None:
            continue
        model = fields.get('model') or fields.get('native-path') or dev_type.title()
        serial = fields.get('serial') or fields.get('native-path') or model
        state = (fields.get(f'{dev_type}.state') or fields.get('state') or '').lower()
        peripherals.append({
            'name': model,
            'address': serial,
            'category': infer_category(model, dev_type),
            'percent': pct,
            'charging': state == 'charging',
        })
    return peripherals


# ---- Live system runners ----

def _run(cmd, timeout=2.5, binary=False):
    try:
        res = subprocess.run(cmd, capture_output=True, text=not binary, timeout=timeout)
        return res.stdout if res.returncode == 0 or res.stdout else (b'' if binary else '')
    except (OSError, subprocess.TimeoutExpired):
        return b'' if binary else ''


def collect_macos(include_peripherals=True):
    smart = _run([IOREG, '-r', '-c', 'AppleSmartBattery', '-d', '1', '-w', '0'])
    pmset = _run([PMSET, '-g', 'batt']) if smart else ''
    host = parse_macos_smart_battery(smart, pmset)
    if not include_peripherals:
        return {'host': host, 'devices': []}
    hid_text = _run([IOREG, '-r', '-k', 'BatteryPercent', '-d', '1', '-w', '0'])
    bt_json = _run([SYSTEM_PROFILER, 'SPBluetoothDataType', '-json'], timeout=3.0)
    devices = merge_devices(
        parse_macos_ioreg_peripherals(hid_text),
        parse_macos_bluetooth_profiler(bt_json),
    )
    return {'host': host, 'devices': devices}


def collect_linux(include_peripherals=True, sysfs_root=LINUX_POWER_SUPPLY):
    host, sysfs_devs = scan_linux_sysfs(sysfs_root)
    if not include_peripherals:
        return {'host': host, 'devices': []}
    upower_text = _run([UPOWER, '-d'], timeout=2.5)
    devices = merge_devices(sysfs_devs, parse_linux_upower(upower_text))
    return {'host': host, 'devices': devices}


def collect(include_peripherals=True):
    if sys.platform == 'darwin':
        return collect_macos(include_peripherals=include_peripherals)
    return collect_linux(include_peripherals=include_peripherals)


if __name__ == '__main__':
    print(json.dumps(collect(include_peripherals=True), indent=2))
