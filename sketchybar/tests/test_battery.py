import importlib.util
import json
import os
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


def long_answer(*data):
    """A 20-byte HID++ long report (0x11) as hex: DATA, zero-padded."""
    return bytes([0x11, *data]).ljust(20, b'\x00').hex()


# Frames captured from a Unifying receiver (046d:c52b) with an MX Ergo (wpid 406f,
# a trackball) paired in slot 1: requests (hex) -> the receiver's answers (hex).
# HID++ 2.0 requests are listed with software ID 0xA; FakeReceiver answers any.
MX_ERGO_REGISTERS = {
    '10ff83b5200000': ['11ff83b5200708406f0403080700000000000000'],  # pairing info
    '10ff83b5300000': ['11ff83b5301a2b3c4d1e00000001000000000000'],  # extended: serial (anonymized) 1a2b3c4d
    '10ff83b5400000': ['11ff83b540074d58204572676f00000000000000'],  # name 'MX Ergo'
}
MX_ERGO_AWAKE = {
    '1001001a00005a': ['1101001a04055a00000000000000000000000000'],  # ping: HID++ 4.5
    '1001000a100000': ['1101000a08000100000000000000000000000000'],  # GetFeature(0x1000): index 8
    '1001080a000000': ['1101080a32140000000000000000000000000000'],  # 50 %, next 20 %, discharging
}
MX_ERGO_CHARGING = {
    '1001080a000000': ['1101080a00000100000000000000000000000000'],  # level 0 (unknown), recharging
    '1001000a100400': [long_answer(0x01, 0x00, 0x0A, 0)],             # no 0x1004 either
}
ASLEEP_PING = '10018f001a0900'           # receiver: error 0x09, device unreachable
EMPTY_SLOT = '10ff8f83b50300'            # receiver: error 0x03 for an empty slot's register
CONNECT_NOTIFICATION = '10014104a86f40'  # receiver: slot 1 linked (sent as the device wakes)
MX_ERGO_KEY = '406f-1a2b3c4d'
# Slot 2, synthetic: an MX Master 3 (wpid 4082, a mouse) with UnifiedBattery 0x1004 at index 6
MX_MASTER_SLOT_2 = {
    '10ff83b5210000': [long_answer(0xFF, 0x83, 0xB5, 0x21, 0x08, 0x08, 0x40, 0x82, 0x04, 0x02, 0x02)],
    '10ff83b5310000': [long_answer(0xFF, 0x83, 0xB5, 0x31, 0x12, 0x34, 0x56, 0x78)],
    '10ff83b5410000': [long_answer(0xFF, 0x83, 0xB5, 0x41, 11, *b'MX Master 3')],
    '1002001a00005a': [long_answer(0x02, 0x00, 0x1A, 4, 5, 0x5A)],
    '1002000a100000': [long_answer(0x02, 0x00, 0x0A, 0)],             # no 0x1000
    '1002000a100400': [long_answer(0x02, 0x00, 0x0A, 6)],             # 0x1004 at index 6
    '1002061a000000': [long_answer(0x02, 0x06, 0x1A, 64, 0x04, 1, 1)],  # 64 %, charging
}


def empty_slots(first):
    """Answers for the Unifying pairing register of slots FIRST..6: all empty."""
    return {f'10ff83b5{0x20 + slot - 1:02x}0000': [EMPTY_SLOT] for slot in range(first, 7)}


def asleep(slot=1):
    return {f'10{slot:02x}001a00005a': [CONNECT_NOTIFICATION, ASLEEP_PING]}


class FakeReceiver:
    """A scripted receiver: each request queues its answers as Input reports. HID++ 2.0
    answers take the request's software ID, as a real device's do."""

    def __init__(self, answers, product_id=0xC52B):
        self.answers, self.product_id = answers, product_id
        self.writes, self.queue, self.closed = [], [], False

    def enumerate_receivers(self):
        return [{'device': 'receiver', 'product_id': self.product_id}]

    def open(self, device):
        return 0

    def drain(self, device):
        self.queue.clear()

    def write(self, device, frame):
        frame = bytes(frame)
        self.writes.append(frame)
        swid = frame[3] & 0x0F
        key = frame if frame[1] == 0xFF else frame[:3] + bytes([(frame[3] & 0xF0) | 0x0A]) + frame[4:]
        for answer in self.answers.get(key.hex(), []):
            data = bytearray.fromhex(answer)
            if frame[1] != 0xFF and data[2] == frame[2]:
                data[3] = (data[3] & 0xF0) | swid
            elif frame[1] != 0xFF and data[2] in (0x8F, 0xFF) and data[3] == frame[2]:
                data[4] = (data[4] & 0xF0) | swid
            self.queue.append(bytes(data))
        return 0

    def read(self, device, timeout_ms):
        return self.queue.pop(0) if self.queue else b''

    def close(self, device):
        self.closed = True


