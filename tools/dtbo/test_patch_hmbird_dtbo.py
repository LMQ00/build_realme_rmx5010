#!/usr/bin/env python3
"""patch_hmbird_dtbo.py 的尾部保留逻辑单测（不需要 dtc）。"""
import importlib.util
import pathlib
import unittest

HERE = pathlib.Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("patch_hmbird_dtbo", HERE / "patch_hmbird_dtbo.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


class TailTests(unittest.TestCase):
    def make_input(self):
        # total_size=0x40；0x40..0x100 全零；0x100 起放 AVB0 尾部；后面再补零到 0x200。
        data = bytearray(0x200)
        data[0:4] = b"\xd7\xb7\xab\x1e"
        data[0x100:0x104] = b"AVB0"
        data[0x104:0x110] = bytes(range(12))
        return bytes(data)

    def test_preserves_tail_at_absolute_offset(self):
        data = self.make_input()
        image, off = mod.append_tail(bytearray(b"X" * 0x50), data, 0x40, 0x200)
        self.assertEqual(off, 0x100)
        self.assertEqual(len(image), 0x200)
        self.assertEqual(image[:0x50], b"X" * 0x50)
        self.assertEqual(image[0x50:0x100], b"\x00" * 0xB0)
        self.assertEqual(image[0x100:0x110], data[0x100:0x110])

    def test_rejects_pad_before_tail(self):
        with self.assertRaises(SystemExit):
            mod.append_tail(bytearray(b"X" * 0x50), self.make_input(), 0x40, 0x80)

    def test_rejects_payload_growth_into_tail(self):
        with self.assertRaises(SystemExit):
            mod.append_tail(bytearray(b"X" * 0x120), self.make_input(), 0x40, 0x200)

    def test_no_pad_keeps_exact_size(self):
        image, off = mod.append_tail(bytearray(b"X" * 0x50), self.make_input(), 0x40, 0)
        self.assertIsNone(off)
        self.assertEqual(len(image), 0x50)


if __name__ == "__main__":
    unittest.main()
