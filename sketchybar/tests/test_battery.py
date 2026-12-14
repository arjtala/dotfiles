import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest import mock

PLUGINS = Path(__file__).resolve().parents[1] / '.config/sketchybar/plugins'


def load_module(name):
    spec = importlib.util.spec_from_file_location(name, PLUGINS / f'{name}.py')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


popup = load_module('popup')
power = load_module('power_status')
battery = load_module('battery')


IOREG_SMART_DISCHARGING = """
+-o AppleSmartBattery  <class AppleSmartBattery, id 0x1000001, registered>
    {
      "ExternalConnected" = No
      "IsCharging" = No
      "CurrentCapacity" = 78
      "MaxCapacity" = 100
      "TimeRemaining" = 252
    }
"""

IOREG_SMART_CHARGING = """
+-o AppleSmartBattery  <class AppleSmartBattery, id 0x1000001, registered>
    {
      "ExternalConnected" = Yes
      "IsCharging" = Yes
      "CurrentCapacity" = 64
      "MaxCapacity" = 100
      "TimeRemaining" = 45
    }
"""

IOREG_SMART_PLUGGED = """
+-o AppleSmartBattery  <class AppleSmartBattery, id 0x1000001, registered>
    {
      "ExternalConnected" = Yes
      "IsCharging" = No
      "CurrentCapacity" = 100
      "MaxCapacity" = 100
      "TimeRemaining" = 65535
    }
"""

IOREG_PERIPHERALS = """
+-o AppleDeviceManagementHIDEventService  <class AppleDeviceManagementHIDEventService>
    {
      "Built-In" = No
      "DeviceAddress" = "1c-36-bb-07-a1-79"
      "Product" = "ArjPad"
      "Accessory Category" = "Trackpad"
      "BatteryPercent" = 96
      "BatteryStatusFlags" = 0
    }
+-o BNBTrackpadDevice  <class BNBTrackpadDevice>
    {
      "Built-In" = No
      "DeviceAddress" = "1C:36:BB:07:A1:79"
      "Product" = "ArjPad"
      "BatteryPercent" = 96
    }
+-o IOHIDDevice  <class IOHIDDevice>
    {
      "Built-In" = No
      "DeviceAddress" = "aa-bb-cc-dd-ee-ff"
      "Product" = "MX Ergo"
      "BatteryPercent" = 15
    }
"""

BT_PROFILER_JSON = """
{
  "SPBluetoothDataType": [
    {
      "device_connected": [
        {
          "ArjPad": {
            "device_address": "1C:36:BB:07:A1:79",
            "device_batteryLevelMain": "96%",
            "device_minorType": "Trackpad"
          }
        },
        {
          "AirPods Pro": {
            "device_address": "11:22:33:44:55:66",
            "device_batteryLevelLeft": "88%",
            "device_batteryLevelRight": "92%",
            "device_batteryLevelCase": "70%",
            "device_minorType": "Headphones"
          }
        }
      ]
    }
  ]
}
"""

UPOWER_SAMPLE = """
Device: /org/freedesktop/UPower/devices/line_power_AC
  native-path:          AC
  power supply:         yes
  line-power:
    online:             yes

Device: /org/freedesktop/UPower/devices/mouse_dev_DC_2C_26_01_02_03
  native-path:          /org/bluez/hci0/dev_DC_2C_26_01_02_03
  model:                MX Master 3S
  serial:               DC:2C:26:01:02:03
  power supply:         no
  mouse:
    present:             yes
    percentage:          65%
    state:               discharging

Device: /org/freedesktop/UPower/devices/touchpad_dev_AA_BB_CC_DD_EE_01
  native-path:          /org/bluez/hci0/dev_AA_BB_CC_DD_EE_01
  model:                Home Trackpad
  serial:               AA:BB:CC:DD:EE:01
  power supply:         no
  touchpad:
    present:             yes
    percentage:          10%
    state:               discharging
"""


