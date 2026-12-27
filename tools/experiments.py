"""初始化、封存、核验和发布研究实验。仅 publish、list 和 show 使用数据库。"""
from argparse import ArgumentParser
import hashlib
import json
from pathlib import Path
import re
import subprocess

from evoquant.domain import new_id
from evoquant.services.experiments import Experiment, Experiments
from evoquant.storage import PostgreSQLStore, dumps

ROOT = Path('var/experiments')


def _write(path: Path, data: dict) -> None:
    with path.open('x', encoding='utf-8') as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


def initialize(topic: str, title: str, inputs: list[Path]) -> Path:
    if not re.fullmatch('topic_[0-9a-f]{12}', topic):
        raise ValueError('课题编号无效')
    if not all(p.is_file() for p in inputs) or len({p.name for p in inputs}) != len(inputs):
        raise ValueError('输入必须为存在的文件且文件名不能重复')
    key = new_id('exp')
    folder = ROOT / topic / key
    if folder.resolve() != folder.absolute():
        raise ValueError('实验目录不支持符号链接')
    folder.mkdir(parents=True, exist_ok=False)
    for name in ['scripts', 'attachments', 'outputs']:
        (folder / name).mkdir()
    meta = dict(id=key, topic_id=topic, title=title, hypothesis='', sample='', command='',
                limitations='', bottleneck='', next_step='', strategy_key=None)
    _write(folder/'experiment.json', meta)
    _write(folder/'results.json', dict(metrics={}, curve=[], sensitivity=[], examples=[]))
    _write(folder/'sources.json', {p.name: str(p.resolve()) for p in inputs})
    (folder/'report.md').touch()
    _write(folder/'inputs.json', _inputs(folder))
    return folder


def _sha(path: Path) -> str:
    if not path.is_file() or path.is_symlink():
        raise ValueError('实验包含无效文件或符号链接')
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def _inputs(folder: Path) -> dict:
    return {name: _sha(Path(path)) for name, path in json.loads((folder/'sources.json').read_text()).items()}


def prepare(folder: Path, seal: bool = False) -> Experiment:
    if folder.resolve() != folder.absolute() or folder.resolve().parent.parent != ROOT.resolve():
        raise ValueError('请使用本地实验目录，不支持符号链接')
    for name in ('experiment.json', 'results.json', 'report.md', 'inputs.json', 'sources.json'):
        _sha(folder/name)
    files, attachments = {}, {}
    for name in ('scripts', 'attachments', 'outputs'):
        parent = folder/name
        if parent.is_symlink() or not parent.is_dir():
            raise ValueError('实验子目录无效')
        for path in sorted(parent.rglob('*')):
            if path.is_symlink():
                raise ValueError('实验目录不接受符号链接')
            if path.is_dir() or '__pycache__' in path.parts:
                continue
            if name == 'attachments':
                if (path.parent != parent or path.suffix not in ('.csv', '.json', '.md', '.txt')
                        or path.name.startswith('.') or path.stat().st_size > 200_000):
                    raise ValueError('附件仅支持单层、单个不超过 200 KB 的公开文本')
                attachments[path.name] = path.read_text(encoding='utf-8')
            files[str(path.relative_to(folder))] = _sha(path)
    if not any(name.startswith('scripts/') for name in files):
        raise ValueError('请在 scripts 中留存复现实验的脚本')
    inputs = _inputs(folder)
    if not inputs or inputs != json.loads((folder/'inputs.json').read_text()):
        raise ValueError('输入摘要与建档时不符')
    meta = json.loads((folder/'experiment.json').read_text())
    if meta.get('id') != folder.name or meta.get('topic_id') != folder.parent.name:
        raise ValueError('课题或实验编号与目录不一致')
    manifest = folder/'manifest.json'
    if manifest.is_symlink():
        raise ValueError('清单路径无效')
    old = json.loads(manifest.read_text()) if manifest.is_file() else None
    if not old and not seal:
        raise ValueError('请先封存实验')
    revision = old['revision'] if old else subprocess.check_output(
        ['git', 'rev-parse', 'HEAD'], text=True).strip()
    obj = Experiment(**meta, inputs=inputs, files=files, revision=revision,
                     results=json.loads((folder/'results.json').read_text()),
                     report=(folder/'report.md').read_text(), attachments=attachments)
    payload = dumps(obj.model_dump(mode='json')).encode()
    if len(payload) > 2_000_000:
        raise ValueError('结果及附件超过 2 MB，原始文件请放入 outputs')
    current = dict(revision=revision, digest=hashlib.sha256(payload).hexdigest(),
                   local={n: _sha(folder/n) for n in ('experiment.json', 'results.json', 'report.md',
                                                      'sources.json', 'inputs.json')}, files=files)
    if old is None:
        _write(manifest, current)
    elif current != old:
        raise ValueError('实验封存后发生变化，请另建实验')
    return obj


def main(argv: list[str] | None = None) -> None:
    parser = ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='action', required=True)
    new = commands.add_parser('init')
    new.add_argument('topic')
    new.add_argument('--title', required=True)
    new.add_argument('--input', type=Path, action='append', required=True)
    for key in ('seal', 'verify', 'publish'):
        commands.add_parser(key).add_argument('folder', type=Path)
    commands.add_parser('list').add_argument('topic')
    show = commands.add_parser('show')
    show.add_argument('topic')
    show.add_argument('id')
    args = parser.parse_args(argv)
    store = None
    try:
        if args.action == 'init':
            print(initialize(args.topic, args.title, args.input))
            return
        if args.action in ('seal', 'verify', 'publish'):
            obj = prepare(args.folder, seal=args.action == 'seal')
            if args.action != 'publish':
                print(dumps(dict(id=obj.id, verified=True, attachments=list(obj.attachments))))
                return
        store = PostgreSQLStore(read_only=args.action != 'publish')
        service = Experiments(store)
        if args.action == 'publish':
            result = service.publish(obj)
        elif args.action == 'list':
            result = service.list(args.topic)
        else:
            result = service.read(args.topic, args.id)
        print(dumps(result))
    except (ValueError, RuntimeError, KeyError, OSError, TypeError, subprocess.CalledProcessError) as exc:
        parser.error(str(exc))
    finally:
        if store:
            store.close()


if __name__ == '__main__':
    main()
