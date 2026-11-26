"""Generic both-edge RTL fixtures checked by real tools, without model calls."""
from __future__ import annotations

import pytest

from rtlforge.domain import PortDirection, PortSpec, SpecIR
from rtlforge.services import DockerEDARunner
from rtlforge.services.interface_check import check_rtl_interface
from tests.integration.test_docker_wrapper import docker_image as docker_image


@pytest.mark.integration
@pytest.mark.parametrize("width", [1, 3])
def test_dual_edge_capture_and_hold_with_nonstandard_clock(tmp_path, docker_image, width):
    rtl = tmp_path / "edge_capture.v"
    rtl.write_text(f"""module edge_capture(input tick, input [{width-1}:0] data,
output [{width-1}:0] value);
reg [{width-1}:0] rising=0, falling=0;
always @(posedge tick) rising<=data;
always @(negedge tick) falling<=data;
assign value=tick ? rising : falling;
endmodule
""", encoding="utf-8")
    spec = SpecIR("edge_capture", "capture on both edges", [
        PortSpec("tick", PortDirection.INPUT),
        PortSpec("data", PortDirection.INPUT, width=width),
        PortSpec("value", PortDirection.OUTPUT, width=width),
    ], clock="tick", clock_edge="both")
    assert check_rtl_interface(rtl, spec)["status"] == "PASS"
    tb = tmp_path / "tb.sv"
    tb.write_text(f"""module tb;
reg tick=0; reg [{width-1}:0] data=0;
wire [{width-1}:0] value; reg [{width-1}:0] held=0;
integer i;
edge_capture dut(tick,data,value);
initial begin
#1;
for(i=0;i<20;i=i+1) begin
data=i; #2;
if(value !== held) $fatal(1,"changed between edges");
tick=~tick; #1; held=data;
if(value !== held) $fatal(1,"capture mismatch");
data=~data; #1;
if(value !== held) $fatal(1,"did not hold after capture");
end
$display("DUAL_EDGE_PASS"); $finish;
end endmodule
""", encoding="utf-8")
    runner = DockerEDARunner(tmp_path, image=docker_image)
    for action in ("compile", "lint", "benchmark"):
        result = runner.run(action, rtl)
        assert result["status"] == "PASS", result
    result = runner.run_files("simulate", [tb, rtl])
    assert result["status"] == "PASS", result
    assert "DUAL_EDGE_PASS" in result["stdout"]
