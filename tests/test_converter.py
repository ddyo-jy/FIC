from __future__ import annotations

import contextlib
import io
from pathlib import Path
import tempfile
import unittest

from fault_injection_converter.cli import main as cli_main
from fault_injection_converter.converter import ConvertOptions, convert_text


class ConverterUnitTest(unittest.TestCase):
    def test_if_else_conversion(self) -> None:
        source = """\
module fifo_counter_ex;
  parameter W = 4;
  logic clk, reset, fifo_full, write, fifo_empty, read;
  logic [W-1:0] fifo_counter;

  always_ff @(posedge clk or posedge reset) begin
    if (reset)
      fifo_counter <= '0;
    else if ((!fifo_full && write) && (!fifo_empty && read))
      fifo_counter <= fifo_counter;
    else if (!fifo_full && write)
      fifo_counter <= fifo_counter + 1;
    else if (!fifo_empty && read)
      fifo_counter <= fifo_counter - 1;
    else
      fifo_counter <= fifo_counter;
  end
endmodule
"""
        result = convert_text(source, ConvertOptions())
        self.assertEqual(result.converted_blocks, 1)
        self.assertIn("logic [W-1:0] fifo_counter_dvnxt;", result.text)
        self.assertIn("always_comb begin", result.text)
        self.assertIn("fifo_counter_dvnxt = fifo_counter + 1;", result.text)
        self.assertIn("always_ff @(posedge clk or posedge reset) begin", result.text)
        self.assertIn("fifo_counter <= fifo_counter_dvnxt;", result.text)
        self.assertNotIn("endendmodule", result.text)

    def test_case_conversion(self) -> None:
        source = """\
module case_ex;
  typedef enum logic [1:0] {IDLE, RUN, WAIT} state_t;
  logic clk, rst_n, start, done;
  state_t state;

  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n)
      state <= IDLE;
    else
      case (state)
        IDLE: if (start) state <= RUN;
        RUN:  if (done)  state <= WAIT;
        default: state <= IDLE;
      endcase
  end
endmodule
"""
        result = convert_text(source, ConvertOptions())
        self.assertEqual(result.converted_blocks, 1)
        self.assertIn("state_t state_dvnxt;", result.text)
        self.assertIn("case (state)", result.text)
        self.assertIn("state_dvnxt = RUN;", result.text)
        self.assertIn("state <= state_dvnxt;", result.text)

    def test_ifdef_wrapping(self) -> None:
        source = """\
module wrap_ex;
  logic clk, rst, d, q;

  always_ff @(posedge clk or posedge rst) begin
    if (rst)
      q <= 1'b0;
    else
      q <= d;
  end
endmodule
"""
        result = convert_text(source, ConvertOptions(ifdef_mode="on", ifdef_macro="FI_TEST"))
        self.assertEqual(result.converted_blocks, 1)
        self.assertIn("`ifdef FI_TEST", result.text)
        self.assertIn("`else", result.text)
        self.assertIn("`endif", result.text)
        self.assertIn("always_ff @(posedge clk or posedge rst) begin", result.text)
        self.assertNotIn("endendmodule", result.text)

    def test_always_posedge_conversion(self) -> None:
        source = """\
module always_ex;
  reg clk, rst;
  reg [3:0] cnt;

  always @(posedge clk or posedge rst) begin
    if (rst)
      cnt <= 4'd0;
    else
      cnt <= cnt + 1;
  end
endmodule
"""
        result = convert_text(source, ConvertOptions())
        self.assertEqual(result.converted_blocks, 1)
        self.assertIn("reg [3:0] cnt_dvnxt;", result.text)
        self.assertIn("always_comb begin", result.text)
        self.assertIn("always @(posedge clk or posedge rst) begin", result.text)
        self.assertIn("cnt <= cnt_dvnxt;", result.text)


class ConverterCliTest(unittest.TestCase):
    def test_directory_mode_and_extension_filter(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            in_dir = root / "input"
            out_dir = root / "out"
            (in_dir / "sub").mkdir(parents=True)

            good_sv = """\
module a;
  logic clk, rst, d, q;
  always_ff @(posedge clk or posedge rst) begin
    if (rst)
      q <= 1'b0;
    else
      q <= d;
  end
endmodule
"""
            (in_dir / "a.sv").write_text(good_sv, encoding="utf-8")
            (in_dir / "sub" / "b.v").write_text(good_sv, encoding="utf-8")
            (in_dir / "ignore.txt").write_text("text", encoding="utf-8")

            stdout = io.StringIO()
            stderr = io.StringIO()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                rc = cli_main(["--input", str(in_dir), "--output", str(out_dir)])

            self.assertEqual(rc, 0)
            self.assertTrue((out_dir / "a.sv").exists())
            self.assertTrue((out_dir / "sub" / "b.v").exists())
            self.assertFalse((out_dir / "ignore.txt").exists())
            self.assertIn("q_dvnxt", (out_dir / "a.sv").read_text(encoding="utf-8"))
            self.assertIn("[SUMMARY]", stdout.getvalue())

    def test_parse_failure_logging_and_continue(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            in_dir = root / "input"
            out_dir = root / "out"
            in_dir.mkdir(parents=True)

            good = """\
module good;
  logic clk, rst, d, q;
  always_ff @(posedge clk or posedge rst) begin
    if (rst)
      q <= 1'b0;
    else
      q <= d;
  end
endmodule
"""
            bad = """\
module bad;
  logic clk, rst, d, q;
  always_ff @(posedge clk or posedge rst) begin
    if (rst)
      q <= 1'b0;
    else
      q <= d;
endmodule
"""
            (in_dir / "good.sv").write_text(good, encoding="utf-8")
            (in_dir / "bad.sv").write_text(bad, encoding="utf-8")

            stdout = io.StringIO()
            stderr = io.StringIO()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                rc = cli_main(["--input", str(in_dir), "--output", str(out_dir)])

            self.assertEqual(rc, 0)
            self.assertTrue((out_dir / "good.sv").exists())
            self.assertFalse((out_dir / "bad.sv").exists())
            self.assertIn("[PARSE_FAIL] file=", stderr.getvalue())
            self.assertIn("parse_failures=1", stdout.getvalue())

            log_file = out_dir / "logs" / "parse_failures.log"
            self.assertTrue(log_file.exists())
            log_text = log_file.read_text(encoding="utf-8")
            self.assertIn("bad.sv", log_text)
            self.assertIn("ParseError", log_text)


if __name__ == "__main__":
    unittest.main()
