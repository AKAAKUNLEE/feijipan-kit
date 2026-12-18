"""``python -m feijipan_kit`` 入口，等价于 ``feijipan`` 命令行。"""

import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())
