#!/usr/bin/env python3
"""Host power status for Waybar's custom/battery module, and rows for its popup.

Shows:
  - Desktop (no system battery): `  AC' (always-on AC, never hidden!)
  - Laptop charging:             `  64% · 45m'
  - Laptop on AC hold:           `  100%'
  - Laptop discharging:          `  78% · 4h 12m' (yellow <= 20%, red <= 12%)

Click opens `popup.py battery', which lists all connected Bluetooth and
Logitech wireless HID++ peripheral batteries.
"""
import html
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import power_status as power  # noqa: E402


def device_row(device):
    """Return (icon, name, pct_text, state) for a connected peripheral."""
    glyph = power.device_icon(device.get('category'))
    detail = device.get('detail') or ''
    name = f"{device['name']} ({detail})" if detail else device['name']
    pct = '' if device['percent'] is None else f"{device['percent']}%"  # None: charging, level unknown
    pct_str = f"{power.BOLT_ICON} {pct}".rstrip() if device.get('charging') else pct
    state = 'normal' if device.get('charging') else power.level_state(device['percent'])
    return glyph, name, pct_str, state


def bar_output(snapshot):
    """Format Waybar custom-module JSON from SNAPSHOT."""
    icon, label_text, state = power.bar_summary(snapshot['host'])
    lines = [power.headline(snapshot['host'])]
    for glyph, name, pct_str, _ in map(device_row, snapshot.get('devices') or ()):
        lines.append(f'{glyph}  {name}  {pct_str}')
    return {
        'text': f'{icon}  {label_text}',
        'class': state,
        'tooltip': html.escape('\n'.join(lines)),
    }


if __name__ == '__main__':
    print(json.dumps(bar_output(power.collect(include_peripherals=False))))