class PowerParseTests(unittest.TestCase):
    def test_macos_discharging_charging_plugged_and_desktop_ac(self):
        dis = power.parse_macos_smart_battery(IOREG_SMART_DISCHARGING)
        self.assertEqual(dis, {'kind': 'discharging', 'percent': 78, 'minutes': 252})
        self.assertEqual(power.bar_summary(dis), ('\uf241', '78% · 4h 12m', 'normal'))

        chg = power.parse_macos_smart_battery(IOREG_SMART_CHARGING)
        self.assertEqual(chg, {'kind': 'charging', 'percent': 64, 'minutes': 45})
        self.assertEqual(power.bar_summary(chg), (power.BOLT_ICON, '64% · 45m', 'charging'))

        plg = power.parse_macos_smart_battery(IOREG_SMART_PLUGGED)
        self.assertEqual(plg, {'kind': 'plugged', 'percent': 100, 'minutes': None})
        self.assertEqual(power.bar_summary(plg), (power.PLUG_ICON, '100%', 'plugged'))

        desk = power.parse_macos_smart_battery('')
        self.assertEqual(desk, {'kind': 'ac', 'percent': None, 'minutes': None})
        self.assertEqual(power.bar_summary(desk), (power.PLUG_ICON, 'AC', 'ac'))
        self.assertEqual(power.headline(desk), 'Power · Always on AC')

    def test_warning_and_critical_levels(self):
        self.assertEqual(power.bar_summary({'kind': 'discharging', 'percent': 20, 'minutes': 35})[2], 'warning')
        self.assertEqual(power.bar_summary({'kind': 'discharging', 'percent': 12, 'minutes': 18})[2], 'critical')

    def test_macos_peripherals_deduplicate_across_ioreg_and_bluetooth_profiler(self):
        devs = power.merge_devices(
            power.parse_macos_ioreg_peripherals(IOREG_PERIPHERALS),
            power.parse_macos_bluetooth_profiler(BT_PROFILER_JSON),
        )
        self.assertEqual([(d['name'], d['category'], d['percent']) for d in devs], [
            ('ArjPad', 'trackpad', 96),
            ('MX Ergo', 'mouse', 15),
            ('AirPods Pro', 'headphones', 88),
        ])
        self.assertEqual(devs[2]['detail'], 'L 88% · R 92% · Case 70%')

    def test_linux_desktop_ac_and_laptop_sysfs_plus_upower_peripherals(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Desktop: only AC mains, no BAT0
            ac = root / 'AC'
            ac.mkdir()
            (ac / 'type').write_text('Mains\n')
            (ac / 'online').write_text('1\n')
            # Connected Logitech HID++ mouse in sysfs
            hid = root / 'hidpp_battery_0'
            hid.mkdir()
            (hid / 'type').write_text('Battery\n')
            (hid / 'scope').write_text('Device\n')
            (hid / 'model_name').write_text('MX Ergo\n')
            (hid / 'serial_number').write_text('406f-12-34\n')
            (hid / 'capacity').write_text('80\n')
            (hid / 'status').write_text('Discharging\n')

            host, sys_devs = power.scan_linux_sysfs(root)
            self.assertEqual(host, {'kind': 'ac', 'percent': None, 'minutes': None})
            merged = power.merge_devices(sys_devs, power.parse_linux_upower(UPOWER_SAMPLE))
            self.assertEqual([(d['name'], d['category'], d['percent']) for d in merged], [
                ('MX Ergo', 'mouse', 80),
                ('MX Master 3S', 'mouse', 65),
                ('Home Trackpad', 'trackpad', 10),
            ])

            # Add BAT0 discharging: 30 Wh left at 15 W => 120m (2h 00m)
            bat = root / 'BAT0'
            bat.mkdir()
            (bat / 'type').write_text('Battery\n')
            (bat / 'status').write_text('Discharging\n')
            (bat / 'capacity').write_text('50\n')
            (bat / 'energy_now').write_text('30000000\n')
            (bat / 'energy_full').write_text('60000000\n')
            (bat / 'power_now').write_text('15000000\n')
            (ac / 'online').write_text('0\n')

            laptop_host, _ = power.scan_linux_sysfs(root)
            self.assertEqual(laptop_host, {'kind': 'discharging', 'percent': 50, 'minutes': 120})
            self.assertEqual(power.bar_summary(laptop_host), ('\uf242', '50% · 2h 00m', 'normal'))


class LogitechHidppTests(unittest.TestCase):
    """HID++ framing and the receiver/dongle battery query, with a scripted fake backend."""

    def test_frame_roundtrip_and_error_parsing(self):
        frame = power.hidpp_short(0x01, 0x05, 0x01, 0x0A, b'\x10\x00\x00')
        self.assertEqual(frame, bytes([0x10, 0x01, 0x05, 0x1A, 0x10, 0x00, 0x00]))
        ok = power.parse_hidpp_frame(frame)
        self.assertEqual((ok['dev'], ok['feat'], ok['sub'], ok['seq'], ok['error']), (1, 5, 1, 0x0A, False))
        err = power.parse_hidpp_frame(bytes([0x10, 0x01, 0x8F, 0x0A, 0x01, 0x00, 0x00]))
        self.assertTrue(err['error'])
        self.assertEqual((err['orig_feat'], err['code'], err['seq']), (0, 1, 0x0A))
        self.assertIsNone(power.parse_hidpp_frame(b''))
        self.assertIsNone(power.parse_hidpp_frame(bytes([0x99, 1, 2, 3, 4, 5, 6])))

    def test_dongle_battery_query_with_fake_receiver(self):
        """Script a fake receiver: slot 1 = MX Ergo (0x1000), slot 2 = MX Master (0x1004),
        slots 3-6 empty. Verifies the whole ping -> feature-index -> battery -> name path."""
        seq = power.HIDPP_SEQ

        def short(dev, feat, sub, params=b'\x00\x00\x00'):
            return power.hidpp_short(dev, feat, sub, seq, params)

        responses = {
            # ping slot 1 and slot 2 (IRoot GetProtocolVersion: feat 0x00, third byte 0x0A)
            (1, 0x00, 0x0A, b'\x00\x00\x55'): short(1, 0, 0, b'\x00\x00\x55'),
            (2, 0x00, 0x0A, b'\x00\x00\x55'): short(2, 0, 0, b'\x00\x00\x55'),
            # slot 1: feature index for 0x1000 -> idx 5, battery 82% charging (status 1)
            (1, 0x00, 0x1A, b'\x10\x00\x00'): short(1, 0, 1, b'\x05\x00\x00'),
            (1, 0x05, 0x1A, b'\x00\x00\x00'): short(1, 5, 1, bytes([82, 0, 1])),
            # slot 2: no 0x1000 (error), 0x1004 -> idx 3, battery 64% discharging (status 0)
            (2, 0x00, 0x1A, b'\x10\x00\x00'): power.hidpp_short(2, 0x8F, 0x0, seq, b'\x01\x00\x00'),
            (2, 0x00, 0x1A, b'\x10\x04\x00'): short(2, 0, 1, b'\x03\x00\x00'),
            (2, 0x03, 0x1A, b'\x00\x00\x00'): short(2, 3, 1, bytes([64, 0, 0])),
            # names: slot 1 long response 'MX Ergo', slot 2 long response 'MX Master 3'
            (0xFF, 0x83, 0xB5, b'\x40\x00\x00'): bytes([0x11, 0xFF, 0x83, 0xB5, 7]) + b'MX Ergo' + b'\x00' * 8,
            (0xFF, 0x83, 0xB5, b'\x41\x00\x00'): bytes([0x11, 0xFF, 0x83, 0xB5, 11]) + b'MX Master 3' + b'\x00' * 4,
        }

        class FakeHid:
            def __init__(self):
                self.writes = []
                self.pending = b''

            def open_path(self, path):
                return 1

            def write(self, handle, data):
                self.writes.append(data)
                # key on raw third byte (register reads don't use the seq nibble)
                self.pending = responses.get((data[1], data[2], data[3], bytes(data[4:7])),
                                             responses.get((data[1], data[2], data[3]), b''))
                return 0

            def read(self, handle, timeout_ms=250):
                pending, self.pending = self.pending, b''
                return pending

            def close(self, handle):
                pass

            def enumerate_receivers(self):
                return [{'path': b'/dev/receiver0', 'product_id': 0xC52B}]

        devices = power.query_logitech_hidpp_devices(hid=FakeHid())
        self.assertEqual(
            [(d['name'], d['category'], d['percent'], d['charging']) for d in devices],
            [('MX Ergo', 'mouse', 82, True), ('MX Master 3', 'mouse', 64, False)],
        )
        self.assertTrue(all(d['address'].startswith('logi-hidpp-c52b-') for d in devices))

    def test_no_hidapi_or_no_receivers_returns_empty_and_hint_mentions_brew(self):
        self.assertEqual(power.query_logitech_hidpp_devices(libpath=None, hid=None, receivers=[]), [])
        with mock.patch.object(power, '_find_hidapi', return_value=None):
            hint = power.logitech_hidpp_hint()
            self.assertIn('brew install hidapi', hint)
        with mock.patch.object(power, '_find_hidapi', return_value='/opt/homebrew/lib/libhidapi.dylib'):
            self.assertEqual(power.logitech_hidpp_hint(), '')

    def test_dongle_devices_merge_with_bluetooth_devices(self):
        merged = power.merge_devices(
            [{'name': 'ArjPad', 'address': '1C:36:BB:07:A1:79', 'category': 'trackpad', 'percent': 96, 'charging': False}],
            [{'name': 'MX Ergo', 'address': 'logi-hidpp-c52b-0001-1', 'category': 'mouse', 'percent': 82,
              'charging': True, 'detail': 'USB dongle'}],
        )
        self.assertEqual([(d['name'], d['percent']) for d in merged], [('ArjPad', 96), ('MX Ergo', 82)])


class SketchyBarPopupTests(unittest.TestCase):
    def test_popup_registers_battery_so_other_popups_close_it(self):
        with mock.patch.object(popup, 'is_open', return_value=False), \
             mock.patch.object(popup, 'bar') as bar:
            popup.toggle(popup.AGENTS, lambda: None, lambda: None)
        calls = [c.args for c in bar.call_args_list]
        self.assertIn(('--set', 'battery', 'popup.drawing=off'), calls)

    def test_popup_rows_fit_width_and_color_low_peripherals(self):
        snap = {
            'host': {'kind': 'discharging', 'percent': 72, 'minutes': 195},
            'devices': [
                {'name': 'ArjPad', 'category': 'trackpad', 'percent': 96, 'charging': False, 'detail': ''},
                {'name': 'MX Ergo', 'category': 'mouse', 'percent': 15, 'charging': False, 'detail': ''},
                {'name': 'Home Trackpad', 'category': 'trackpad', 'percent': 8, 'charging': False, 'detail': ''},
            ],
        }
        rows = dict((k, (txt, col)) for k, txt, col in battery.popup_rows(snap))
        self.assertIn('72%', rows['title'][0])
        self.assertEqual(rows['dev0'][1], 'FG')
        self.assertEqual(rows['dev1'][1], 'BR_YELLOW')
        self.assertEqual(rows['dev2'][1], 'BR_RED')
        self.assertIsNone(rows['empty'][0])
        for _, (txt, _) in rows.items():
            if txt is not None:
                self.assertLessEqual(len(txt), battery.WIDTH)


if __name__ == '__main__':
    unittest.main()
