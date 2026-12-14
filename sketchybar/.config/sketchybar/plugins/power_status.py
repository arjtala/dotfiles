#!/usr/bin/env python3
"""Host power and connected peripheral battery discovery, shared by SketchyBar and Waybar.

Discovers:
  - Host power (`host`):
      * Laptop discharging: percentage + remaining minutes (when reported)
      * Laptop charging:    percentage + minutes to full (when reported), lightning icon
      * Laptop on AC hold:  percentage, plug icon
      * Desktop (no system battery): always-on AC (`kind == 'ac'`), plug icon + `AC'
  - Connected peripherals (`devices`):
      * macOS: `ioreg -r -k BatteryPercent -d 1' (Magic Trackpad, BLE mice/keyboards)
               plus `system_profiler SPBluetoothDataType -json' (AirPods, headsets, etc.)
               plus HID++ battery queries to Logitech Unifying/Bolt USB receivers over IOKit
               (the last reading is cached and shown while the device sleeps)
      * Linux: `/sys/class/power_supply/*' (`scope == Device' / `hid-*', covering both
               Bluetooth and Logitech HID++ Unifying/Bolt devices) plus `upower -d'

Compatible with Python 3.9+ (macOS system python3) with no third-party dependencies.
"""
import collections
import contextlib
import ctypes
import ctypes.util
import fcntl
import itertools
import json
import os
from pathlib import Path
import plistlib
import re
import subprocess
import sys
import time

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
            if not name or (pct is None and not dev.get('charging')):
                continue  # a charging device may not know its level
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


# ---- Logitech Unifying / Bolt USB receivers (HID++ battery queries) ----
#
# macOS exposes BatteryPercent only for Bluetooth HID devices. Logitech mice and
# trackballs on the little Unifying (046d:c52b) or Bolt (046d:c548) USB receivers
# look like plain wired USB mice to the OS, so the battery has to be asked over
# HID++, the way Solaar does on Linux, through the receiver's vendor interface
# (usage page 0xFF00, which needs no Input Monitoring permission):
#
#   - Requests are 7-byte Output reports 0x10 whose buffer starts with the
#     report-ID byte: IOHIDDeviceSetReport sends it as-is, and without that byte
#     the receiver stalls the SET_REPORT (0xe0005000, kUSBHostReturnPipeStalled).
#   - Answers arrive on their own as Input reports 0x10/0x11 (devices answer short
#     requests with long reports), so an input-report callback collects them while
#     the run loop is pumped; GetReport cannot read them.
#   - Every process with the receiver open sees every answer, and some answers
#     (IRoot.GetFeature, register errors) do not say which request they answer. So
#     requests rotate their software ID, stale input is drained before each write,
#     and our own runs (the bar's refresh, a click, a terminal) take turns on a lock.
#   - The receiver answers its 0xB5 registers (paired devices, their names) itself.
#   - An idle device drops its radio link, and the receiver then answers every
#     request for it with error 0x09. Its last reading is kept in LOGI_CACHE and
#     shown with its age until it can be read again.

