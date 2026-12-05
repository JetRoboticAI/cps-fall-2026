"""Prepare Python dependencies and an unprivileged Mosquitto on Raspberry Pi OS."""
from pathlib import Path
import subprocess
import urllib.request
import hashlib
import tarfile
import tempfile
import venv
import shutil

ROOT = Path(__file__).resolve().parent
MESH_SHA256 = '64184e229b263107bc2b804c6625db1341ff2bb731874b0bcc2fe6544e0bc9ff'
PIGPIO_SHA256 = 'c5337c0b7ae888caf0262a6f476af0e2ab67065f7650148a0b21900b8d1eaed7'


def prepare_servo(root=ROOT):
    """Build the pinned driver locally; starting it still requires explicit sudo."""
    servo = root / '.servo'
    if (servo / 'pigpiod').is_file() and (servo / 'pigpio.py').is_file():
        return
    if not shutil.which('make') or not shutil.which('gcc'):
        raise RuntimeError('Servo setup needs make and gcc. Install build-essential, then rerun setup.')
    servo.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as temporary:
        archive = Path(temporary) / 'pigpio-v79.tar.gz'
        urllib.request.urlretrieve('https://github.com/joan2937/pigpio/archive/refs/tags/v79.tar.gz', archive)
        if hashlib.sha256(archive.read_bytes()).hexdigest() != PIGPIO_SHA256:
            raise RuntimeError('pigpio source checksum mismatch.')
        with tarfile.open(archive) as source:
            for member in source.getmembers():
                parts = Path(member.name).parts
                if not member.isfile() or len(parts) < 2:
                    continue
                relative = Path(*parts[1:])
                if relative.is_absolute() or '..' in relative.parts:
                    raise RuntimeError('Unsafe path in pigpio archive.')
                target = servo / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(source.extractfile(member).read())
    subprocess.run(['make', '-j2', 'pigpiod', 'pigs'], cwd=servo, check=True)


def main():
    python = ROOT / '.venv/bin/python'
    if not python.exists():
        venv.create(ROOT / '.venv', with_pip=True)
    subprocess.run([str(python), '-m', 'pip', 'install', '-r', str(ROOT / 'requirements.txt')], check=True)
    packages = ROOT / '.broker/packages'
    packages.mkdir(parents=True, exist_ok=True)
    if not (ROOT / '.broker/root/usr/sbin/mosquitto').exists():
        subprocess.run(['apt-get', 'download', 'mosquitto', 'mosquitto-clients', 'libmosquitto1',
                        'libdlt2', 'libwebsockets19t64'], cwd=packages, check=True)
        for package in packages.glob('*.deb'):
            subprocess.run(['dpkg-deb', '-x', str(package), str(ROOT / '.broker/root')], check=True)
    # Both the mesh runtime and model are served locally: no CDN requests at runtime.
    vendor = ROOT / 'static/vendor/mediapipe'
    if not (vendor / 'vision_bundle.mjs').exists():
        vendor.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory() as temporary:
            archive = Path(temporary) / 'vision.tgz'
            urllib.request.urlretrieve('https://registry.npmjs.org/@mediapipe/tasks-vision/-/tasks-vision-1.2.2.tgz', archive)
            with tarfile.open(archive) as tar:
                for item in tar.getmembers():
                    if item.name == 'package/vision_bundle.mjs' or item.name.startswith('package/wasm/'):
                        if item.isfile():
                            target = vendor / Path(item.name).relative_to('package')
                            target.parent.mkdir(parents=True, exist_ok=True)
                            target.write_bytes(tar.extractfile(item).read())
    model = ROOT / 'models/face_landmarker.task'
    model.parent.mkdir(exist_ok=True)
    if not model.exists():
        temporary = model.with_suffix('.download')
        urllib.request.urlretrieve('https://storage.googleapis.com/mediapipe-models/face_landmarker/face_landmarker/float16/1/face_landmarker.task', temporary)
        temporary.replace(model)
    if hashlib.sha256(model.read_bytes()).hexdigest() != MESH_SHA256:
        raise RuntimeError('Mesh model checksum mismatch. Remove models/face_landmarker.task and retry setup.')
    prepare_servo()
    print('Setup complete. Run: sh run.sh start')


if __name__ == '__main__':
    main()
