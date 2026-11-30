#!/usr/bin/env python3
"""Synthetic BLFT tests, with optional C decompiler checks on Linux."""
import argparse
import importlib.util
import json
import math
import os
from pathlib import Path
import re
import struct
import types
import subprocess
import sys
import tempfile
import unittest
import unittest.mock

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "tools/fp_trace/fp_trace.py"
spec = importlib.util.spec_from_file_location("fp_trace", CLI)
trace = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = trace
spec.loader.exec_module(trace)
ref = trace.fpref


def programs():
    ins, flow = ref.enc_insn, ref.enc_flow
    r = lambda i: ref.enc_src(0, i)
    attr = ref.enc_src(1)
    k = ref.enc_src(2)
    return {
        # IFE skips instruction 3; LOOP repeats instruction 6 twice.
        "flow": b"".join((
            ins(1, dreg=0, s0=k, const=(1, 2, 3, 4), set_cond=1),
            flow(0x42, else_word=16, end_word=20, exec_bits=4),
            ins(3, dreg=1, s0=r(0), s1=r(0)),
            ins(2, dreg=1, s0=r(0), s1=r(0)),
            ins(4, dreg=2, s0=r(1), s1=r(0), s2=r(0)),
            flow(0x43, end_word=32, stop=2),
            ins(3, dreg=2, s0=r(2), s1=r(0)),
            ins(0x17, dreg=3, s0=attr, attr=4, end=1),
        )),
        "nan": ins(0x1D, s0=k, const=(-1, 0, 1, 2)) + ins(1, dreg=1, s0=r(0), end=1),
        "inf": ins(0x1D, s0=k, const=(0, 0, 0, 0), end=1),
        "face": ins(1, dreg=0, attr=14, s0=attr, end=1),
        "wpos": ins(1, dreg=0, attr=0, s0=attr, end=1),
        "killed": ins(0x12, no_dest=1) + ins(1, end=1),
        "break": (flow(0x43, end_word=12, stop=2) + flow(0x40)
                  + ins(1, s0=attr) + ins(0, end=1)),
        "half": ins(1, dfp16=1, s0=k, mask=0x1, const=(1, 2, 3, 4), end=1),
    }


def change_value(data, step, reg, lane, value):
    at = trace.HEADER.size + trace.INV_BYTES + step * trace.STEP_BYTES + 16
    struct.pack_into("<f", data, at + 16 * trace.REGISTERS.index(reg) + 4 * lane, value)