LOGITECH_VENDOR_ID = 0x046D
LOGI_UNIFYING_PIDS = (0xC52B, 0xC532)
LOGI_BOLT_PIDS = (0xC548,)
LOGI_RECEIVER_PIDS = LOGI_UNIFYING_PIDS + LOGI_BOLT_PIDS
LOGI_SLOTS = range(1, 7)
LOGI_CACHE = Path.home() / '.cache' / 'sketchybar' / 'logitech-batteries.json'
LOGI_REFRESH_SECONDS = 120       # the bar's routine refresh queries the receivers at most this often
LOGI_LOCK_WAIT = 3.0             # seconds a popup waits while another run talks to the receivers
HIDPP_TIMEOUT_MS = 1000          # for an answer, from a device or the receiver
HIDPP_USAGE_PAGE = 0xFF00
HIDPP_SHORT = 0x10               # report ID of 7-byte messages
HIDPP_LONG = 0x11                # report ID of 20-byte messages
HIDPP_RECEIVER = 0xFF            # device index of the receiver itself
HIDPP_SW_ID = 0x0A               # default software-ID nibble; answers echo it
HIDPP10_ERROR = 0x8F             # error answer from the receiver (HID++ 1.0)
HIDPP20_ERROR = 0xFF             # error answer from a device (HID++ 2.0)
HIDPP10_GET_LONG_REGISTER = 0x83
REG_RECEIVER_INFO = 0xB5
FEAT_BATTERY_STATUS = 0x1000     # MX Ergo, MX Master 2S and most HID++ 2.0 mice
FEAT_UNIFIED_BATTERY = 0x1004    # MX Master 3, MX Anywhere 3 and newer Bolt devices
BATTERY_ON_POWER = (1, 2, 3, 4)  # recharging, almost full, full, slow recharge
UNIFIED_APPROX_PERCENT = ((8, 90), (4, 50), (2, 20), (1, 5))  # coarse level flag -> percent
DEVICE_KIND_CATEGORY = {0x01: 'keyboard', 0x02: 'mouse', 0x03: 'keyboard', 0x08: 'mouse',
                        0x09: 'trackpad', 0x0B: 'gamepad', 0x0D: 'headphones'}
_IOHID_REPORT_TYPE_OUTPUT = 1
_KCFNUMBER_INT = 9               # kCFNumberIntType
_KCFRUNLOOP_RUN_FINISHED = 1     # the run loop had nothing to wait on
_KCFRUNLOOP_RUN_HANDLED_SOURCE = 4
_REPORT_CALLBACK = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p,
                                    ctypes.c_int, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_long)

_SW_ID_RING = list(range(0x2, 0x10))  # 0 marks device notifications; Solaar also uses 2..15
_sw_ids = itertools.cycle(_SW_ID_RING[os.getpid() % 14:] + _SW_ID_RING[:os.getpid() % 14])


def next_sw_id():
    """The next software ID, rotating over 0x2..0xF from a per-process start, so a late
    answer, or another process's, does not pass for the answer to a later request."""
    return next(_sw_ids)


class LogiReceiverError(Exception):
    """The receiver stopped answering (wedged, busy or unplugged)."""


