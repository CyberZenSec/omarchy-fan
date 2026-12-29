#!/usr/bin/env python3
"""Offline unit tests for omarchy-fan multi-fan and thermal discovery."""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import telemetry  # noqa: E402


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


class TestMultiFanDiscovery(unittest.TestCase):
    def test_dual_and_trifan_ec_laptop_shows_all_fans_even_at_zero_rpm(self):
        with tempfile.TemporaryDirectory() as tmp:
            sys_root = Path(tmp) / "sys"
            hw0 = sys_root / "class" / "hwmon" / "hwmon0"
            write_text(hw0 / "name", "asus-nb-wmi\n")
            write_text(hw0 / "fan1_label", "cpu_fan\n")
            write_text(hw0 / "fan1_input", "0\n")
            write_text(hw0 / "fan2_label", "gpu_fan\n")
            write_text(hw0 / "fan2_input", "0\n")
            write_text(hw0 / "fan3_label", "mid_fan\n")
            write_text(hw0 / "fan3_input", "0\n")

            hw_dir, adapter, is_ec, fans, _temps = telemetry.discover_fans_and_board_temps(
                sys_root=str(sys_root)
            )
            self.assertEqual(hw_dir, str(hw0))
            self.assertEqual(adapter, "asus-nb-wmi")
            self.assertTrue(is_ec)
            self.assertEqual(len(fans), 3)
            for f in fans:
                self.assertFalse(f["is_superio"])
                self.assertFalse(f["is_gpu"])
                self.assertEqual(f["adapter_fans"], 3)

    def test_macsmc_hwmon_dual_fan_labels_and_ec_detection(self):
        with tempfile.TemporaryDirectory() as tmp:
            sys_root = Path(tmp) / "sys"
            hw0 = sys_root / "class" / "hwmon" / "hwmon0"
            write_text(hw0 / "name", "macsmc_hwmon\n")
            write_text(hw0 / "fan1_label", "Left side\n")
            write_text(hw0 / "fan1_input", "2100\n")
            write_text(hw0 / "fan2_label", "Right side\n")
            write_text(hw0 / "fan2_input", "1950\n")

            _hw_dir, adapter, is_ec, fans, _temps = telemetry.discover_fans_and_board_temps(
                sys_root=str(sys_root)
            )
            self.assertEqual(adapter, "macsmc_hwmon")
            self.assertTrue(is_ec)
            self.assertEqual([f["label"] for f in fans], ["Left side", "Right side"])
            self.assertEqual([f["rpm"] for f in fans], [2100, 1950])

    def test_superio_plus_dual_gpu_stable_order_across_spin_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            sys_root = Path(tmp) / "sys"
            # hwmon1: SuperIO motherboard with 4 headers (2 spinning, 2 unconnected)
            hw1 = sys_root / "class" / "hwmon" / "hwmon1"
            write_text(hw1 / "name", "nct6798\n")
            write_text(hw1 / "fan1_input", "1400\n")
            write_text(hw1 / "fan2_input", "950\n")
            write_text(hw1 / "fan3_input", "0\n")
            write_text(hw1 / "fan4_input", "0\n")

            # hwmon2 & hwmon3: two GPUs whose spin states flip between discover and stream
            hw2 = sys_root / "class" / "hwmon" / "hwmon2"
            write_text(hw2 / "name", "amdgpu\n")
            write_text(hw2 / "fan1_input", "0\n")

            hw3 = sys_root / "class" / "hwmon" / "hwmon3"
            write_text(hw3 / "name", "amdgpu\n")
            write_text(hw3 / "fan1_input", "1800\n")

            hw_dir_1, _ad1, _ec1, fans_1, _ = telemetry.discover_fans_and_board_temps(
                sys_root=str(sys_root)
            )
            # Flip GPU spin states so hwmon2 spins and hwmon3 stops
            write_text(hw2 / "fan1_input", "2200\n")
            write_text(hw3 / "fan1_input", "0\n")

            hw_dir_2, _ad2, _ec2, fans_2, _ = telemetry.discover_fans_and_board_temps(
                hint_dir=hw_dir_1, sys_root=str(sys_root)
            )

            self.assertEqual(hw_dir_1, str(hw1))
            self.assertEqual(hw_dir_2, str(hw1))
            # Exact same path order guaranteed!
            self.assertEqual([f["path"] for f in fans_1], [f["path"] for f in fans_2])
            self.assertEqual(len(fans_1), 6)
            # SuperIO flags set on motherboard fans, multi_adapters set on dual GPUs
            self.assertTrue(all(f["is_superio"] for f in fans_1[:4]))
            self.assertTrue(all(f["is_gpu"] and f["multi_adapters"] for f in fans_1[4:]))
            self.assertEqual([f["adapter_index"] for f in fans_1[4:]], [1, 2])


if __name__ == "__main__":
    unittest.main()
