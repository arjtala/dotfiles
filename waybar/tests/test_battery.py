import importlib.util
from pathlib import Path
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / '.config/waybar/scripts'


def load_module(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f'{name}.py')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


battery = load_module('battery')


class WaybarBatteryTests(unittest.TestCase):
    def test_desktop_always_shows_constant_ac(self):
        out = battery.bar_output({'host': {'kind': 'ac', 'percent': None, 'minutes': None}, 'devices': []})
        self.assertEqual(out['text'], '\uf1e6  AC')
        self.assertEqual(out['class'], 'ac')
        self.assertIn('Always on AC', out['tooltip'])

    def test_laptop_charging_and_discharging_outputs(self):
        chg = battery.bar_output({
            'host': {'kind': 'charging', 'percent': 64, 'minutes': 45},
            'devices': [{'name': 'MX Master 3S', 'category': 'mouse', 'percent': 82, 'charging': False}],
        })
        self.assertEqual(chg['text'], '\uf0e7  64% · 45m')
        self.assertEqual(chg['class'], 'charging')
        self.assertIn('MX Master 3S  82%', chg['tooltip'])

        low = battery.bar_output({'host': {'kind': 'discharging', 'percent': 11, 'minutes': 22}, 'devices': []})
        self.assertEqual(low['text'], '\uf243  11% · 22m')
        self.assertEqual(low['class'], 'critical')


if __name__ == '__main__':
    unittest.main()
