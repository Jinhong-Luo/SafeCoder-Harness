"""对本地 τ-Bench 零售轨迹做上下文回放，只输出脱敏汇总。"""

import argparse
import json
import os
from pathlib import Path

os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"
os.environ["OPENHANDS_SUPPRESS_BANNER"] = "1"

from safecoder_harness.adapters.tau2_context import replay_directory


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--expected-count", type=int, default=114)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        result = replay_directory(args.input, args.expected_count)
    except (KeyError, TypeError, ValueError, OSError):
        parser.error("输入或回放校验失败，未生成汇总。请在私有环境核查任务数、格式、配对和回读。")
    text = json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if args.output:
        if args.output.resolve().is_relative_to(args.input.resolve()):
            parser.error("输出文件不能写入轨迹目录")
        args.output.write_text(text, encoding="utf-8")
    else:
        print(text, end="")


if __name__ == "__main__":
    main()
