#!/usr/bin/env python3
"""feeder.sh 的 scene_stat 解析测试（防止把 load_ret 当成 attach_ret）。"""
import pathlib
import re
import subprocess
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
FEEDER = HERE / "feeder" / "feeder.sh"
VERIFY = HERE.parent / "flash" / "acceptance" / "VERIFY_D.md"

# 17.0 scene_stat：bpf_status 含空格（"2 (load)"），所以 attach_ret 不是第 5 列。
FIXTURE = """\
               bpf_status     open_ret    load_ret    attach_ret  detach_ret  destory_ret
hmbird_II      2 (load)       1           1           0           0           0
multimedia     2 (load)       1           1           0           0           0
CameraScene    2 (load)       1           1           1           0           0
"""


def scene_attach_ret_expr():
    text = FEEDER.read_text(encoding="utf-8")
    m = re.search(r"scene_attach_ret\(\) \{.*?awk '([^']+)'", text, re.S)
    if not m:
        raise AssertionError("feeder.sh 里找不到 scene_attach_ret 的 awk")
    return m.group(1)


class SceneStatParseTests(unittest.TestCase):
    def test_attach_is_third_from_end(self):
        expr = scene_attach_ret_expr()
        self.assertIn("NF", expr)
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as f:
            f.write(FIXTURE)
            path = f.name
        try:
            out = subprocess.check_output(["awk", expr, path], text=True)
        finally:
            pathlib.Path(path).unlink()
        # 只取 hmbird_II 行：fixture 里是 0；CameraScene 的 1 不应被取到。
        self.assertEqual(out.strip(), "0")

    def test_verify_doc_uses_same_expression(self):
        text = VERIFY.read_text(encoding="utf-8")
        self.assertIn("print $(NF-2)", text)
        self.assertNotIn("print $5}", text)


if __name__ == "__main__":
    unittest.main()
