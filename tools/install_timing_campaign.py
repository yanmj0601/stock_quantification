"""注册独立的单股研究 LaunchAgent，不加载数据库配置或更改已有日信号任务。"""
from argparse import ArgumentParser
import logging
import os
from pathlib import Path
import plistlib
import subprocess

from evoquant.lab.campaign import Campaign, Plan
from evoquant.lab.control import Journal

LABEL = 'local.evoquant.timing-campaign'
PLAN = 'configs/lab/timing-campaign.json'


def configuration(root: Path) -> dict:
    return dict(Label=LABEL, WorkingDirectory=str(root), StartInterval=300, RunAtLoad=True,
                ProgramArguments=[str(root / '.venv/bin/python'), 'tools/run_timing_campaign.py',
                                  'run', '--plan', PLAN],
                EnvironmentVariables={'PATH': '/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin'},
                StandardErrorPath=str(root / 'var/timing-campaign.log'))


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('--remove', action='store_true', help='移除调度，保留全部研究归档')
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    dest = Path.home() / 'Library/LaunchAgents' / (LABEL + '.plist')
    service = f'gui/{os.getuid()}'
    target = service + '/' + LABEL
    loaded = subprocess.run(['launchctl', 'print', target], capture_output=True).returncode == 0
    cfg = configuration(root)
    if (loaded and not dest.exists()) or (dest.exists() and plistlib.loads(dest.read_bytes()) != cfg):
        raise RuntimeError('同名任务配置不一致，请先核实原任务')
    if args.remove:
        if loaded:
            subprocess.run(['launchctl', 'bootout', target], check=True)
        dest.unlink(missing_ok=True)
        return
    if not (root / '.venv/bin/python').is_file():
        raise RuntimeError('缺少本机虚拟环境')
    plan = Plan.model_validate_json((root / PLAN).read_bytes())
    log = Journal(root / 'var/lab')
    source = log.raw(plan.source)
    if source['status'] != 'locked' or source['selected'] != plan.version:
        raise RuntimeError('研究起点未锁定或版本不符')
    Campaign(log, plan.id).ready(plan)
    if not loaded:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(plistlib.dumps(cfg))
        subprocess.run(['launchctl', 'bootstrap', service, str(dest)], check=True)
    logging.getLogger(__name__).info('已注册 %s · 每 5 分钟检查计划 %s', LABEL, plan.id)


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO)
    main()