class _LogiIOKit:
    """HID++ transport over IOHIDManager/IOHIDDevice, via stdlib ctypes only.
    One receiver is open at a time: its Input reports queue up for read()."""

    BUFFER_SIZE = 64  # above the receiver's MaxInputReportSize (32)

    def __init__(self):
        self.iokit = ctypes.CDLL(ctypes.util.find_library('IOKit'))
        self.cf = ctypes.CDLL(ctypes.util.find_library('CoreFoundation'))
        vp, i32, u32, clong = ctypes.c_void_p, ctypes.c_int, ctypes.c_uint32, ctypes.c_long
        # Declare every signature: ctypes defaults returns to a 32-bit int, which truncates pointers
        for lib, name, restype, argtypes in (
            (self.iokit, 'IOHIDManagerCreate', vp, [vp, u32]),
            (self.iokit, 'IOHIDManagerSetDeviceMatching', None, [vp, vp]),
            (self.iokit, 'IOHIDManagerCopyDevices', vp, [vp]),
            (self.iokit, 'IOHIDDeviceGetProperty', vp, [vp, vp]),
            (self.iokit, 'IOHIDDeviceOpen', i32, [vp, u32]),
            (self.iokit, 'IOHIDDeviceClose', i32, [vp, u32]),
            (self.iokit, 'IOHIDDeviceSetReport', i32, [vp, i32, clong, ctypes.c_char_p, clong]),
            (self.iokit, 'IOHIDDeviceRegisterInputReportCallback', None, [vp, vp, clong, vp, vp]),
            (self.iokit, 'IOHIDDeviceScheduleWithRunLoop', None, [vp, vp, vp]),
            (self.iokit, 'IOHIDDeviceUnscheduleFromRunLoop', None, [vp, vp, vp]),
            (self.cf, 'CFStringCreateWithCString', vp, [vp, ctypes.c_char_p, u32]),
            (self.cf, 'CFNumberCreate', vp, [vp, i32, vp]),
            (self.cf, 'CFNumberGetValue', ctypes.c_bool, [vp, i32, vp]),
            (self.cf, 'CFDictionaryCreateMutable', vp, [vp, clong, vp, vp]),
            (self.cf, 'CFDictionarySetValue', None, [vp, vp, vp]),
            (self.cf, 'CFSetGetCount', clong, [vp]),
            (self.cf, 'CFSetGetValues', None, [vp, ctypes.POINTER(vp)]),
            (self.cf, 'CFRunLoopGetCurrent', vp, []),
            (self.cf, 'CFRunLoopRunInMode', i32, [vp, ctypes.c_double, ctypes.c_bool]),
        ):
            function = getattr(lib, name)
            function.restype, function.argtypes = restype, argtypes
        self.mode = vp.in_dll(self.cf, 'kCFRunLoopDefaultMode').value
        self.loop = self.cf.CFRunLoopGetCurrent()
        self.mgr = self.iokit.IOHIDManagerCreate(None, 0)
        self._device_set = None                             # keeps the enumerated devices alive
        self._callback = _REPORT_CALLBACK(self._on_report)  # must outlive its registration
        self._buffers = {}
        self._reports = collections.deque()
        self.last_write_rc = 0

    def _on_report(self, context, result, sender, report_type, report_id, report, length):
        if result == 0 and report and length > 0:
            self._reports.append(ctypes.string_at(report, length))

    def _cf_string(self, text):
        return self.cf.CFStringCreateWithCString(None, text.encode(), 0x08000100)  # UTF-8

    def _cf_number(self, value):
        number = ctypes.c_int(value)
        return self.cf.CFNumberCreate(None, _KCFNUMBER_INT, ctypes.byref(number))

    def _int_property(self, device, name):
        prop = self.iokit.IOHIDDeviceGetProperty(device, self._cf_string(name))
        if not prop:
            return None
        value = ctypes.c_int()
        self.cf.CFNumberGetValue(prop, _KCFNUMBER_INT, ctypes.byref(value))
        return value.value

    def enumerate_receivers(self):
        """Return [{'device', 'product_id'}] for the HID++ interface of every Unifying/Bolt receiver."""
        matching = self.cf.CFDictionaryCreateMutable(
            None, 0,
            ctypes.addressof(ctypes.c_char.in_dll(self.cf, 'kCFTypeDictionaryKeyCallBacks')),
            ctypes.addressof(ctypes.c_char.in_dll(self.cf, 'kCFTypeDictionaryValueCallBacks')))
        for name, value in (('VendorID', LOGITECH_VENDOR_ID), ('PrimaryUsagePage', HIDPP_USAGE_PAGE)):
            self.cf.CFDictionarySetValue(matching, self._cf_string(name), self._cf_number(value))
        self.iokit.IOHIDManagerSetDeviceMatching(self.mgr, matching)
        self._device_set = self.iokit.IOHIDManagerCopyDevices(self.mgr)
        if not self._device_set:
            return []
        count = self.cf.CFSetGetCount(self._device_set)
        devices = (ctypes.c_void_p * count)()
        self.cf.CFSetGetValues(self._device_set, devices)
        receivers = []
        for device in devices:
            product_id = self._int_property(device, 'ProductID')
            if product_id in LOGI_RECEIVER_PIDS:
                receivers.append({'device': device, 'product_id': product_id})
        return receivers

    def open(self, device):
        """Open DEVICE and start queueing its Input reports; return the IOReturn (0 = success)."""
        rc = int(self.iokit.IOHIDDeviceOpen(device, 0))
        if rc == 0:
            buffer = self._buffers[device] = (ctypes.c_uint8 * self.BUFFER_SIZE)()
            self._reports.clear()
            self.iokit.IOHIDDeviceRegisterInputReportCallback(
                device, ctypes.addressof(buffer), self.BUFFER_SIZE,
                ctypes.cast(self._callback, ctypes.c_void_p), None)
            self.iokit.IOHIDDeviceScheduleWithRunLoop(device, self.loop, self.mode)
        return rc

    def write(self, device, frame):
        """Send FRAME, report-ID byte first, as an Output report; return the IOReturn (0 = success)."""
        frame = bytes(frame)
        self.last_write_rc = int(self.iokit.IOHIDDeviceSetReport(
            device, _IOHID_REPORT_TYPE_OUTPUT, frame[0], frame, len(frame)))
        return self.last_write_rc

    def read(self, device, timeout_ms):
        """Return the open receiver's next Input report (report-ID byte first), or b'' after TIMEOUT_MS."""
        deadline = time.monotonic() + timeout_ms / 1000.0
        while not self._reports:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or self.cf.CFRunLoopRunInMode(
                    self.mode, remaining, True) == _KCFRUNLOOP_RUN_FINISHED:
                return b''
        return self._reports.popleft()

    def drain(self, device):
        """Drop the Input reports received so far, such as late answers to earlier requests."""
        for _ in range(64):
            if self.cf.CFRunLoopRunInMode(self.mode, 0.0, True) != _KCFRUNLOOP_RUN_HANDLED_SOURCE:
                break
        self._reports.clear()

    def close(self, device):
        buffer = self._buffers.pop(device, None)
        if buffer is not None:
            self.iokit.IOHIDDeviceRegisterInputReportCallback(
                device, ctypes.addressof(buffer), self.BUFFER_SIZE, None, None)
            self.iokit.IOHIDDeviceUnscheduleFromRunLoop(device, self.loop, self.mode)
        self.iokit.IOHIDDeviceClose(device, 0)


