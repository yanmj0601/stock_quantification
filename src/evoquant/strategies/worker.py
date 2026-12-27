"""一次只执行一个已部署策略，子进程不接收服务的环境变量。"""
from contextlib import redirect_stdout
from importlib import import_module
import json
from pathlib import Path
import resource
import sys


def main() -> None:
    # 源码测试和安装包使用相同的受信模块路径。网页不能指定模块。
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    resource.setrlimit(resource.RLIMIT_CPU, (20, 20))
    if sys.platform == 'linux':
        resource.setrlimit(resource.RLIMIT_AS, (1024**3, 1024**3))
    with redirect_stdout(sys.stderr):
        module = import_module('evoquant.strategies.' + sys.argv[1])
        result = json.dumps(module.decide(json.load(sys.stdin)), allow_nan=False)
        if len(result) > 1_000_000:
            raise ValueError('策略输出过大')
    sys.stdout.write(result)


if __name__ == '__main__':
    main()
