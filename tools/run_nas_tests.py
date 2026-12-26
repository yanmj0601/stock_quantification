# /// script
# requires-python = ">=3.11"
# dependencies = ["paramiko>=3.5,<6"]
# ///
"""将当前源码的后端测试送到 NAS，使用临时独立的 PostgreSQL。"""
import hashlib
import logging
from pathlib import Path
import re
import shlex
import subprocess
import tarfile
from tempfile import TemporaryDirectory
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
LOGGER = logging.getLogger(__name__)


def pack_source(root: Path, output: Path) -> None:
    """只上传测试所需文件，不带本机配置、缓存、研究数据或符号链接。"""
    root = root.resolve()
    with tarfile.open(output, 'w:gz') as archive:
        for pattern in ('pyproject.toml', 'src/evoquant/**/*.py', 'tests/**/*.py', 'tools/*.py',
                        'docs/sql/初始化.sql', 'configs/strategies/*.json'):
            for path in sorted(root.glob(pattern)):
                if path.is_file() and path.resolve() == path:
                    archive.add(path, arcname=path.relative_to(root), recursive=False)


def dependencies(work: Path) -> str:
    """锁定依赖未变时，复用 NAS 上的测试镜像。"""
    dockerfile = (ROOT/'deploy/Dockerfile.test').read_bytes()
    packages = subprocess.check_output(
        ['uv', 'export', '--locked', '--extra', 'dev', '--no-emit-project', '--no-header', '--no-annotate'],
        cwd=ROOT,
    )
    (work/'Dockerfile').write_bytes(dockerfile)
    (work/'requirements.txt').write_bytes(packages)
    return 'evoquant-pytest:' + hashlib.sha256(dockerfile + packages).hexdigest()[:18]


def run_tests(work: Path) -> None:
    import paramiko

    image = dependencies(work)
    settings = (ROOT.parent/'NAS登录信息.md').read_text()
    values = dict(re.findall(r'^\|\s*([^|]+?)\s*\|\s*`([^`]+)`\s*\|', settings, re.M))
    password = values['密码']
    tag = uuid4().hex
    remote = f'/tmp/evoquant-test-{tag}'
    client = paramiko.SSHClient()
    client.load_system_host_keys()

    def execute(command: str, *, sudo: bool = False, upload: Path | None = None) -> str:
        if sudo:
            command = 'sudo -S -p "" sh -c ' + shlex.quote(command)
        with client.get_transport().open_session(timeout=15) as channel:
            channel.settimeout(750)
            channel.set_combine_stderr(True)
            channel.exec_command(command)
            if sudo:
                channel.sendall((password+'\n').encode())
            if upload:
                with upload.open('rb') as source:
                    while chunk := source.read(1024*1024):
                        channel.sendall(chunk)
            channel.shutdown_write()
            output = channel.makefile('rb').read().decode(errors='replace').strip()
            status = channel.recv_exit_status()
        if status:
            raise RuntimeError(f'NAS 命令退出码 {status}\n{output[-5000:]}')
        return output

    def send(path: Path) -> str:
        destination = f'{remote}/{path.name}'
        with path.open('rb') as stream:
            checksum = hashlib.file_digest(stream, 'sha256').hexdigest()
        execute(f"umask 077; cat > {destination} && echo '{checksum}  {destination}' | sha256sum -c -",
                upload=path)
        return destination

    try:
        client.connect(values['NAS 地址'], port=int(values['SSH 端口']), username=values['用户名'],
                       password=password, timeout=10, banner_timeout=10, auth_timeout=10,
                       allow_agent=False, look_for_keys=False)
        client.get_transport().set_keepalive(10)
        execute(f'mkdir -m 700 {remote}')
        try:
            cached = execute(f'docker image inspect {image} >/dev/null 2>&1 && echo yes || echo no',
                             sudo=True)
            if cached != 'yes':
                LOGGER.info('本机准备测试依赖镜像 %s', image)
                subprocess.run(['docker', 'build', '--platform', 'linux/amd64', '-t', image, str(work)],
                               check=True, timeout=900)
                package = work/'image.tar'
                subprocess.run(['docker', 'save', '-o', str(package), image], check=True, timeout=180)
                LOGGER.info('向 NAS 传输测试镜像并核对摘要')
                execute('docker load -i ' + send(package), sudo=True)
            source = work/'source.tar.gz'
            pack_source(ROOT, source)
            archive = send(source)
            script = (ROOT/'deploy/run_nas_tests.sh').read_text()
            LOGGER.info('NAS 正在运行后端全量测试 %s', tag[:8])
            result = execute('timeout -k 30 600 sh -c ' + shlex.quote(script)
                             + f' nas-tests {tag} {image} {archive}', sudo=True)
            LOGGER.info('%s', result)
        finally:
            execute(f'rm -f {remote}/source.tar.gz {remote}/image.tar && rmdir {remote}')
    except (OSError, paramiko.SSHException) as exc:
        raise RuntimeError(f'NAS 连接或传输失败，请检查 SSH 主机密钥、权限和网络 ({type(exc).__name__})') from None
    finally:
        client.close()


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO, format='%(message)s')
    logging.getLogger('paramiko').setLevel(logging.CRITICAL)
    with TemporaryDirectory(prefix='evoquant-tests-') as directory:
        run_tests(Path(directory))