class ReplayTests(unittest.TestCase):
    def setUp(self):
        self.ucode = programs()["flow"]
        self.data = trace.synth(self.ucode, max_steps=10)

    def replay(self, want, ucode=None, **kwargs):
        lines = []
        result = trace.replay(trace.read_trace(self.data), ucode or self.ucode,
                              emit=lines.append, **kwargs)
        self.assertEqual(result, want)
        self.assertEqual(lines[-1], want[0] if want[1] is None else f"{want[0]} at {want[1]}")
        return "\n".join(lines)

    def test_faithful_path(self):
        captured = trace.read_trace(self.data)
        self.assertEqual([(s.index, s.offset) for s in captured.steps],
                         [(0, 0), (1, 32), (2, 48), (4, 80), (5, 96), (6, 112), (6, 112), (7, 128)])
        self.assertEqual(captured.steps[-1].value(2), (5, 14, 27, 44))
        self.assertEqual(captured.steps[-1].value(3), (0.25, 0.5, 0.75, 1))
        self.assertIn("instruction 7 TEX fetched", self.replay(("MATCH", None)))

    def test_corruption_and_hlsl(self):
        change_value(self.data, 3, "r2", 1, -10)
        hlsl = "BL_TRACE(2, 48);\n    r[2] = r[1] * r[0] + r[0];\nBL_TRACE(4, 80);"
        text = self.replay(("DIVERGES", 4), hlsl=hlsl)
        self.assertIn("byte offset 0x50", text)
        self.assertIn("src2 = [1.0, 2.0, 3.0, 4.0]", text)
        self.assertIn("r2.y  reference 10.0  GPU -10.0", text)
        self.assertIn("HLSL block\nr[2] = r[1] * r[0] + r[0];", text)

    def test_corrupted_alias(self):
        change_value(self.data, 0, "h0", 1, -1)
        self.assertIn("h0.y", self.replay(("DIVERGES", 0)))

    def test_flipped_branch(self):
        at = trace.HEADER.size + trace.INV_BYTES + 2 * trace.STEP_BYTES
        struct.pack_into("<II", self.data, at, 3, 64)
        self.assertIn("reference instruction 2", self.replay(("PATH DIFFERS", 2)))

    def test_nan_and_inf(self):
        for name, value in (("nan", "nan"), ("inf", "-inf")):
            with self.subTest(name=name):
                ucode = programs()[name]
                self.data = trace.synth(ucode, max_steps=2)
                text = self.replay(("MATCH", None), ucode)
                self.assertIn(f"r0.x = {value}, reference also produces it = yes", text)
        self.data = trace.synth(self.ucode, max_steps=10)
        change_value(self.data, 0, "r0", 1, math.nan)
        self.assertIn("r0.y = nan, reference also produces it = no", self.replay(("DIVERGES", 0)))

    def test_half_and_float_tolerance(self):
        self.assertTrue(trace.close(1.0, 1.0009765625, half=True))
        self.assertFalse(trace.close(1.0, 1.001953125, half=True))
        self.assertTrue(trace.close(-0.0, 2**-24, half=True))
        self.assertFalse(trace.close(-2**-24, 2**-24, half=True))
        self.assertTrue(trace.close(100.0, 100.00099))
        self.assertFalse(trace.close(100.0, 100.00101))
        self.assertTrue(trace.close(0.0, 1e-6))
        self.assertFalse(trace.close(0.0, 1.01e-6))
        self.assertTrue(trace.close(math.nan, math.nan))
        self.assertFalse(trace.close(math.inf, -math.inf, half=True))

    def test_max_steps_and_headers(self):
        self.data = trace.synth(self.ucode, max_steps=4)
        self.assertTrue(trace.read_trace(self.data).overflow)
        self.assertIn("captured prefix", self.replay(("PREFIX MATCH (trace overflowed)", None)))
        self.assertFalse(trace.read_trace(trace.synth(self.ucode, max_steps=8)).overflow)
        stride = trace.INV_BYTES + 4 * trace.STEP_BYTES
        self.data.extend(self.data[trace.HEADER.size:])
        struct.pack_into("<II", self.data, 16, 3, 2)
        self.assertEqual(trace.read_trace(self.data, invocation=1).invocations, 3)
        self.assertEqual(len(self.data), 64 + 2 * stride)
        with self.assertRaisesRegex(ValueError, "absent"):
            trace.read_trace(self.data, invocation=2)
        for offset, value, error in ((0, 0, "version 2"), (28, 8, "dimensions"),
                                     (64, 5, "invocation header"), (76, 257, "invocation header")):
            damaged = bytearray(self.data)
            struct.pack_into("<I", damaged, offset, value)
            with self.assertRaisesRegex(ValueError, error):
                trace.read_trace(damaged)
        with self.assertRaisesRegex(ValueError, "expected"):
            trace.read_trace(self.data[:-1])

    def test_constants_and_kill(self):
        struct.pack_into("<f", self.data, 64 + trace.CONSTANTS_AT, 77)
        self.assertIn("Constant 0 differs", self.replay(("MATCH", None)))
        for name, expected in (("killed", [0]), ("break", [0, 1, 3])):
            ucode = programs()[name]
            self.data = trace.synth(ucode, max_steps=10)
            self.assertEqual([s.index for s in trace.read_trace(self.data).steps], expected)
            self.replay(("MATCH", None), ucode)

    def test_fetch_uses_gpu_value_and_checks_other_lanes(self):
        ucode = ref.enc_insn(0x17, dreg=30, mask=1, s0=ref.enc_src(1), attr=4, end=1)
        self.data = trace.synth(ucode, max_steps=1)
        change_value(self.data, 0, "r30", 0, 42)
        self.assertIn("fetched", self.replay(("MATCH", None), ucode))
        change_value(self.data, 0, "r30", 1, 42)
        self.assertIn("r30.y", self.replay(("DIVERGES", 0), ucode))

    def test_cli_under_isolation(self):
        with tempfile.TemporaryDirectory() as tmp:
            ucode, capture = Path(tmp) / "p.ucode", Path(tmp) / "p.bin"
            ucode.write_bytes(self.ucode)
            def cli(*args):
                return subprocess.check_output([sys.executable, "-I", str(CLI), *args], text=True)
            cli("synth", str(ucode), str(capture), "--max-steps", "10", "--ctrl", "0x40")
            self.assertTrue(cli("replay", str(capture), str(ucode), "--ctrl", "0x40").endswith("MATCH\n"))
            self.assertIn("r3=(0.25, 0.5, 0.75, 1.0)", cli("dump", str(capture), "--regs", "r3"))

    def test_dump_preserves_writes_of_unchanged_values(self):
        ucode = ref.enc_insn(1, dreg=30, end=1)
        capture = trace.read_trace(trace.synth(ucode, max_steps=1))
        lines = []
        trace.dump(capture, None, ucode, emit=lines.append)
        self.assertIn("r30=(0.0, 0.0, 0.0, 0.0)", lines[-1])
        trace.dump(capture, None, emit=lines.append)
        self.assertNotIn("r30=", lines[-1])

    def test_path_offset_takes_precedence_and_reports_cc(self):
        change_value(self.data, 0, "cc0", 0, -1)
        at = trace.HEADER.size + trace.INV_BYTES + 5 * trace.STEP_BYTES
        struct.pack_into("<I", self.data, at + 4, 128)
        text = self.replay(("PATH DIFFERS", 5))
        self.assertIn("reference instruction 6 at 0x70, GPU instruction 6 at 0x80", text)
        self.assertIn("Last shared CC write at step 0, instruction 0 at 0x0", text)
        self.assertIn("cc0 reference (1.0, 2.0, 3.0, 4.0), GPU (-1.0, 2.0, 3.0, 4.0)", text)

    def test_exit_exports_and_depth(self):
        ins, k = ref.enc_insn, ref.enc_src(2)
        ucode = (ins(0x1D, s0=k, const=(-1, 0, 0, 0))
                 + ins(1, dreg=1, s0=k, const=(1, 2, 3, 4))
                 + ins(1, dreg=3, s0=k, const=(4, 3, 2, 1), end=1))
        self.data = trace.synth(ucode, ctrl=0x42, max_steps=3)
        out = trace.read_trace(self.data).outcome
        self.assertEqual(out.exported, 7)
        self.assertTrue(math.isnan(out.colors[0][0]))
        self.assertEqual(out.colors[2], (4, 3, 2, 1))
        self.assertEqual(out.depth, 1.0)
        self.replay(("MATCH", None), ucode, ctrl=0x42)
        struct.pack_into("<f", self.data, trace.HEADER.size + trace.COLORS_AT + 32, 99)
        text = self.replay(("DIVERGES", 2), ucode, ctrl=0x42)
        self.assertIn("Final export differs, target 2", text)
        killed = trace.read_trace(trace.synth(programs()["killed"], ctrl=0x42, max_steps=0))
        self.assertTrue(killed.outcome.killed)
        self.assertTrue(killed.overflow)
        self.assertEqual(killed.outcome.exported, 0)
        self.assertIsNone(killed.outcome.depth)

    def test_constant_cap_does_not_change_execution(self):
        k = ref.enc_src(2)
        ucode = b"".join(ref.enc_insn(1, s0=k, const=(i,) * 4, end=i == 256)
                         for i in range(257))
        self.data = trace.synth(ucode, ctrl=0x40, max_steps=1)
        capture = trace.read_trace(self.data)
        self.assertEqual(len(capture.constants), 256)
        self.assertEqual(capture.outcome.colors[0], (256.0,) * 4)
        self.assertIn("256 of 257 inline constants",
                      self.replay(("PREFIX MATCH (trace overflowed)", None), ucode, ctrl=0x40))

    def test_rt_selection_and_parity(self):
        ucode = ref.enc_insn(1, s0=ref.enc_src(1), attr=3, end=1)
        def invoke(fog):
            inputs = [(0.5, 0.5, 0.5, 1.0)] + [(0.0,) * 4] * 11
            inputs[3] = fog
            return trace.synth(ucode, ctrl=0x40, max_steps=1, inputs=inputs)

        captures = invoke((0, 0, 0, 1))
        captures.extend(invoke((0.5, 0.2, 1, 1))[trace.HEADER.size:])
        struct.pack_into("<II", captures, 16, 2, 2)
        with tempfile.TemporaryDirectory() as tmp:
            bin_path, ucode_path = Path(tmp) / "p.bin", Path(tmp) / "p.ucode"
            bin_path.write_bytes(captures)
            ucode_path.write_bytes(ucode)
            bin_path.with_suffix(".ctrl").write_text("0x40")
            bin_path.with_suffix(".meta").write_text(json.dumps({"rt": [
                {"target": 0, "format": "R8G8B8A8_UNORM", "rgba": [128 / 255, 51 / 255, 1, 1]}
            ]}))
            base = [sys.executable, "-I", str(CLI), "replay", str(bin_path), str(ucode_path)]
            result = subprocess.check_output(base, text=True)
            self.assertIn("Invocation 0:", result)
            self.assertIn("Invocation 1:", result)
            self.assertIn("Selected invocation 1 (first RT match", result)
            self.assertTrue(result.endswith("MATCH\n"))
            manual = subprocess.check_output(base + ["--rt", "0,0,0,1"], text=True)
            self.assertIn("Selected invocation 0 (first RT match", manual)
            parity = subprocess.run(base + ["--rt", "0,1,0,1"], capture_output=True, text=True)
            self.assertEqual(parity.returncode, 1)
            self.assertIn("Selected invocation 0 (fallback, no RT match)", parity.stdout)
            self.assertTrue(parity.stdout.endswith("TRACED SHADER DIFFERS FROM UNTRACED\n"))

    def test_texture_reports_pre_fetch_register(self):
        ucode = (ref.enc_insn(1, dreg=30, s0=ref.enc_src(2), const=(2, 4, 6, 2))
                 + ref.enc_insn(0x18, dreg=31, s0=ref.enc_src(0, 30), end=1))
        self.data = trace.synth(ucode, max_steps=2)
        change_value(self.data, 0, "r30", 0, 6)
        text = self.replay(("DIVERGES", 0), ucode)
        self.assertIn("UV reference (1.0, 2.0), GPU source r30=(6.0, 4.0, 6.0, 2.0)", text)
        self.assertIn("UV from GPU source (3.0, 2.0) (UV DIFFERS)", text)

    def test_mutation_index(self):
        original = "// BL_TRACE_BEGIN(4, 80)\nr[2] = ((r[1]).xyzw);\nBL_TRACE(4, 80);\n"
        self.assertEqual(trace.mutation_index(original, original.replace(".xyzw", ".yxzw")), 4)
        self.assertIsNone(trace.mutation_index(original, original))


