#!/usr/bin/env python3
"""patch/reboot_iso/apply_iso.py 的离线单元测试（不需要内核构建/真机）。"""
import importlib.util
import pathlib
import shutil
import tempfile
import unittest

REPO = pathlib.Path(__file__).resolve().parent.parent.parent
MOD_DIR = REPO / "patch" / "sched_ext"
spec = importlib.util.spec_from_file_location(
    "apply_iso", REPO / "patch" / "reboot_iso" / "apply_iso.py")
iso = importlib.util.module_from_spec(spec)
spec.loader.exec_module(iso)

VERSION_C = """\
static int check_version(const struct load_info *info,
			 const char *symname,
			 struct module *mod,
			 const s32 *crc)
{
	const struct modversion_info *versions;
	unsigned int i;

	versions = (void *)info->sechdrs[info->index.versions].sh_addr;
	for (i = 0; i < info->sechdrs[info->index.versions].sh_size / sizeof(*versions); i++)
		if (!strcmp(versions[i].name, symname))
			goto found;

	return 0;
found:
	if (versions[i].crc == *crc)
		return 1;
	pr_debug("Found checksum %X vs module %lX\\n", *crc, versions[i].crc);
	goto bad_version;
bad_version:
	pr_warn("%s: disagrees about version of symbol %s\\n", info->name, symname);
	/*
	 * RMX5010 sched_ext path: the vendor_boot ramdisk ships KO files built
	 * against the stock 17.0.1.200 tree. Their __versions CRCs (including
	 * module_layout and the sched symbols touched by the sched_ext
	 * backport) do not match this tree, so check_modstruct_version() would
	 * reject ufs/iommu/clk/pinctrl in the first stage and the device would
	 * not mount /data. CONFIG_MODULE_FORCE_LOAD=y turns this into a taint
	 * instead of -ENOEXEC; symbol resolution and module code are unchanged.
	 */
	return try_to_force_load(mod, symname) == 0;
}
"""


def make_main_c():
    """足够让 oplusboot_prjname_spoof.patch 两个 hunk 应用的 init/main.c 骨架。"""
    lines = ["/* fake init/main.c */"]
    while len(lines) < 621:
        lines.append("/* pad */")
    lines += [
        "#endif",
        "",
        "/*",
        " * We need to store the untouched command line for future reference.",
        " * We also need to store the touched command line since the parameter",
        " * parsing is performed in place, and we should allow a component to",
        " * add to the command line.",
        " */",
    ]
    while len(lines) < 1005:
        lines.append("/* pad */")
    lines += [
        "\tearly_security_init();",
        "\tsetup_arch(&command_line);",
        "\tsetup_boot_config();",
        "\tsetup_command_line(command_line);",
        "\tsetup_nr_cpu_ids();",
        "\tsetup_per_cpu_areas();",
        "}",
    ]
    return "\n".join(lines) + "\n"


class ApplyIsoTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tree = pathlib.Path(self.tmp.name)
        shutil.copy2(MOD_DIR / "module" / "main.c",
                     self._mk("drivers/oplus/sched_ext/main.c"))
        shutil.copy2(MOD_DIR / "module" / "hmbird_II" / "hmbird_II.c",
                     self._mk("drivers/oplus/sched_ext/hmbird_II/hmbird_II.c"))
        shutil.copy2(MOD_DIR / "core" / "ext.c", self._mk("kernel/sched/ext.c"))
        self._mk("kernel/module/version.c").write_text(VERSION_C, encoding="utf-8")
        self._mk("init/main.c").write_text(make_main_c(), encoding="utf-8")

    def _mk(self, rel):
        p = self.tree / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        return p

    def tearDown(self):
        self.tmp.cleanup()

    def test_none_and_cloud_spoof_toggle(self):
        res = iso.apply(self.tree, "none", False)
        self.assertEqual(res, {"isolation": "none", "cloud_spoof": "absent"})
        res = iso.apply(self.tree, "none", True)
        self.assertEqual(res["cloud_spoof"], "applied")
        text = (self.tree / "init/main.c").read_text()
        self.assertIn("oplusboot_prjname_spoof", text)
        self.assertIn("setup_boot_config();\n\toplusboot_prjname_spoof", text)
        # 再关 cloud spoof 应拒绝已存在的补丁
        with self.assertRaises(iso.IsoError):
            iso.apply(self.tree, "none", False)

    def test_no_hmbird_init(self):
        iso.apply(self.tree, "no-hmbird-init", True)
        text = (self.tree / "drivers/oplus/sched_ext/main.c").read_text()
        self.assertIn("reboot isolation no-hmbird-init", text)
        self.assertIn("if (hmbird_iso_no_init)", text)
        # 二次应用应报错而不是静默重复
        with self.assertRaises(iso.IsoError):
            iso.apply(self.tree, "no-hmbird-init", True)

    def test_no_shadow_tick(self):
        iso.apply(self.tree, "no-shadow-tick", False)
        text = (self.tree / "drivers/oplus/sched_ext/hmbird_II/hmbird_II.c").read_text()
        self.assertIn("reboot isolation no-shadow-tick", text)
        self.assertIn("if (!hmbird_iso_no_shadow_tick)", text)
        self.assertIn("register_trace_android_vh_task_should_scx", text)

    def test_no_hmbird_hooks(self):
        iso.apply(self.tree, "no-hmbird-hooks", False)
        text = (self.tree / "drivers/oplus/sched_ext/hmbird_II/hmbird_II.c").read_text()
        self.assertIn("reboot isolation no-hmbird-hooks", text)
        self.assertIn("if (!hmbird_iso_no_hooks)", text)
        self.assertIn("hmbird_freq_qos_request_init();", text)

    def test_guard_scx_hooks(self):
        iso.apply(self.tree, "guard-scx-hooks", False)
        text = (self.tree / "kernel/sched/ext.c").read_text()
        self.assertEqual(text.count("reboot isolation guard-scx-hooks"), 3)
        self.assertIn("if (!scx_enabled())\n\t\treturn NOTIFY_OK;", text)
        self.assertIn("if (scx_enabled())\n\t\thandle_hotplug(rq, true);", text)
        self.assertIn("if (scx_enabled())\n\t\thandle_hotplug(rq, false);", text)

    def test_ignore_crc_no_taint(self):
        iso.apply(self.tree, "ignore-crc-no-taint", False)
        text = (self.tree / "kernel/module/version.c").read_text()
        self.assertIn("reboot isolation ignore-crc-no-taint", text)
        self.assertIn("\treturn true;\n", text)
        self.assertNotIn("try_to_force_load(mod, symname)", text)

    def test_unknown_mode_rejected(self):
        with self.assertRaises(iso.IsoError):
            iso.apply(self.tree, "bogus", False)


if __name__ == "__main__":
    unittest.main()