# ---- HID++ messages and battery decoding (pure, unit-tested) ----

def hidpp_short(dev, feat, func, swid=HIDPP_SW_ID, params=b'\x00\x00\x00'):
    """Build a 7-byte HID++ 2.0 request: report 0x10, device index, feature index,
    function << 4 | software ID, then three parameter bytes."""
    params = (bytes(params) + b'\x00\x00\x00')[:3]
    return bytes([HIDPP_SHORT, dev & 0xFF, feat & 0xFF, ((func & 0x0F) << 4) | (swid & 0x0F)]) + params


def hidpp10_register_read(register, params=b''):
    """Build the receiver's HID++ 1.0 long-register read (sub-ID 0x83) of REGISTER."""
    params = (bytes(params) + b'\x00\x00\x00')[:3]
    return bytes([HIDPP_SHORT, HIDPP_RECEIVER, HIDPP10_GET_LONG_REGISTER, register & 0xFF]) + params


def parse_hidpp_frame(data):
    """Parse one HID++ report into a dict, or None when DATA is not HID++.
    `feat' is the feature index (HID++ 2.0) or sub-ID (HID++ 1.0) and `address' the
    byte after it (function << 4 | software ID, or a register). Error answers (0x8F
    from the receiver, 0xFF from a HID++ 2.0 device) carry the request's feat and
    address, so they come back with those, `error' set, and the error `code'."""
    if not data or len(data) < 7 or data[0] not in (HIDPP_SHORT, HIDPP_LONG):
        return None
    data = bytes(data)
    error = data[2] in (HIDPP10_ERROR, HIDPP20_ERROR)
    feat, address, params = (data[3], data[4], data[5:]) if error else (data[2], data[3], data[4:])
    return {'dev': data[1], 'feat': feat, 'address': address, 'func': address >> 4,
            'swid': address & 0x0F, 'params': params, 'error': error,
            'code': data[5] if error else 0, 'raw': data}


def hidpp_answers(frame, request):
    """True when parsed FRAME is the answer, or the error answer, to REQUEST."""
    if not frame or (frame['dev'], frame['feat'], frame['address']) != (request[1], request[2], request[3]):
        return False
    # 0xB5 answers also echo the sub-register, which keeps concurrent register reads apart
    return frame['error'] or request[2] != HIDPP10_GET_LONG_REGISTER or frame['params'][:1] == request[4:5]


