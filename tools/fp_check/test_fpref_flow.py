"""Hand-checked RSX flow programs. Run with python -I tools/fp_check/test_fpref_flow.py."""
import random
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from fpref import Unsupported, decode, enc_flow, enc_insn, enc_src, run_program, synth_programs

BRK, CAL, IFE, LOOP, REP, RET = range(0x40, 0x46)
END = enc_insn(0, end=1)
ONE = enc_insn(0x20)
ADD = enc_insn(0x03, s1=enc_src(2), const=[2.0] * 4)


class FlowTest(unittest.TestCase):
    def result(self, code, inputs=None):
        prog, size = decode(code)
        self.assertEqual(size, len(code))
        return run_program(prog, 0x40, inputs or {}, [])[0]

    def test_ife_swizzled_cc1_any_and_both_paths(self):
        cc = enc_insn(0x01, s0=enc_src(2), const=[-1, 2, -3, -4],
                      no_dest=1, set_cond=1, cond_mod_reg=1)
        for swizzle, expected in (((0, 0, 0, 1), 1), ((0, 0, 0, 0), 2)):
            with self.subTest(swizzle=swizzle):
                branch = enc_flow(IFE, else_word=16, end_word=24, exec_bits=4,
                                  cond_swz=swizzle, cond_reg=1)
                self.assertEqual(self.result(cc + branch + ONE + ADD + END), [expected] * 4)

    def test_else_equals_end_and_end_inside_branch(self):
        for pred, expected in ((7, 2), (0, 0)):
            branch = enc_flow(IFE, else_word=12, end_word=12, exec_bits=pred)
            self.assertEqual(self.result(branch + ADD + END), [expected] * 4)
        for pred, expected in ((7, 2), (0, 0)):
            branch = enc_flow(IFE, else_word=12, end_word=12, exec_bits=pred)
            final_add = enc_insn(0x03, s1=enc_src(2), const=[2] * 4, end=1)
            self.assertEqual(self.result(branch + final_add), [expected] * 4)

    def test_nested_ife_with_shared_end(self):
        outer = enc_flow(IFE, else_word=20, end_word=24)
        inner = enc_flow(IFE, else_word=12, end_word=20, exec_bits=0)
        self.assertEqual(self.result(outer + inner + ONE + ADD + ONE + END), [2] * 4)

    def test_loop_and_rep_counts(self):
        for op in (LOOP, REP):
            for start, stop, step, pred, expected in (
                (2, 8, 2, 7, 6), (0, 4, 3, 7, 4), (1, 3, 0, 7, 4),
                (4, 4, 1, 7, 0), (0, 4, 1, 0, 0), (0, 255, 255, 7, 2),
            ):
                with self.subTest(op=op, start=start, stop=stop, step=step, pred=pred):
                    loop = enc_flow(op, start=start, stop=stop, step=step, end_word=12, exec_bits=pred)
                    self.assertEqual(self.result(loop + ADD + END), [expected] * 4)

    def test_loop_indexed_texcoords(self):
        # SRC2 bit 30 enables indexing. The offset is zero (TEX0 + loop index).
        add_input = enc_insn(0x03, s1=enc_src(1), s2=1 << 30)
        inputs = {f"TEX{i}": [float(i + 1)] * 4 for i in range(3)}
        loop = enc_flow(LOOP, stop=3, end_word=8)
        self.assertEqual(self.result(loop + add_input + END, inputs), [6] * 4)
        with self.assertRaisesRegex(Unsupported, "ambiguous loop counter"):
            self.result(enc_flow(LOOP, start=1, stop=3, end_word=8) + add_input + END, inputs)

    def test_brk_in_nested_loop_and_outside_loop(self):
        outer = enc_flow(LOOP, stop=2, end_word=28)
        inner = enc_flow(REP, stop=4, end_word=20)
        # Each outer iteration runs ADD in the inner loop once, then again outside it.
        body = inner + ADD + enc_flow(BRK) + ADD
        self.assertEqual(self.result(outer + body + END), [8] * 4)
        self.assertEqual(self.result(enc_flow(BRK) + ADD + END), [2] * 4)
        loop = enc_flow(LOOP, stop=2, end_word=16)
        self.assertEqual(self.result(loop + enc_flow(BRK, exec_bits=0) + ADD + END), [4] * 4)

    def test_ret_and_unsupported_cal(self):
        self.assertEqual(self.result(ONE + enc_flow(RET) + ADD + END), [1] * 4)
        self.assertEqual(self.result(ONE + enc_flow(RET, exec_bits=0) + ADD + END), [3] * 4)
        with self.assertRaisesRegex(Unsupported, "CAL"):
            self.result(enc_flow(CAL) + END)

    def test_invalid_target_and_flow_operand_overlay(self):
        # A target into an inline constant is invalid, even if slot-aligned.
        with self.assertRaisesRegex(Unsupported, "flow target"):
            self.result(enc_flow(IFE, else_word=8, end_word=12) + ADD + END)
        # The low bits of SRC0 look like CONST, but flow opcodes have no ALU sources.
        self.assertEqual(self.result(enc_flow(RET, s0=enc_src(2)) + END), [0] * 4)

    def test_synthetic_flow_programs(self):
        expected = {"IFE then path": 1, "IFE else path": 0, "IFE nested": 1,
                    "LOOP three iterations": 6, "REP three iterations": 6, "LOOP with BRK": 2}
        cases = {case["desc"]: case["ucode"] for case in synth_programs(random.Random(1))}
        for name, value in expected.items():
            with self.subTest(name=name):
                self.assertEqual(self.result(cases[name]), [value] * 4)
        inputs = {f"TEX{i}": [float(i + 1)] * 4 for i in range(3)}
        self.assertEqual(self.result(cases["LOOP indexed TEX inputs"], inputs), [6] * 4)


if __name__ == "__main__":
    unittest.main()