DRIVER = r"""
#include <stdio.h>
#include <string.h>
#include "rsx_fp_decompiler.h"

int main(int argc, char** argv)
{
    static unsigned char ucode[32768];
    static char hlsl[1048576];
    if (argc != 2 && argc != 3) return 2;
    FILE* f = fopen(argv[1], "rb");
    if (!f) return 2;
    size_t size = fread(ucode, 1, sizeof ucode, f);
    fclose(f);
    fprintf(stderr, "%016llx\n", (unsigned long long)
            rsx_fp_structural_hash(ucode, size, 1469598103934665603ull));
    const char* mode = argc == 3 ? argv[2] : "";
    const unsigned ctrl = !strcmp(mode, "depth") ? 0x42 : 0x40;
    if (rsx_fp_decompile_buffered_ex(ucode, size, ctrl, 0, hlsl, sizeof hlsl, NULL) <= 0)
        return 1;
    if (!strcmp(mode, "grid") && rsx_fp_apply_wpos_grid(hlsl, sizeof hlsl, 2, 1) != 1) return 1;
    if (!strcmp(mode, "alpha") && rsx_fp_apply_alpha_test_buffered(hlsl, sizeof hlsl, 0x0204) != 1) return 1;
    if (!strcmp(mode, "bounds") && rsx_fp_apply_depth_bounds(hlsl, sizeof hlsl, 0) != 1) return 1;
    fputs(hlsl, stdout);
    return 0;
}
"""


