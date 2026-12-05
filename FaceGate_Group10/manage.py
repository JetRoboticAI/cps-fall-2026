"""Start/stop this project's web server and private local MQTT broker."""
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import time
import urllib.request

ROOT = Path(__file__).resolve().parent
DATA = ROOT / 'data'
DATA.mkdir(exist_ok=True)


def pid_for(name):
    try:
        pid = int((DATA / f'{name}.pid').read_text())
        command = Path(f'/proc/{pid}/cmdline').read_bytes()
        expected = b'gunicorn' if name == 'web' else b'mosquitto'
        cwd = Path(f'/proc/{pid}/cwd').resolve()
        return pid if expected in command and cwd == ROOT else None
    except (OSError, ValueError):
        return None


def stop(name):
    pid = pid_for(name)
    if pid:
        os.kill(pid, signal.SIGTERM)
        for _ in range(80):
            if not pid_for(name):
                break
            time.sleep(.1)
        else:
            raise RuntimeError(f'{name} is still stopping. Retry shortly.')
    (DATA / f'{name}.pid').unlink(missing_ok=True)


def start():
    if pid_for('web'):
        print('FaceGate is already running: http://127.0.0.1:8080')
        return
    env = os.environ.copy()
    env.setdefault('UNIFACE_CACHE_DIR', str(ROOT / 'models'))
    env.setdefault('DATABASE_PATH', str(DATA / 'faces.sqlite3'))
    host = env.get('MQTT_HOST', '127.0.0.1')
    port = int(env.get('MQTT_PORT', '1883'))
    if host == '127.0.0.1' and port == 1883 and not pid_for('broker'):
        with socket.socket() as sock:
            if sock.connect_ex((host, port)) == 0:
                raise RuntimeError('Port 1883 is occupied by another broker. Configure MQTT_PORT or stop that broker.')
        binary = ROOT / '.broker/root/usr/sbin/mosquitto'
        if not binary.is_file():
            raise RuntimeError('Local broker missing. Run: sh run.sh setup')
        broker_env = env.copy()
        broker_env['LD_LIBRARY_PATH'] = str(ROOT / '.broker/root/usr/lib/aarch64-linux-gnu') + ':' + env.get('LD_LIBRARY_PATH', '')
        with (DATA / 'mqtt.log').open('a') as log:
            child = subprocess.Popen([str(binary), '-c', str(ROOT / 'mosquitto.conf')],
                                     cwd=ROOT, env=broker_env, stdout=log, stderr=log, start_new_session=True)
        (DATA / 'broker.pid').write_text(str(child.pid))
        time.sleep(.5)
        if child.poll() is not None:
            raise RuntimeError('Broker failed. See data/mqtt.log')
    command = [str(ROOT / '.venv/bin/gunicorn'), '--bind', '127.0.0.1:8080',
               '--workers', '1', '--threads', '4', '--timeout', '180',
               '--pid', str(DATA / 'web.pid'), '--access-logfile', str(DATA / 'access.log'),
               '--error-logfile', str(DATA / 'web.log'), 'app:create_app()']
    (DATA / 'web.pid').unlink(missing_ok=True)
    with (DATA / 'web.log').open('a') as log:
        child = subprocess.Popen(command, cwd=ROOT, env=env, stdout=log, stderr=log, start_new_session=True)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for _ in range(90):
        if child.poll() is not None:
            raise RuntimeError('Web server failed. See data/web.log')
        try:
            with opener.open('http://127.0.0.1:8080/health', timeout=1) as response:
                if response.status == 200:
                    print('FaceGate is ready: http://127.0.0.1:8080')
                    print('Stop: sh run.sh stop | Status: sh run.sh status')
                    return
        except OSError:
            pass
        time.sleep(.5)
    raise RuntimeError('Startup is taking longer than expected. Check data/web.log.')


if __name__ == '__main__':
    os.chdir(ROOT)
    action = sys.argv[1] if len(sys.argv) > 1 else 'start'
    try:
        if action == 'start':
            start()
        elif action == 'stop':
            stop('web')
            stop('broker')
            print('Stopped. User data and models are preserved.')
        elif action == 'restart':
            stop('web')
            start()
        elif action == 'status':
            for name in ('web', 'broker'):
                print(f'{name}: {pid_for(name) or "stopped"}')
        elif action == 'logs':
            for name in ('web.log', 'mqtt.log'):
                print(f'--- {name} ---')
                file = DATA / name
                print('\n'.join(file.read_text().splitlines()[-25:]) if file.exists() else 'No log yet.')
        else:
            raise RuntimeError('Usage: sh run.sh [setup|start|stop|restart|status|logs]')
    except (RuntimeError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)
