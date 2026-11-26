from __future__ import annotations

import pytest

from rtlforge.services import DockerEDARunner
from tests.integration.test_docker_wrapper import docker_image as docker_image

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("mode", ["advancing", "zero_time", "cycle_limit"])
def test_real_probe_distinguishes_timeout_modes(tmp_path, docker_image, mode):
    source = {
        "advancing": """\u0060timescale 1ns/1ps
module device(input clk,output reg [2:0] state=0);
always @(posedge clk) state<=state+1;
endmodule
module tb;
reg clk=0; always #5 clk=~clk;
integer cycles=0; wire [2:0] state; reg [9:0] expected_message=10'h355;
device dut(clk,state);
always @(posedge clk) cycles=cycles+1;
initial #1000000000 $finish;
endmodule""",
        "zero_time": """\u0060timescale 1ns/1ps
module device;
integer state=0;
initial forever state=state+1;
endmodule
module tb; device dut(); initial #1000 $finish; endmodule""",
        "cycle_limit": """\u0060timescale 1ns/1ps
module tb;
reg clk=0; always #5 clk=~clk;
integer cycles=0;
initial begin
while(cycles<6) begin @(posedge clk); cycles=cycles+1; end
$fatal(1,"cycle budget exceeded cycles=%0d",cycles);
end
endmodule""",
    }[mode]
    tb = tmp_path / "tb.sv"
    tb.write_text(source, encoding="utf-8")
    runner = DockerEDARunner(tmp_path, image=docker_image, simulation_timeout_seconds=2,
                             simulation_module="device")
    result = runner.run_files("simulate", [tb])
    progress = result["metrics"]["simulation_progress"]
    if mode == "advancing":
        assert result["category"] == "TIMEOUT", result
        assert progress["diagnosis"] == "SIMULATION_TIME_ADVANCING", progress
        assert progress["samples"][-1]["controls"]["tb.cycles"] > 0
        assert "tb.dut.state" in progress["samples"][-1]["controls"]
        assert "expected_message" not in str(progress)
    elif mode == "zero_time":
        assert result["category"] == "TIMEOUT", result
        assert progress["diagnosis"] in {"NO_SIMULATION_TIME_ADVANCE", "PROBE_UNRESPONSIVE"}
    else:
        assert result["status"] == "FAIL", result
        assert progress["diagnosis"] == "TESTBENCH_CYCLE_LIMIT_REACHED", progress
        assert progress["samples"][-1]["controls"]["tb.cycles"] == 6