class AliasTests(unittest.TestCase):
    """r<k> and h<2k>/h<2k+1> share bits: compare each half in its writing view."""

    @staticmethod
    def gpu_state(r0z):
        values = [[0.0] * 4 for _ in range(98)]
        values[0][2] = r0z
        bits = struct.unpack("<I", struct.pack("<f", r0z))[0]
        values[49][0] = struct.unpack("<e", struct.pack("<H", bits & 0xFFFF))[0]
        values[49][1] = struct.unpack("<e", struct.pack("<H", bits >> 16))[0]
        return values

    def test_fp32_write_skips_the_half_view(self):
        views = {}
        ins = types.SimpleNamespace(op=None, mask=(False, False, True, False))
        with unittest.mock.patch.object(trace, "written_registers", return_value=(0,)):
            trace.note_writes(views, ins)
        skip = trace.alias_skips(views)
        self.assertIn(4 * 49 + 0, skip)
        self.assertIn(4 * 49 + 1, skip)
        self.assertNotIn(4 * 0 + 2, skip)
        self.assertNotIn(4 * 49 + 2, skip)

    def test_gpu_views_must_agree(self):
        values = self.gpu_state(-5.43638801574707)
        self.assertTrue(trace.alias_consistent(values, 49, 0))
        self.assertTrue(trace.alias_consistent(values, 0, 2))
        values[49][0] = -28256.0
        self.assertFalse(trace.alias_consistent(values, 49, 0))
        self.assertFalse(trace.alias_consistent(values, 0, 2))

    def test_denormal_word_flushes_to_zero(self):
        values = self.gpu_state(0.0)
        values[49][0] = -4.62109375
        self.assertTrue(trace.alias_consistent(values, 0, 2))


