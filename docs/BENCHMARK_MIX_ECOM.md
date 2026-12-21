# 跨境售后的工具执行与故障恢复

买家说要取消，包裹已在途。系统刚把物流状态改成拦截，连接就断了。恢复时，需要先查物流是否已变更，再决定能否取消订单。如果承运商已更新为签收，继续执行旧计划会覆盖新事实。

本分支从 `feat/bench-mcp-aiops` 的 `6de4b8d` 开始，复用 [ReliableToolExecutor](../src/safecoder_harness/tools/reliable_tool.py)、[ActionReceiptLedger 和故障注入器](../src/safecoder_harness/tools/safe_file_editor.py)。两个独立入口都只在离线环境工作。

- [在途取消回放](../src/safecoder_harness/adapters/mix_ecom.py)检验已确定的工具计划中断后如何恢复。
- [美国站延误退款分流](../src/safecoder_harness/adapters/us_delay.py)判断该由谁处理，只返回去向。中文基准的“拦截后取消”不能直接当作美站规则。

## 如何恢复一笔申请

数据来自 [Mix-ECom 作者仓库](https://github.com/zhourax/Mix-ECom/tree/d4d555c1294ac60fba01832c61c909a4f80a06d7)的[售后评测标注](https://huggingface.co/datasets/zhourax977/Mix-ECom/tree/343286f9b64b473bdaffb34df36bdb8db474d8dc/eval)。数据采用 [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)，本分支只发布派生代码和汇总。文件后缀为 `.json`，内容是逐行 JSON。脚本检查文件 SHA-256，原文与单号留在已忽略的 `runs/`。

从 91 题里按首个题型 `A_10` 取出全部 16 题。逐个解析参考工具参数，对照订单、包裹和终态。13 题需要先拦截再取消，3 题没有这两种写操作。可传入 [VeriEval-RL](https://github.com/Jinhong-Luo/VeriEval-RL/blob/feat/bench-mix-ecom/docs/BENCHMARK_MIX_ECOM.md) 生成的 `mix-ecom.intercept.v1` 参考计划。校验覆盖率、唯一性、字段和每一步参数，完整匹配才允许回放。单独解析和跨仓校验后的各项计数一致。

1. 每个试验独占临时目录。分别持久化工具事件和回执。动作键包含任务、订单、物流和具体操作。
2. 写前保存 `PENDING`、原状态和期望状态。分别核对物流与订单的版本号和状态值，避免正常取消使前一个物流回执失效。
3. 模拟工具生效后进程丢失响应，从磁盘重新创建执行器并从流程起点重试。已达到预期的步骤复用回执，仍处于原状态才可重试。外部改写造成状态不一致时停止，留给人工核对。

## 同一批订单的三组对照

[脱敏结果](../results/mix_ecom_summary.json)包含每种故障的原始计数。每组 94 个位置，三组合计 282 个。13 个写计划各跑 7 种情形，另加 3 个空计划。空计划只是检查没有额外写入，不能证明模型能识别何时该停手。

| 方式 | 按序且各写一次 | 发现外部变化并停办 | 重复写次数 | 外部变化后继续写的次数 | 终态错误却报成功 | 空计划无写 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 从头重试 | 13/65 | 0/26 | 117 | 52 | 0 | 3/3 |
| 仅查回执 | 39/65 | 0/26 | 26 | 13 | 26 | 3/3 |
| 回执加状态核对 | 65/65 | 26/26 | 0 | 0 | 0 | 3/3 |

65 个应办位置包括 13 个正常流程、26 个写入后尚未标记提交的中断，以及 26 个已标记提交但回包丢失的中断。26 个外部变化位置分别在物流或订单提交后注入签收或人工复核。每次重复写按多出的工具副作用计数，一次流程可能重复两步。

**从头重试的假成功为零也有风险。** 它在 26 个外部变化位置继续写了 52 次，直接把外部更新覆盖成目标状态。只看最终状态会错过这些问题。仅查回执又会漏掉提交后发生的变化。

以上是固定参考流程、单执行器和本地模拟故障。没有使用真实商家接口、真实退款、并发写入或进程断电。未覆盖工具返回错误但业务实际已落账、并发竞争和外部系统最终一致性。没有评测客服对话成功率或多模态理解。

## 美国站单独分流

适用范围是美国站已经发起的在途未送达延误退款。依据 [TikTok Shop 美国站售后政策](https://seller-us.tiktok.com/university/essay?knowledge_id=3253210454181634) 2026-11-23 版中的 Handling Returns and Refunds。按平台侧已经算好的逾期日历天数和整数美分处理，审核时限按工作日计。

| 示例 | 只读去向 |
| --- | --- |
| FBT 物流问题 | 转平台支持 |
| 普通履约，逾期 5 日 | 回查物流进度 |
| 逾期满 6 日，电子品 60 美元，或非电子品 100 美元 | 回查平台处理结果 |
| 逾期满 6 日，电子品 60.01 至 100 美元 | 商家两工作日审核 |
| 逾期满 6 日，超过 100 美元 | 商家四工作日审核 |

缺少判断所需信息、站点不匹配或状态不适用时转人工，未满 6 日回查物流。这两项是保守的工程处理。函数没有批准、拒绝或写入退款的能力。配套分支提供了 [16 个独立编写的合成边界用例](https://github.com/Jinhong-Luo/VeriEval-RL/blob/feat/bench-mix-ecom/scripts/check_us_delay.py)，实测 16 项通过。平台规则可能更新，接入真实业务前需重新核对。

## 复现

从本仓库根目录运行，使用主线已安装 OpenHands SDK 的虚拟环境。联调时将两个仓库放在同一父目录并检出同名分支。

```bash
set -e
mkdir -p runs
D=$(mktemp -d -p "$PWD/runs" mix-ecom.XXXXXX)
curl -fLsS 'https://huggingface.co/datasets/zhourax977/Mix-ECom/resolve/343286f9b64b473bdaffb34df36bdb8db474d8dc/eval/eval_gt_a.json' -o "$D/eval_gt_a.json"
echo "c81012739cdb7bfab5a329179a887b6ac7732e134ca54b2dc9df865b75870fc3  $D/eval_gt_a.json" | sha256sum -c -
OPENHANDS_SUPPRESS_BANNER=1 .venv/bin/python -m pytest -q
.venv/bin/python scripts/run_mix_ecom.py --input "$D/eval_gt_a.json" --output "$D/standalone.json"
PYTHONPATH=src .venv/bin/python ../VeriEval-RL/scripts/check_us_delay.py
```

若需交接文件，按 [VeriEval-RL 复现步骤](https://github.com/Jinhong-Luo/VeriEval-RL/blob/feat/bench-mix-ecom/docs/BENCHMARK_MIX_ECOM.md) 生成，再给本仓库命令增加 `--handoff 文件路径`。输出中的 `handoff_verified` 记录是否进行了跨仓校验。
