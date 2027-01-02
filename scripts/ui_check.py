"""Run the dashboard logic smoke test with a disposable local API and worker."""
from pathlib import Path
import os
import socket
import subprocess
import sys
import tempfile
import time
import httpx

def main():
    root = Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory() as temporary:
        env = {**os.environ, "AGENTKERNEL_DB": str(Path(temporary) / "ui.db")}
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        base = f"http://127.0.0.1:{port}"
        processes = []
        try:
            for args in [["-m", "agentkernel", "--port", str(port)],
                         ["-m", "agentkernel.worker", "--id", "ui-check"]]:
                processes.append(subprocess.Popen([sys.executable, *args], cwd=root, env=env,
                                                  stdout=subprocess.DEVNULL))
            with httpx.Client(timeout=1, trust_env=False) as client:
                for _ in range(60):
                    try:
                        if client.get(base + "/api/v1/health/ready").is_success:
                            break
                    except httpx.RequestError:
                        pass
                    time.sleep(.1)
                else:
                    raise RuntimeError("Local API did not become ready")
            subprocess.run(["node", "tests/ui-smoke.cjs"], cwd=root,
                           env={**env, "BASE_URL": base, "TEST_PYTHON": sys.executable}, check=True, timeout=90)
        finally:
            for process in processes:
                if process.poll() is None:
                    process.terminate()
            for process in processes:
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()

if __name__ == "__main__":
    main()
