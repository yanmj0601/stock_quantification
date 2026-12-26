"""冻结按版本划分的报告。按列保存单股，单次读取无需解压全市场。"""
import gzip
import json
from pathlib import Path
import zipfile

import numpy as np

from evoquant.research.inputs import digest, save
from .control import Journal, key
from .chart import training_candles
from .data import DEFAULT_ROOT, Panel
from .timing import Replay


def archive(folder: Path, report: dict, panel: Panel | None, replay: Replay | None) -> str:
    folder.mkdir(parents=True, exist_ok=True)
    if replay:
        if panel is None:
            raise ValueError('逐股产物必须带有训练行情')
        with zipfile.ZipFile(folder / 'stocks.zip', 'x', compression=zipfile.ZIP_DEFLATED,
                             compresslevel=1) as out:
            for j, fills in enumerate(replay.fills):
                array = np.stack([replay.equity[:, j], replay.exposure[:, j],
                                  panel.close.values[:, j]], axis=1).astype('<f8')
                # 排除压缩时间，重复执行时可逐字节复核所有股票文件。
                for ext, data in (('bin', array.tobytes()),
                                  ('json', json.dumps(fills, ensure_ascii=False, allow_nan=False))):
                    out.writestr(zipfile.ZipInfo(f'{j}.{ext}'), data,
                                 compress_type=zipfile.ZIP_DEFLATED, compresslevel=1)
    payload = json.dumps(report, allow_nan=False, ensure_ascii=False).encode()
    (folder / 'report.gz').write_bytes(gzip.compress(payload, compresslevel=2, mtime=0))
    manifest = {p.name: digest(p) for p in folder.iterdir() if p.is_file()}
    save(folder / 'hashes.json', manifest)
    return digest(folder / 'hashes.json')


def read_round(log: Journal, name: str, version: str, symbol: str | None = None) -> dict:
    s = log.raw(name)
    row = next((r for r in s['rounds'] if r['version'] == version), None)
    if not row:
        raise KeyError('没有已完成的实验版本')
    folder = log.folder(name) / key(version)
    try:
        manifest = folder / 'hashes.json'
        if digest(manifest) != row['artifact']:
            raise RuntimeError('报告清单已变化')
        hashes = json.loads(manifest.read_bytes())
        path = folder / 'report.gz'
        if hashes[path.name] != digest(path):
            raise RuntimeError('报告校验失败')
        report = json.loads(gzip.decompress(path.read_bytes()))
        if symbol is None:
            return report
        if symbol not in report.get('symbols', []):
            raise KeyError('未找到该训练股')
        j = report['symbols'].index(symbol)
        stocks = folder / 'stocks.zip'
        if hashes[stocks.name] != digest(stocks):
            raise RuntimeError('逐股文件校验失败')
        with zipfile.ZipFile(stocks) as file:
            values = np.frombuffer(file.read(f'{j}.bin'), dtype='<f8').reshape(-1, 3)
            draw = 1 - values[:, 0] / np.maximum.accumulate(np.r_[1., values[:, 0]])[1:]
            curve = [dict(session=r['session'], equity=m, exposure=w, drawdown=d,
                          close=p if np.isfinite(p) else None)
                     for r, (m, w, p), d in zip(report['curve'], values, draw, strict=True)]
            if report.get('snapshot', s['snapshot']) != s['snapshot'] or report.get('version', version) != version:
                raise RuntimeError('报告与课题版本或训练快照不一致')
            return dict(symbol=symbol, version=version, fills=json.loads(file.read(f'{j}.json')),
                        curve=curve, candles=training_candles(DEFAULT_ROOT, s['snapshot'], symbol, curve))
    except FileNotFoundError as exc:
        raise KeyError('缺少冻结报告') from exc
