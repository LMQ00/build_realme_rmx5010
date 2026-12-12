#!/usr/bin/env python3
"""patch_hmbird_dtbo.py 的尾部保留逻辑单测（不需要 dtc）。"""
import importlib.util
import pathlib
import struct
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

    def make_avb_image(self, voff=0x200, auth=0, new_total=0x1F0):
        image = bytearray(0x400)
        # vbmeta header at voff: AVB0 + auth_block_size + desc_offset/size
        image[voff:voff + 4] = b"AVB0"
        struct.pack_into(">Q", image, voff + 12, auth)
        desc_off = 0
        struct.pack_into(">Q", image, voff + 96, desc_off)
        desc = voff + 256 + auth + desc_off
        following = 168
        struct.pack_into(">QQ", image, desc, 2, following)
        struct.pack_into(">Q", image, desc + 16, 0)
        image[desc + 24:desc + 30] = b"sha256"
        struct.pack_into(">IIII", image, desc + 56, 4, 4, 32, 0)
        name_off = desc + 132
        image[name_off:name_off + 4] = b"dtbo"
        salt_off = name_off + 4
        image[salt_off:salt_off + 4] = b"salt"
        struct.pack_into(">Q", image, voff + 104, 16 + following)
        # footer at end
        foot = len(image) - 64
        image[foot:foot + 4] = b"AVBf"
        struct.pack_into(">II", image, foot + 4, 1, 0)
        struct.pack_into(">Q", image, foot + 12, 0)      # original_image_size
        struct.pack_into(">Q", image, foot + 20, voff)
        struct.pack_into(">Q", image, foot + 28, 256 + 16 + following)
        return image, desc, name_off, salt_off

    def test_avb_updates_size_and_digest(self):
        image, desc, name_off, salt_off = self.make_avb_image()
        new_total = 0x1F0
        foot_ok, desc_ok = mod.update_avb(image, new_total)
        self.assertTrue(foot_ok)
        self.assertTrue(desc_ok)
        self.assertEqual(struct.unpack_from(">Q", image, len(image) - 64 + 12)[0], new_total)
        self.assertEqual(struct.unpack_from(">Q", image, desc + 16)[0], new_total)
        digest = image[salt_off + 4:salt_off + 4 + 32]
        import hashlib
        self.assertEqual(digest, hashlib.sha256(b"salt" + bytes(image[:new_total])).digest())

    def test_no_avb_footer_is_noop(self):
        image = bytearray(b"\x00" * 0x200)
        self.assertEqual(mod.update_avb(image, 0x100), (False, False))


if __name__ == "__main__":
    unittest.main()
