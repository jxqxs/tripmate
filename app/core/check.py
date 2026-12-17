"""配置检查入口。不创建连接，不打印变量值。"""
import os
import sys

from app.core.ini_check import CheckError, check
from app.core.settings import DEFAULT_CONFIG


def main(argv: list[str] | None = None) -> int:
    """作用：命令行自检。不创建连接，不打印变量值。
    输入：argv 为参数列表，可空。第一项之后是配置路径。
    输出：成功为 0，失败为 1。
    """
    args = list(sys.argv if argv is None else argv)
    path = args[1] if len(args) > 1 else str(DEFAULT_CONFIG)
    try:
        stage, profile, art = check(path, os.environ)
    except CheckError as exc:
        print("CONFIG_FAIL " + str(exc), file=sys.stderr)
        return 1
    except (KeyError, ValueError, TypeError, OSError) as exc:
        print("CONFIG_FAIL " + type(exc).__name__, file=sys.stderr)
        return 1
    print("CONFIG_OK", stage, profile, "art=" + art)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