def hidpp_request(hid, device, request, timeout_ms=None):
    """Write REQUEST and return the parsed answer (possibly an error answer), or None
    when the write fails or nothing answers within TIMEOUT_MS (HIDPP_TIMEOUT_MS).
    Input received before the write is dropped first; other traffic, such as
    connection notifications, is skipped."""
    timeout_ms = HIDPP_TIMEOUT_MS if timeout_ms is None else timeout_ms
    hid.drain(device)
    if hid.write(device, request) != 0:
        return None
    deadline = time.monotonic() + timeout_ms / 1000.0
    while True:
        remaining_ms = int((deadline - time.monotonic()) * 1000)
        if remaining_ms <= 0:
            return None
        frame = parse_hidpp_frame(hid.read(device, remaining_ms))
        if hidpp_answers(frame, request):
            return frame


def battery_status_reading(params):
    """Decode feature 0x1000 GetBatteryLevelStatus: [level %, next level %, status].
    Returns (percent, charging); percent is None while charging, when devices such as
    the MX Ergo report level 0 (unknown)."""
    if len(params) < 3:
        return None
    charging = params[2] in BATTERY_ON_POWER
    if not params[0]:
        return (None, True) if charging else None
    return clamp_percent(params[0]), charging


def unified_battery_reading(params):
    """Decode feature 0x1004 GetStatus: [state of charge %, level flags, status, external power].
    Devices that only know coarse levels report 0 % and a level flag."""
    if len(params) < 3:
        return None
    charging = params[2] in BATTERY_ON_POWER
    percent = params[0] or next((pct for flag, pct in UNIFIED_APPROX_PERCENT if params[1] & flag), 0)
    if not percent:
        return (None, True) if charging else None
    return clamp_percent(percent), charging


def hidpp_ping(call, dev):
    """IRoot.GetProtocolVersion (function 1) as a ping: True when DEV is awake and in range.
    For a sleeping or switched-off device the receiver answers error 0x09 (or 0x04)."""
    answer = call(dev, 0x00, 0x1, b'\x00\x00\x5a')
    return bool(answer) and not answer['error'] and answer['params'][2:3] == b'\x5a'


def hidpp_feature_index(call, dev, feature):
    """IRoot.GetFeature (function 0): DEV's index for FEATURE, or None when it lacks it."""
    answer = call(dev, 0x00, 0x0, bytes([feature >> 8, feature & 0xFF]))
    if not answer or answer['error'] or not answer['params'][:1] or answer['params'][0] == 0:
        return None
    return answer['params'][0]


def hidpp_battery(call, dev):
    """Return (percent, charging) from DEV's feature 0x1000 or 0x1004, or None.
    The percent is None while a device charges without reporting its level."""
    for feature, function, decode in ((FEAT_BATTERY_STATUS, 0x0, battery_status_reading),
                                      (FEAT_UNIFIED_BATTERY, 0x1, unified_battery_reading)):
        index = hidpp_feature_index(call, dev, feature)
        if index is None:
            continue
        answer = call(dev, index, function)
        if answer and not answer['error']:
            reading = decode(answer['params'])
            if reading:
                return reading
    return None


def receiver_pairings(read_info, product_id):
    """List the devices paired with a receiver, from its 0xB5 registers.
    READ_INFO(sub_register, param) returns an answer's bytes (sub-register echo first),
    or None for an error answer such as an empty slot.
    Returns [{'slot', 'wpid', 'kind', 'serial', 'name'}]."""
    pairings = []
    for slot in LOGI_SLOTS:
        if product_id in LOGI_BOLT_PIDS:
            info = read_info(0x50 + slot, 0)
            if not info or len(info) < 8:
                continue
            wpid, kind, serial = info[3] << 8 | info[2], info[1] & 0x0F, info[4:8].hex()
            name = read_info(0x60 + slot, 1) or b''
            name = name[3:3 + min(14, name[2])] if len(name) > 3 else b''
        else:
            info = read_info(0x20 + slot - 1, 0)
            if not info or len(info) < 8:
                continue
            wpid, kind = info[3] << 8 | info[4], info[7] & 0x0F
            serial = (read_info(0x30 + slot - 1, 0) or b'')[1:5].hex()
            name = read_info(0x40 + slot - 1, 0) or b''
            name = name[2:2 + name[1]] if len(name) > 2 else b''
        pairings.append({'slot': slot, 'wpid': wpid, 'kind': kind, 'serial': serial,
                         'name': name.decode('ascii', errors='replace').strip('\x00 ')})
    return pairings


