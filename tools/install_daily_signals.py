"""在当前 macOS 账号下安装独立日更任务。配置只引用本机的私密文件。"""
import logging
import os
from pathlib import Path
import plistlib
import subprocess

LABEL = 'local.evoquant.daily-signals'


def main() -> None:
    root = Path(__file__).resolve().parents[1]
    if not (root.parent / '.secrets' / 'stock_quantification.env').is_file():
        raise RuntimeError('缺少项目数据库环境文件')
    if not (root / '.venv/bin/python').is_file():
        raise RuntimeError('请先用 uv 同步项目依赖')
    folder = Path.home() / 'Library' / 'LaunchAgents'
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (LABEL + '.plist')
    service = f'gui/{os.getuid()}'
    config = dict(Label=LABEL, WorkingDirectory=str(root), StartInterval=900, RunAtLoad=True,
                  ProgramArguments=['/bin/zsh', '-f', '-c',
                                    'set -ea; source ../.secrets/stock_quantification.env; set +a; '
                                    'exec .venv/bin/python tools/refresh_study_signals.py --daily'],
                  StandardErrorPath=str(root / 'var' / 'daily-signals.log'))
    (root / 'var').mkdir(exist_ok=True)
    if path.exists() and plistlib.loads(path.read_bytes()).get('WorkingDirectory') != str(root):
        raise RuntimeError('该任务名已被其他项目目录占用')
    path.write_bytes(plistlib.dumps(config))
    if subprocess.run(['launchctl', 'print', service + '/' + LABEL], capture_output=True).returncode == 0:
        subprocess.run(['launchctl', 'bootout', service + '/' + LABEL], check=True)
    subprocess.run(['launchctl', 'bootstrap', service, str(path)], check=True)
    logging.getLogger(__name__).info('已安装 %s，每 15 分钟检查一次收盘行情', LABEL)


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO)
    main()
