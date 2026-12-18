"""PyInstaller 单文件打包入口。

只做两件事：把控制台编码调到容错模式（管道里出现无法编码的字符时不崩），
然后转交给 ``feijipan_kit.cli.main``。业务逻辑全部留在包里，二进制与 pip 版行为一致。
"""

from __future__ import annotations

import sys

from feijipan_kit.cli import main

for _stream in (sys.stdout, sys.stderr):
    try:  # 冻结后 stdout 可能被重定向到非 UTF-8 管道
        _stream.reconfigure(errors="replace")
    except (AttributeError, ValueError):  # pragma: no cover - 老版本或已关闭
        pass

if __name__ == "__main__":
    sys.exit(main())
