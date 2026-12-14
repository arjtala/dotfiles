#!/usr/bin/env python3
"""Host power status and connected Bluetooth/wireless battery popup, for the battery item.

    battery.py update     the item's script
    battery.py toggle     its click: the popup
    battery.py status     print what it found and draw nothing, to debug

The bar shows:
  - Laptop on battery: battery glyph + `% · remaining' (e.g. `78% · 4h 12m')
  - Laptop charging:   lightning bolt `' + `% · time to full'
  - Laptop on AC hold: plug `' + `%'
  - Desktop (no battery): plug `' + `AC'

Clicking opens a panel listing every currently connected Bluetooth / wireless
peripheral that reports a battery (trackpads, mice, keyboards, headphones),
whatever machine or desk you are at.

Compatible with Python 3.9+ (macOS system python3).
"""
import math
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import popup as p  # noqa: E402
import power_status as power  # noqa: E402

ITEM = p.BATTERY
MAX_DEVICES = 8
WIDTH = 34
LABEL_WIDTH = math.ceil(WIDTH * p.CHAR) + 2
ROWS = ['title'] + [f'dev{i}' for i in range(MAX_DEVICES)] + ['empty', 'more']

STATE_COLORS = {
    'ac': 'BR_GREEN',
    'plugged': 'BR_GREEN',
    'charging': 'BR_GREEN',
    'normal': 'BR_GREEN',
    'warning': 'BR_YELLOW',
    'critical': 'BR_RED',
}
DEVICE_COLORS = {
    'normal': 'FG',
    'warning': 'BR_YELLOW',
    'critical': 'BR_RED',
}


def clip(text, length):
    return text if len(text) <= length else text[:length - 1].rstrip() + '…'


def device_row_text(device):
    """Format one peripheral as fixed-width `icon  name ... [bolt]NN%'."""
    glyph = power.device_icon(device.get('category'))
    pct = '' if device['percent'] is None else f"{device['percent']}%"  # None: charging, level unknown
    pct_str = f"{power.BOLT_ICON} {pct}".rstrip() if device.get('charging') else pct
    detail = device.get('detail') or ''
    raw_name = f"{device['name']} ({detail})" if detail else device['name']
    # Reserve space for `G  ` (3 cols) + at least 2 spaces + pct_str
    max_name = max(8, WIDTH - 3 - 2 - len(pct_str))
    name = clip(raw_name, max_name)
    pad = max(2, WIDTH - 3 - len(name) - len(pct_str))
    return f"{glyph}  {name}{' ' * pad}{pct_str}"


def popup_rows(snapshot):
    """Return the popup's rows as (item_suffix, text_or_None, palette_key)."""
    host = snapshot['host']
    devices = snapshot.get('devices') or []
    _, _, host_state = power.bar_summary(host)
    rows = [('title', clip(power.headline(host), WIDTH), STATE_COLORS[host_state])]

    shown = devices[:MAX_DEVICES]
    for index in range(MAX_DEVICES):
        if index < len(shown):
            dev = shown[index]
            d_state = 'normal' if dev.get('charging') else power.level_state(dev['percent'])
            rows.append((f'dev{index}', device_row_text(dev), DEVICE_COLORS[d_state]))
        else:
            rows.append((f'dev{index}', None, 'FG'))

    rows.append(('empty', None if devices else 'No Bluetooth batteries', 'FG2'))
    extra = len(devices) - len(shown)
    rows.append(('more', f'and {extra} more' if extra > 0 else None, 'FG2'))
    return rows


def create():
    palette = p.colors()
    args = ['--remove', f'/{ITEM}\\.i\\..*/',
            '--set', ITEM, 'popup.align=right', f'popup.background.color={palette["BG1"]}',
            f'popup.background.corner_radius={p.RADIUS}', 'popup.background.border_width=0']
    for name in ROWS:
        item = f'{ITEM}.i.{name}'
        args += p.row_settings(item, ITEM)
        args += ['--set', item, f'label.width={LABEL_WIDTH}']
    p.bar(*args)


def render(snapshot, popup_open):
    palette = p.colors()
    icon, label_text, state = power.bar_summary(snapshot['host'])
    color = palette[STATE_COLORS[state]]
    args = ['--set', ITEM, 'drawing=on', f'icon={icon}', f'label={label_text}',
            f'icon.color={color}', f'label.color={color}']
    if popup_open:
        bold = 'JetBrainsMono Nerd Font:Bold:13.0'
        for name, text, key in popup_rows(snapshot):
            item = f'{ITEM}.i.{name}'
            if not text:
                args += p.hide(item)
            else:
                extra = {'label.font': bold} if name == 'title' else {}
                args += p.show(item, text, palette[key], **extra)
    p.bar(*args)


def update():
    if os.environ.get('SENDER') == 'mouse.exited.global':
        p.close(ITEM)
        return
    open_now = p.is_open(ITEM)
    render(power.collect(include_peripherals=open_now), open_now)
    if not open_now:
        # Catch a USB-receiver mouse while it is in use, so the popup has a recent
        # reading even when the mouse is asleep by the time the popup opens
        power.refresh_logitech_cache()


def toggle():
    p.toggle(ITEM, create, lambda: render(power.collect(include_peripherals=True), True))


def status():
    snap = power.collect(include_peripherals=True)
    icon, label_text, state = power.bar_summary(snap['host'])
    print(f'bar:   {icon}  {label_text}  ({state})')
    print(f'title: {power.headline(snap["host"])}')
    for dev in snap['devices']:
        print(f'  {device_row_text(dev)}')
    if not snap['devices']:
        print('  (no connected peripheral batteries)')


def main():
    action = sys.argv[1] if len(sys.argv) > 1 else 'update'
    {'update': update, 'toggle': toggle, 'status': status}[action]()


if __name__ == '__main__':
    main()