def logi_cache_key(product_id, pairing):
    """Identify a paired device across runs by its wpid and serial (the slot as a fallback)."""
    if pairing.get('serial'):
        return f"{pairing['wpid']:04x}-{pairing['serial']}"
    return f"{product_id:04x}-{pairing['slot']}-{pairing['wpid']:04x}"


def logi_cache_entry(cache, product_id, pairing):
    """Return (key, entry) for PAIRING. Without a serial (its register read was lost) it
    is the one cached entry with the same wpid, so the device keeps its reading."""
    key = logi_cache_key(product_id, pairing)
    entry = cache.get(key)
    if isinstance(entry, dict) or pairing.get('serial'):
        return key, entry if isinstance(entry, dict) else {}
    prefix = f"{pairing['wpid']:04x}-"
    matches = [k for k, v in cache.items() if k.startswith(prefix) and isinstance(v, dict)]
    return (matches[0], cache[matches[0]]) if len(matches) == 1 else (key, {})


def format_age(seconds):
    """Return a reading's age as `<1m', `12m', `3h' or `2d'."""
    minutes = int(max(0, seconds) // 60)
    if minutes < 1:
        return '<1m'
    if minutes < 60:
        return f'{minutes}m'
    if minutes < 24 * 60:
        return f'{minutes // 60}h'
    return f'{minutes // (24 * 60)}d'


def load_logi_cache(path=LOGI_CACHE):
    try:
        data = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_logi_cache(cache, path=LOGI_CACHE):
    """Write CACHE atomically into a private directory; failures are ignored."""
    path = Path(path)
    tmp = path.with_name(f'.{path.name}.{os.getpid()}')
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp.write_text(json.dumps(cache, indent=1, sort_keys=True))
        os.replace(tmp, path)
    except OSError:
        pass


@contextlib.contextmanager
def _logi_lock(cache_path, wait):
    """Hold an exclusive lock beside the cache while talking to the receivers, so two of
    our runs never take each other's answers. Yields False when another run still holds
    it after WAIT seconds (and True when no lock file can be made: nothing to lock with)."""
    path = Path(cache_path).with_name(f'.{Path(cache_path).name}.lock')
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        handle = open(path, 'a')
    except OSError:
        yield True
        return
    with handle:
        deadline = time.monotonic() + wait
        while True:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    yield False
                    return
                time.sleep(0.05)
        yield True


# ---- Logitech receiver queries ----

def _logi_call(hid, device):
    """Return call(dev, feat, func, params) -> answer, for HID++ 2.0 requests through DEVICE."""
    def call(dev, feat, func, params=b''):
        return hidpp_request(hid, device, hidpp_short(dev, feat, func, next_sw_id(), params))
    return call


def _receiver_info_reader(hid, device):
    """Return read_info(sub_register, param) for receiver_pairings(): an answer's bytes, or
    None for an error answer (an empty slot) or a lost one. It raises LogiReceiverError when
    the receiver seems wedged -- no answer to its first read, or two misses in a row -- so
    the caller falls back to cached readings instead of waiting out every read."""
    state = {'answered': False, 'misses': 0}

    def read_info(sub_register, param=0):
        answer = hidpp_request(hid, device, hidpp10_register_read(REG_RECEIVER_INFO, [sub_register, param]))
        if answer is None:
            state['misses'] += 1
            if not state['answered'] or state['misses'] >= 2:
                rc = getattr(hid, 'last_write_rc', 0) or 0
                raise LogiReceiverError(
                    f'receiver did not answer register 0xB5/0x{sub_register:02x}'
                    + (f' (write failed: IOReturn 0x{rc & 0xFFFFFFFF:08x})' if rc else ''))
            return None
        state['answered'], state['misses'] = True, 0
        return None if answer['error'] else answer['params']
    return read_info


def _logi_row(key, name, category, percent, charging, detail):
    return {'name': name, 'address': f'logi-hidpp-{key}', 'category': category,
            'percent': percent, 'charging': charging, 'detail': detail}


def _cached_logi_row(key, entry, now, name=None, category=None):
    """The last reading of a device that cannot be read now, with its age, or None. A device
    last seen charging shows just the bolt, since its old level is out of date."""
    at = entry.get('at')
    if isinstance(at, bool) or not isinstance(at, (int, float)):
        return None
    name = name or entry.get('name') or 'Logitech device'
    category = category or entry.get('category') or infer_category(name)
    detail = f'{format_age(now - at)} ago'
    if entry.get('charging'):
        return _logi_row(key, name, category, None, True, detail)
    percent = clamp_percent(entry.get('percent'))
    return None if percent is None else _logi_row(key, name, category, percent, False, detail)


def _cached_receiver_rows(cache, product_id, now):
    """Cached readings of the devices last read through a receiver of PRODUCT_ID, for when
    it cannot be read now."""
    rows = []
    for key, entry in cache.items():
        if isinstance(entry, dict) and entry.get('receiver') == product_id:
            row = _cached_logi_row(key, entry, now)
            if row:
                rows.append(row)
    return rows


def _query_receiver(backend, receiver, cache, now):
    """Rows for the devices paired with RECEIVER, updating CACHE with what is read."""
    device, product_id = receiver['device'], receiver['product_id']
    try:
        opened = backend.open(device) == 0
    except Exception:
        opened = False
    if not opened:
        return _cached_receiver_rows(cache, product_id, now)
    try:
        try:
            pairings = receiver_pairings(_receiver_info_reader(backend, device), product_id)
        except Exception:  # wedged or unplugged: show what was read before
            return _cached_receiver_rows(cache, product_id, now)
        call = _logi_call(backend, device)
        rows = []
        for pairing in pairings:
            key, entry = logi_cache_entry(cache, product_id, pairing)
            name = pairing['name'] or entry.get('name') or f"Logitech device {pairing['slot']}"
            category = DEVICE_KIND_CATEGORY.get(pairing['kind']) or infer_category(name)
            try:
                reading = hidpp_battery(call, pairing['slot']) if hidpp_ping(call, pairing['slot']) else None
            except Exception:
                reading = None
            if reading is None:
                row = _cached_logi_row(key, entry, now, name, category)
                if row:
                    rows.append(row)
                continue
            percent, charging = reading
            cache[key] = {'name': name, 'category': category, 'receiver': product_id, 'at': now,
                          'charging': charging,
                          'percent': entry.get('percent') if percent is None else percent}
            rows.append(_logi_row(key, name, category, percent, charging, 'USB dongle'))
        return rows
    finally:
        try:
            backend.close(device)
        except Exception:
            pass


def query_logitech_hidpp_devices(backend=None, receivers=None, cache_path=LOGI_CACHE, now=None,
                                 wait=LOGI_LOCK_WAIT):
    """Battery of every device paired with a plugged-in Logitech Unifying/Bolt receiver.
    A device that answers is read live and cached. One that is asleep, or behind a
    receiver that cannot be read now, shows its cached reading with its age (detail
    `3h ago'); one never read is left out. A device charging without reporting its level
    comes back with percent None. With WAIT 0 (the routine refresh) nothing is done
    while another run holds the receivers."""
    if backend is None:
        try:
            backend = _LogiIOKit()
        except Exception:
            return []
    try:
        receivers = backend.enumerate_receivers() if receivers is None else receivers
    except Exception:
        return []
    if not receivers:
        return []
    now = time.time() if now is None else now
    with _logi_lock(cache_path, wait) as locked:
        cache = load_logi_cache(cache_path)
        if not locked:
            if not wait:
                return []
            return [row for receiver in receivers
                    for row in _cached_receiver_rows(cache, receiver['product_id'], now)]
        found = []
        for receiver in receivers:
            found.extend(_query_receiver(backend, receiver, cache, now))
        cache['_checked_at'] = now
        save_logi_cache(cache, cache_path)
    return found


def refresh_logitech_cache(cache_path=LOGI_CACHE, max_age=LOGI_REFRESH_SECONDS, now=None):
    """Re-read the USB-receiver devices into the cache, at most every MAX_AGE seconds and
    never while another run is at it. The bar's routine update calls this, so the popup
    has a recent reading even when the device is asleep by the time it opens."""
    now = time.time() if now is None else now
    checked = load_logi_cache(cache_path).get('_checked_at')
    if isinstance(checked, (int, float)) and not isinstance(checked, bool) and 0 <= now - checked < max_age:
        return
    query_logitech_hidpp_devices(cache_path=cache_path, now=now, wait=0)


def logi_debug():
    """Print what the USB-receiver battery backend sees, for troubleshooting (read-only)."""
    try:
        backend = _LogiIOKit()
    except Exception as error:
        print(f'IOKit backend failed to initialise: {error!r}')
        return
    receivers = backend.enumerate_receivers()
    print(f'Unifying/Bolt receivers found: {len(receivers)}')
    if not receivers:
        print('(is the receiver plugged in?)')
        return
    cache = load_logi_cache()
    with _logi_lock(LOGI_CACHE, LOGI_LOCK_WAIT) as locked:
        if not locked:
            print('(another run is talking to the receiver; try again)')
            return
        for number, receiver in enumerate(receivers, 1):
            device, product_id = receiver['device'], receiver['product_id']
            rc = backend.open(device)
            print(f'receiver {number}: pid=0x{product_id:04x} open=0x{rc & 0xFFFFFFFF:08x}')
            if rc != 0:
                continue
            try:
                _logi_debug_receiver(backend, device, product_id, cache)
            finally:
                backend.close(device)


def _logi_debug_receiver(backend, device, product_id, cache):
    call = _logi_call(backend, device)
    try:
        pairings = receiver_pairings(_receiver_info_reader(backend, device), product_id)
    except LogiReceiverError as error:
        print(f'  {error}')
        return
    if not pairings:
        print('  no paired devices')
    for pairing in pairings:
        slot = pairing['slot']
        ping = call(slot, 0x00, 0x1, b'\x00\x00\x5a')
        if ping is None:
            rc = backend.last_write_rc
            state = f'write failed: IOReturn 0x{rc & 0xFFFFFFFF:08x}' if rc else 'no answer'
        elif ping['error']:
            state = f"unreachable, error 0x{ping['code']:02x}" + (
                ' (asleep or off: move it and retry)' if ping['code'] in (0x04, 0x09) else '')
        else:
            state = f"awake, HID++ {ping['params'][0]}.{ping['params'][1]}"
        print(f"  slot {slot}: {pairing['name'] or '?'} (wpid {pairing['wpid']:04x}, "
              f"kind {pairing['kind']}, serial {pairing['serial'] or '?'}): {state}")
        if ping and not ping['error']:
            battery = hidpp_battery(call, slot)
            if battery is None:
                print('    battery: no level (no 0x1000/0x1004 feature, or no answer)')
            else:
                level = 'level unknown' if battery[0] is None else f'{battery[0]}%'
                print(f"    battery: {level}{', charging' if battery[1] else ''}")
        _, entry = logi_cache_entry(cache, product_id, pairing)
        if isinstance(entry.get('at'), (int, float)):
            level = 'level unknown' if entry.get('percent') is None else f"{entry.get('percent')}%"
            print(f"    cached: {level}{', charging' if entry.get('charging') else ''}, "
                  f"{format_age(time.time() - entry['at'])} ago")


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
        query_logitech_hidpp_devices() if include_peripherals else [],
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
    if len(sys.argv) > 1 and sys.argv[1] == 'logi-debug':
        logi_debug()
    else:
        print(json.dumps(collect(include_peripherals=True), indent=2))
