# Docker EDA工具链升级

日期：2026-11-04。本页记录本地工作版本，历史运行结果保留原工具版本。

## 固定版本与来源

| 工具 | 旧镜像 | 已启用的新镜像 |
|---|---|---|
| Verilator | 4.038 | 5.054 |
| Yosys | 0.9 | 0.70+post，启用内置Slang前端 |
| Icarus / vvp | 11.0 | 保持11.0，重新构建VPI探针 |

源码由Dockerfile中的固定发行标签及SHA256确定：

- [Verilator v5.054](https://github.com/verilator/verilator/tree/v5.054)：
  `18658731b46922ef660bcb650be0aa503d751e5c17eb9d4644fdfabb11835198`。
- [Yosys v0.70](https://github.com/YosysHQ/yosys/releases/tag/v0.70)完整发行归档（含ABC、Slang依赖）：
  `c6bd8b83aad633f6786fc861fe8f5dbc74c37bfae77f7bd0220e6f00f15f1d55`。

Yosys官方v0.70完整发行归档实际报告版本为`0.70+post`，git标识为
`0c11ea098be065e585a90a06e7b7da49936cf231`；以上述归档哈希和实际版本共同追溯。
Verilator标签归档不含git工作目录，因此版本中的`vUNKNOWN`不作为源码标识，使用归档哈希。

Ubuntu软件源仍用于编译依赖、Python和Icarus。Verilator、Yosys不再从Ubuntu22.04的旧软件包安装。
Yosys使用GCC12构建，CMake固定3.31.6；构建阶段与最终运行镜像分离。

## 构建与使用

```powershell
docker build --build-arg BUILD_JOBS=4 -t rtlforge-sandbox:toolchain-20261104 .
```

可选`--build-arg UBUNTU_MIRROR=mirrors.ustc.edu.cn`替换Ubuntu下载源；工具源码仍校验上述哈希。
构建末尾会执行版本和`read_slang`可用性检查。默认镜像切换必须在实际回归通过之后执行。
未指定时使用2个编译任务，适配CI机器的内存；首次源码构建较慢，后续可复用Docker层缓存。

新镜像设置`RTLFORGE_YOSYS_FRONTEND=slang`，使用`read_slang`展开SystemVerilog。
包装器保留`verilog`选项以便对照旧`read_verilog -sv`前端，只允许这两个固定命令。
接口仍为`compile/lint/simulate/eval_quality/benchmark`；执行仍受原Docker只读、无网络、
非root及资源/超时限制约束。Yosys结构指标不代表Vivado的器件资源或时序验收。

## 本轮适配

- lint执行完整的静态诊断与评分采集，评审服务在DUT和全部依赖哈希一致时复用它生成质量报告。
  复用报告标记`reused_from: lint`，新增执行耗时记0；哈希不一致时重新执行。
  旧镜像缺少复用标记时保持原调用方式。
- Verilator原生LATCH能力可用时直接使用其诊断；Yosys补查路径保留作旧镜像兼容。
- Yosys0.70统计使用JSON解析，记录`metric_scope: design`。
  旧版保留原文本解析并标记`first_reported_module`，跨版本不要直接比较这两个指标口径。
- 新旧工具使用同一份静态v2策略配置，未因升级修改警告权重或75分参考线。

## 复查记录

复查范围：真实诊断正反例、BM两个原候选的静态与Yosys展开、所选候选的原独立TB、
全量工程回归。原RTL、TB及依赖按hash复制到新目录，历史任务不改写。

完整日志、版本清单、镜像ID和验证结果保存在本机忽略提交的
`work/toolchain_upgrade_20261104/`。该目录含私有案例，不能作为公开可复现基准分发。

验证结果：487项完整回归通过（107.79秒），包括真实Docker、Web和MCP协议测试；
Ruff与diff空白检查通过。BM原候选cand_01、cand_02在新旧工具链下的v2分数均为76、90；
新Verilator原生LATCH诊断可用，BM不再出现`latch_structure`未完成标记。
原生Yosys0.70前端仍在KES模块常量函数处报错；Slang前端可完成两个候选的展开和结构统计。
最终候选原独立TB复验输出`RS_BM_FULL_PASS cases=160`，未执行新Vivado验收或付费模型调用。

上述工具链升级的基线保留为 `rtlforge-sandbox:toolchain-20261104`。
当前本机 `:latest` 和 `:test` 指向在该基线上更新工具包装器的 `:interface-elab`。
需要回退接口展开改动时，把 `:toolchain-20261104` 重新标为 `:latest` 和 `:test`。
工具链升级前的镜像保留为 `rtlforge-sandbox:pre-toolchain-20261104`，需要回退工具链时：

```powershell
docker tag rtlforge-sandbox:pre-toolchain-20261104 rtlforge-sandbox:latest
docker tag rtlforge-sandbox:pre-toolchain-20261104 rtlforge-sandbox:test
```

本机`.env.ds`的镜像配置为`rtlforge-sandbox:latest`，本轮未修改模型或密钥配置。

本轮工程复查不等于静态评分收益证明；后续比较v1/v2时仍需固定同一工具链。
