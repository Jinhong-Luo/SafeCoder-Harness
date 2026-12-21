"""回放 Mix-ECom 在途拦截与取消订单。只输出脱敏汇总。"""

import argparse
import json
import os
import sys
from pathlib import Path

os.environ.setdefault("OPENHANDS_SUPPRESS_BANNER", "1")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from safecoder_harness.adapters.mix_ecom import load_plans, report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True, help="Mix-ECom eval_gt_a.json")
    parser.add_argument("--handoff", type=Path, help="可选的 VeriEval-RL 交接 JSONL")
    parser.add_argument("--output", type=Path, help="脱敏结果 JSON，默认写标准输出")
    args = parser.parse_args()
    plans = load_plans(args.input, args.handoff)
    result = report(plans)
    result["handoff_verified"] = args.handoff is not None
    text = json.dumps(result, indent=2, ensure_ascii=False, sort_keys=True)
    if args.output is None:
        print(text)
    else:
        if args.output.resolve() in {p.resolve() for p in (args.input, args.handoff) if p is not None}:
            parser.error("输出不能覆盖输入")
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
