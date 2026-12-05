"""オペレータ鍵を作る。Pi用の鍵ファイルと、ESP32用の設定ファイルを0600で書く。"""

import argparse
import os
from .keys import cpp_config, generate_key, write_key


def main() -> None:
    """鍵ファイルとESP32用の設定断片を新規作成する。既存ファイルは上書きしない。"""
    parser = argparse.ArgumentParser()
    parser.add_argument("--identity", default="operator")
    parser.add_argument(
        "--out", required=True, help="new Pi key file, e.g. operator.key"
    )
    parser.add_argument(
        "--cpp-out",
        help="new file for config.local.hpp lines (default: <out>.hpp)",
    )
    args = parser.parse_args()
    cpp_out = args.cpp_out or f"{args.out}.hpp"
    try:
        key = generate_key(args.identity)
        write_key(args.out, key)
        fd = os.open(cpp_out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(cpp_config(key) + "\n")
    except (OSError, ValueError) as e:
        parser.error(str(e))
    # 鍵そのものは端末・ログへ出さない。
    print(f"Pi key: {args.out}")
    print(f"ESP32: copy the 2 lines in {cpp_out} into platform/config.local.hpp")


if __name__ == "__main__":
    main()
