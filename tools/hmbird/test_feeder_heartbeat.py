#!/usr/bin/env python3
"""feeder 客户端心跳协议与场景解析的离线约束测试。"""
import pathlib
import subprocess
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
FEEDER = HERE / "feeder" / "feeder.sh"
HEARTBEAT = HERE / "feeder" / "HmHeartbeat.java"
CLIENT = HERE / "feeder" / "HmClient.java"
VERIFY = HERE.parent / "flash" / "acceptance" / "VERIFY_D.md"
ARCHIVE = HERE.parent / "flash" / "acceptance" / "ARCHIVE_D.md"

FIXTURE = """\
               bpf_status     open_ret    load_ret    attach_ret  detach_ret  destory_ret
hmbird_II      4 (detach)     1           1           1           1           0
multimedia     2 (load)       1           1           0           0           0
CameraScene    2 (load)       1           1           0           0           0
"""


def awk_expr(func):
    text = FEEDER.read_text(encoding="utf-8")
    start = text.index(func + "() {")
    body = text[start:text.index("}\n", start)]
    marker = "awk '"
    return body.split(marker, 1)[1].split("'", 1)[0]


class HeartbeatProtocolTests(unittest.TestCase):
    def test_java_protocol_constants(self):
        hb = HEARTBEAT.read_text(encoding="utf-8")
        self.assertIn("TRANSACT_NOTIFY_INFO_SYNC = 3", hb)
        self.assertIn("TYPE_HMBIRD_SCENE_HEARTBEAT = 9", hb)
        self.assertIn("writeInterfaceToken", hb)
        self.assertIn("data.writeInt(TYPE_HMBIRD_SCENE_HEARTBEAT)", hb)
        self.assertIn("writeString", hb)
        self.assertIn("count_ok", hb)
        self.assertIn("last_ok_epoch", hb)
        client = CLIENT.read_text(encoding="utf-8")
        self.assertIn('a[3].equals("-")', client)

    def test_feeder_script_uses_heartbeat_and_reports_rollback(self):
        script = FEEDER.read_text(encoding="utf-8")
        for needle in (
            "HmHeartbeat",
            "HMBIRD_SCENE_HEARTBEAT",
            "count_ok",
            "last_ok_epoch",
            "bpf_status",
            "detach_ret",
            "scene.attached",
            "exit 前场景已不在 attach",
        ):
            self.assertIn(needle, script)

    def test_attach_starts_heartbeat_before_type1(self):
        script = FEEDER.read_text(encoding="utf-8")
        body = script[script.index("do_attach() {"):script.index("\ndo_watch()", script.index("do_attach() {"))]
        hb_start = body.index('HmHeartbeat \\')
        feed = body.index('do_feed "$xml"')
        stop = body.index("stop_heartbeat", feed)
        self.assertLess(hb_start, feed, "attach 必须先启动 HmHeartbeat 再发 type=1")
        self.assertLess(feed, stop, "type=1 失败后要停掉已启动的后台心跳")
        self.assertIn('rc=$?', body[feed:stop])

    def test_scene_detach_and_bpf_awk(self):
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as f:
            f.write(FIXTURE)
            path = f.name
        try:
            detach = subprocess.check_output(
                ["awk", awk_expr("scene_detach_ret"), path], text=True).strip()
            bpf = subprocess.check_output(
                ["awk", awk_expr("scene_bpf_status"), path], text=True).strip()
            attach = subprocess.check_output(
                ["awk", awk_expr("scene_attach_ret"), path], text=True).strip()
        finally:
            pathlib.Path(path).unlink()
        self.assertEqual(detach, "1")
        self.assertEqual(bpf, "4 (detach)")
        self.assertEqual(attach, "1")

    def test_docs_describe_heartbeat_and_clean_exit(self):
        verify = VERIFY.read_text(encoding="utf-8")
        archive = ARCHIVE.read_text(encoding="utf-8")
        for needle in ("HMBIRD_SCENE_HEARTBEAT", "count_ok", "last_ok",
                       "bpf_status", "detach_ret", "scene.attached",
                       "manager_hb_stat", "feed_count", "idle-kick", "E9"):
            self.assertIn(needle, verify)
        self.assertIn("HMBIRD_SCENE_HEARTBEAT", archive)
        self.assertIn("idle-kick", archive)
        self.assertIn("0.3-r0", archive)


if __name__ == "__main__":
    unittest.main()