class LateFakeReceiver(FakeReceiver):
    """Also delivers every answer a second time, late: after the next request's write,
    ahead of that request's own answer, as a slow device or another process would."""

    def write(self, device, frame):
        late, self.queue = getattr(self, 'previous', []), []
        rc = super().write(device, frame)
        self.previous = list(self.queue)
        self.queue[:0] = late
        return rc


class LogitechHidppTests(unittest.TestCase):
    """HID++ framing and the USB-receiver battery query, against frames from real hardware."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cache = Path(tmp.name) / 'sketchybar' / 'logitech-batteries.json'
        timeout = mock.patch.object(power, 'HIDPP_TIMEOUT_MS', 30)  # unanswered requests give up fast
        timeout.start()
        self.addCleanup(timeout.stop)

    def query(self, answers, now=10_000.0, receiver_class=FakeReceiver, **kwargs):
        self.receiver = receiver_class(answers)
        return power.query_logitech_hidpp_devices(backend=self.receiver, cache_path=self.cache, now=now, **kwargs)

    def rows(self, devices):
        return [(d['name'], d['percent'], d['charging'], d['detail']) for d in devices]

    def write_cache(self, entries):
        self.cache.parent.mkdir(parents=True, exist_ok=True)
        self.cache.write_text(json.dumps(entries))

    def test_parses_answers_errors_and_skips_notifications(self):
        ping = power.hidpp_short(0x01, 0x00, 0x1, 0x0A, b'\x00\x00\x5a')
        self.assertEqual(ping, bytes.fromhex('1001001a00005a'))
        ok = power.parse_hidpp_frame(bytes.fromhex(MX_ERGO_AWAKE['1001080a000000'][0]))
        self.assertEqual((ok['dev'], ok['feat'], ok['func'], ok['swid'], ok['error']), (1, 8, 0, 0x0A, False))
        self.assertEqual(ok['params'][:3], bytes([50, 20, 0]))
        asleep_answer = power.parse_hidpp_frame(bytes.fromhex(ASLEEP_PING))
        self.assertEqual((asleep_answer['error'], asleep_answer['feat'], asleep_answer['address'],
                          asleep_answer['code']), (True, 0x00, 0x1A, 0x09))
        self.assertTrue(power.hidpp_answers(asleep_answer, ping))
        self.assertFalse(power.hidpp_answers(power.parse_hidpp_frame(bytes.fromhex(CONNECT_NOTIFICATION)), ping))
        # the same answer under another software ID belongs to another request
        self.assertFalse(power.hidpp_answers(asleep_answer, power.hidpp_short(0x01, 0x00, 0x1, 0x0B, b'\x00\x00\x5a')))
        device_error = power.parse_hidpp_frame(bytes.fromhex(long_answer(0x01, 0xFF, 0x08, 0x0A, 0x05)))
        self.assertEqual((device_error['error'], device_error['feat'], device_error['code']), (True, 0x08, 0x05))
        empty = power.parse_hidpp_frame(bytes.fromhex(EMPTY_SLOT))
        self.assertTrue(power.hidpp_answers(empty, power.hidpp10_register_read(0xB5, [0x21, 0])))
        # a register answer for another sub-register (e.g. another process's read) is not ours
        name = power.parse_hidpp_frame(bytes.fromhex(MX_ERGO_REGISTERS['10ff83b5400000'][0]))
        self.assertFalse(power.hidpp_answers(name, power.hidpp10_register_read(0xB5, [0x20, 0])))
        self.assertIsNone(power.parse_hidpp_frame(b''))
        self.assertIsNone(power.parse_hidpp_frame(bytes([0x20] * 15)))

    def test_software_ids_rotate_over_2_to_15(self):
        ids = [power.next_sw_id() for _ in range(28)]
        self.assertEqual(set(ids), set(range(2, 16)))
        self.assertTrue(all(a != b for a, b in zip(ids, ids[1:])))

    def test_battery_decoders(self):
        self.assertEqual(power.battery_status_reading(bytes([50, 20, 0])), (50, False))
        self.assertEqual(power.battery_status_reading(bytes([90, 50, 2])), (90, True))
        self.assertEqual(power.battery_status_reading(bytes([0, 0, 1])), (None, True))
        self.assertIsNone(power.battery_status_reading(bytes([0, 0, 0])))
        self.assertEqual(power.unified_battery_reading(bytes([64, 4, 0, 0])), (64, False))
        self.assertEqual(power.unified_battery_reading(bytes([0, 2, 1, 1])), (20, True))  # coarse level only
        self.assertIsNone(power.unified_battery_reading(bytes([0, 0, 0, 0])))

    def test_reads_live_batteries_and_caches_them(self):
        devices = self.query({**MX_ERGO_REGISTERS, **MX_ERGO_AWAKE, **MX_MASTER_SLOT_2, **empty_slots(3)},
                             now=1000.0)
        self.assertEqual(
            [(d['name'], d['category'], d['percent'], d['charging'], d['detail']) for d in devices],
            [('MX Ergo', 'mouse', 50, False, 'USB dongle'), ('MX Master 3', 'mouse', 64, True, 'USB dongle')],
        )
        saved = json.loads(self.cache.read_text())
        self.assertEqual(saved[MX_ERGO_KEY], {'name': 'MX Ergo', 'category': 'mouse', 'receiver': 0xC52B,
                                              'at': 1000.0, 'charging': False, 'percent': 50})
        self.assertIn('4082-12345678', saved)
        self.assertEqual(saved['_checked_at'], 1000.0)
        # every request is a whole 7-byte report, report ID first: without it the receiver stalls
        self.assertTrue(all(len(w) == 7 and w[0] == 0x10 for w in self.receiver.writes))
        self.assertTrue(self.receiver.closed)

    def test_late_answers_are_not_taken_for_the_next_request(self):
        # without rotating software IDs, the late GetFeature(0x1000) answer (index 8) would
        # pass for GetFeature(0x1004)'s, and 0x1000 GetBatteryCapability would be read as a level
        devices = self.query({**MX_ERGO_REGISTERS, **MX_ERGO_AWAKE, **MX_MASTER_SLOT_2, **empty_slots(3)},
                             receiver_class=LateFakeReceiver)
        self.assertEqual([(d['name'], d['percent'], d['charging']) for d in devices],
                         [('MX Ergo', 50, False), ('MX Master 3', 64, True)])

    def test_asleep_device_shows_its_cached_reading(self):
        answers = {**MX_ERGO_REGISTERS, **empty_slots(2), **asleep()}
        self.assertEqual(self.query(answers), [])  # never read: nothing to show
        self.write_cache({MX_ERGO_KEY: {'name': 'MX Ergo', 'percent': 50, 'charging': False,
                                        'at': 10_000.0 - 2 * 3600}})
        self.assertEqual(self.rows(self.query(answers)), [('MX Ergo', 50, False, '2h ago')])

    def test_charging_then_asleep_shows_the_bolt_not_the_old_level(self):
        self.write_cache({MX_ERGO_KEY: {'name': 'MX Ergo', 'percent': 10, 'charging': False, 'at': 1.0}})
        charging = self.query({**MX_ERGO_REGISTERS, **MX_ERGO_AWAKE, **MX_ERGO_CHARGING, **empty_slots(2)},
                              now=5000.0)
        self.assertEqual(self.rows(charging), [('MX Ergo', None, True, 'USB dongle')])
        entry = json.loads(self.cache.read_text())[MX_ERGO_KEY]
        self.assertEqual((entry['percent'], entry['charging'], entry['at']), (10, True, 5000.0))  # level kept
        later = self.query({**MX_ERGO_REGISTERS, **empty_slots(2), **asleep()}, now=5000.0 + 3 * 3600)
        self.assertEqual(self.rows(later), [('MX Ergo', None, True, '3h ago')])
        merged = power.merge_devices(later)
        self.assertEqual(battery.device_row_text(merged[0]).rstrip()[-1], power.BOLT_ICON)

    def test_one_lost_register_answer_keeps_the_other_devices(self):
        answers = {**MX_ERGO_REGISTERS, **MX_ERGO_AWAKE, **MX_MASTER_SLOT_2, **empty_slots(3)}
        del answers['10ff83b5230000']  # slot 4's pairing read goes unanswered
        self.assertEqual([d['name'] for d in self.query(answers)], ['MX Ergo', 'MX Master 3'])

    def test_lost_serial_keeps_the_cached_reading(self):
        self.write_cache({MX_ERGO_KEY: {'name': 'MX Ergo', 'percent': 50, 'charging': False,
                                        'at': 10_000.0 - 600}})
        answers = {**MX_ERGO_REGISTERS, **empty_slots(2), **asleep()}
        answers['10ff83b5300000'] = [EMPTY_SLOT]  # the serial register read fails
        self.assertEqual(self.rows(self.query(answers)), [('MX Ergo', 50, False, '10m ago')])

    def test_wedged_receiver_falls_back_to_cached_readings(self):
        self.assertEqual(self.query({}), [])
        self.assertEqual(len(self.receiver.writes), 1)  # gave up after the first unanswered read
        self.assertTrue(self.receiver.closed)
        self.write_cache({MX_ERGO_KEY: {'name': 'MX Ergo', 'category': 'mouse', 'receiver': 0xC52B,
                                        'percent': 50, 'charging': False, 'at': 10_000.0 - 600}})
        self.assertEqual(self.rows(self.query({})), [('MX Ergo', 50, False, '10m ago')])

    def test_busy_receiver_lock(self):
        self.write_cache({MX_ERGO_KEY: {'name': 'MX Ergo', 'category': 'mouse', 'receiver': 0xC52B,
                                        'percent': 50, 'charging': False, 'at': 10_000.0 - 600}})
        answers = {**MX_ERGO_REGISTERS, **MX_ERGO_AWAKE, **empty_slots(2)}
        with power._logi_lock(self.cache, 0) as held:
            self.assertTrue(held)
            self.assertEqual(self.query(answers, wait=0), [])  # the routine refresh just skips
            self.assertEqual(self.rows(self.query(answers, wait=0.1)), [('MX Ergo', 50, False, '10m ago')])
            self.assertEqual(self.receiver.writes, [])  # neither touched the receiver
        self.assertEqual(self.rows(self.query(answers)), [('MX Ergo', 50, False, 'USB dongle')])

    def test_refresh_is_throttled_by_the_last_attempt(self):
        self.query({**MX_ERGO_REGISTERS, **empty_slots(2), **asleep()}, now=1000.0)  # asleep: nothing read
        with mock.patch.object(power, 'query_logitech_hidpp_devices') as query:
            power.refresh_logitech_cache(cache_path=self.cache, now=1000.0 + 60)
            query.assert_not_called()
            power.refresh_logitech_cache(cache_path=self.cache, now=1000.0 + power.LOGI_REFRESH_SECONDS + 1)
            query.assert_called_once_with(cache_path=self.cache, now=1000.0 + power.LOGI_REFRESH_SECONDS + 1,
                                          wait=0)

    def test_bolt_pairing_registers(self):
        registers = {
            (0x51, 0): bytes([0x51, 0x02, 0x82, 0x40, 0x12, 0x34, 0x56, 0x78]),
            (0x61, 1): bytes([0x61, 0x01, 11]) + b'MX Master 3',
        }
        self.assertEqual(power.receiver_pairings(lambda sub, param: registers.get((sub, param)), 0xC548),
                         [{'slot': 1, 'wpid': 0x4082, 'kind': 2, 'serial': '12345678', 'name': 'MX Master 3'}])

    def test_iokit_write_sends_the_report_id_byte(self):
        class FakeIOKit:
            def __init__(self):
                self.calls = []

            def IOHIDDeviceSetReport(self, *args):
                self.calls.append(args)
                return 0

        hid = object.__new__(power._LogiIOKit)
        hid.iokit = FakeIOKit()
        request = power.hidpp_short(1, 0x00, 0x1, 0x0A, b'\x00\x00\x5a')
        self.assertEqual(hid.write('device', request), 0)
        self.assertEqual(hid.iokit.calls, [('device', 1, 0x10, request, 7)])

    def test_no_backend_or_no_receivers_returns_empty(self):
        self.assertEqual(power.query_logitech_hidpp_devices(backend=object(), receivers=[]), [])

    def test_dongle_devices_merge_with_bluetooth_devices(self):
        merged = power.merge_devices(
            [{'name': 'ArjPad', 'address': '1C:36:BB:07:A1:79', 'category': 'trackpad', 'percent': 96, 'charging': False}],
            [{'name': 'MX Ergo', 'address': f'logi-hidpp-{MX_ERGO_KEY}', 'category': 'mouse', 'percent': 82,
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

    def test_dongle_rows_keep_their_age_within_the_width(self):
        for device in (
            {'name': 'MX Ergo', 'category': 'mouse', 'percent': 100, 'charging': False, 'detail': '12m ago'},
            {'name': 'MX Master 3S', 'category': 'mouse', 'percent': 64, 'charging': False, 'detail': '12h ago'},
            {'name': 'MX Ergo', 'category': 'mouse', 'percent': None, 'charging': True, 'detail': '3h ago'},
        ):
            text = battery.device_row_text(device)
            self.assertLessEqual(len(text), battery.WIDTH)
            self.assertIn(f"({device['detail']})", text)

    def test_update_refreshes_the_dongle_cache_only_while_the_popup_is_closed(self):
        snap = {'host': {'kind': 'ac', 'percent': None, 'minutes': None}, 'devices': []}
        for popup_open, refreshes in ((False, 1), (True, 0)):
            with mock.patch.dict(os.environ, {'SENDER': 'routine'}), \
                 mock.patch.object(battery.p, 'is_open', return_value=popup_open), \
                 mock.patch.object(battery.power, 'collect', return_value=snap), \
                 mock.patch.object(battery, 'render'), \
                 mock.patch.object(battery.power, 'refresh_logitech_cache') as refresh:
                battery.update()
            self.assertEqual(refresh.call_count, refreshes)


if __name__ == '__main__':
    unittest.main()