class DecompilerTests(unittest.TestCase):
    def test_patched_c_and_markers(self):
        upstream = ROOT / "external/ps3recomp"
        video = upstream / "libs/video"
        with tempfile.TemporaryDirectory(prefix="fp-trace-c-") as tmp:
            work = Path(tmp)
            driver = work / "driver.c"
            driver.write_text(DRIVER, encoding="utf-8")
            subprocess.run([os.environ.get("CMAKE", "cmake"), "-S", str(ROOT / "tools/fp_check"),
                            "-B", str(work / "build")], check=True, capture_output=True, text=True)
            exes = []
            for name, source in (("upstream", video / "rsx_fp_decompiler.c"),
                                 ("patched", work / "build/patched/rsx_fp_decompiler.c")):
                exe = work / name
                subprocess.run([os.environ.get("CC", "gcc"), "-std=c11", "-O2",
                                "-I", str(upstream / "include"), "-I", str(video),
                                str(source), str(driver), "-o", str(exe)], check=True)
                exes.append(exe)
            for name, code in programs().items():
                with self.subTest(name=name):
                    path = work / "fixture.ucode"
                    path.write_bytes(code)
                    env = dict(os.environ, BL_FP_FIX="0")
                    for key in ("BL_FP_TRACE", "RSX_FP_DEBUG"):
                        env.pop(key, None)

                    def emit(exe, **overrides):
                        return subprocess.run([str(exe), str(path)], check=True, capture_output=True,
                                              env=dict(env, **overrides))

                    ordinary = emit(exes[1])
                    self.assertEqual(emit(exes[0]).stdout, ordinary.stdout)
                    hash_text = ordinary.stderr.decode().strip()
                    self.assertEqual(emit(exes[1], BL_FP_TRACE=" " + hash_text).stdout, ordinary.stdout)
                    fix15 = emit(exes[1], BL_FP_FIX="15").stdout
                    wrong_hash = f"{int(hash_text, 16) ^ 1:016x}"
                    self.assertEqual(emit(exes[1], BL_FP_FIX="15", BL_FP_TRACE=wrong_hash).stdout, fix15)
                    same_hash = emit(exes[1], BL_FP_TRACE=hash_text.upper(), BL_FP_FIX="15").stdout.decode()
                    text = emit(exes[1], BL_FP_TRACE="all", BL_FP_FIX="15").stdout.decode()
                    self.assertEqual(same_hash, text)
                    self.assertEqual(text.count("{"), text.count("}"))
                    self.assertIn("RWByteAddressBuffer _bl_trace : register(u7);", text)
                    self.assertEqual("SV_IsFrontFace" in text, name == "face")
                    self.assertIn("input._rsx_front ? 1u : 0u" if name == "face" else "0xFFFFFFFFu", text)
                    code_ins, offsets = trace.decode(code)
                    self.assertEqual([tuple(map(int, m.groups())) for m in trace.MARKER.finditer(text)],
                                     list(enumerate(offsets)))
                    if name == "flow":
                        self.assertRegex(text, r"(?s)BL_TRACE\(1, 32\).*?if \(any.*?BL_TRACE\(2, 48\)"
                                               r"\s*} else \{.*?BL_TRACE\(3, 64\)\s*}")
                        self.assertRegex(text, r"(?s)BL_TRACE\(5, 96\).*?\[loop\] for \(int _l0.*?"
                                               r"BL_TRACE\(6, 112\)\s*}.*?BL_TRACE\(7, 128\)")
                    if name == "killed":
                        self.assertRegex(text, r"BL_TRACE\(0, 0\)\s*if \(_bl_on\).*0u, 1u, 0u, 0u\); \} discard;")
                    if name == "break":
                        self.assertRegex(text, r"BL_TRACE\(1, 16\)\s*if \(true\) break;")
                    if any(ins.const is not None for ins in code_ins):
                        self.assertIn("asuint(fp_constants[_bl_k])", text)
                    if name == "wpos":
                        grid = subprocess.check_output([str(exes[1]), str(path), "grid"],
                                                       env=dict(env, BL_FP_TRACE="all"),
                                                       stderr=subprocess.DEVNULL, text=True)
                        self.assertLess(grid.index("asuint(input.position)"), grid.index("input.position.xy = floor"))
                        self.assertLess(grid.index("input.position.xy = floor"), grid.index("BL_TRACE_BEGIN"))
                    shaders = [text]
                    if name == "flow":
                        inline = text.replace("BL_TRACE(0, 0)\n",
                                              "if (_bl_on) BL_TRACE(0, 0) else { _bl_step = 0; }\n")
                        self.assertNotEqual(inline, text)
                        shaders.append(inline)
                        for mode in ("depth", "alpha", "bounds"):
                            modified = subprocess.check_output([str(exes[1]), str(path), mode],
                                                               env=dict(env, BL_FP_TRACE="all"),
                                                               stderr=subprocess.DEVNULL, text=True)
                            self.assertIn("asuint(_out.depth)" if mode == "depth" else
                                          "_bl_finish(_bl_base, _bl_step, 0u, 1u, 0u, 0u); } discard;",
                                          modified)
                            shaders.append(modified)
                    if dxc := os.environ.get("DXC"):
                        shader = work / f"{name}.hlsl"
                        for shader_text in shaders:
                            shader.write_text(shader_text, encoding="utf-8")
                            subprocess.run([dxc, "-HV", "2016", "-T", "ps_6_0", "-E", "main", str(shader),
                                            "-Fo", str(work / "test.dxil")], check=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--decompiler", action="store_true", help="also compile and test patched C using CMake and GCC")
    args = parser.parse_args()
    loader = unittest.TestLoader()
    suite = loader.loadTestsFromTestCase(ReplayTests)
    suite.addTests(loader.loadTestsFromTestCase(AliasTests))
    if args.decompiler:
        suite.addTests(loader.loadTestsFromTestCase(DecompilerTests))
    sys.exit(not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful())
