import os
import shutil
import signal
import subprocess
import tempfile
import time
from pathlib import Path
from unittest import skipUnless

from django.test import SimpleTestCase


@skipUnless(os.name == "posix" and shutil.which("bash"), "Requires Bash on a POSIX system")
class DockerEntrypointTestCase(SimpleTestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.starts = self.root / "starts"
        self.backoff = self.root / "backoff"
        self.fixture = self.root / "fixture.sh"
        self.fixture.write_text(
            """
python() {
    printf '%s\\n' "$BASHPID" >> "$TEST_STARTS"
    if [[ "$TEST_MODE" = "backoff" || ! -e "$TEST_MARKER" ]]; then
        : > "$TEST_MARKER"
        return 17
    fi
    trap 'exit 0' TERM INT
    while true; do /bin/sleep 0.1 & wait "$!" || true; done
}
uvicorn() {
    trap 'exit 0' TERM INT
    while true; do /bin/sleep 0.1 & wait "$!" || true; done
}
sleep() {
    if [[ "$TEST_MODE" = "backoff" ]]; then
        printf '%s\\n' "$BASHPID" > "$TEST_BACKOFF"
        exec /bin/sleep 60
    fi
    exec /bin/sleep 0.05
}
"""
        )

    def start_entrypoint(self, mode):
        environment = os.environ.copy()
        environment.update({
            "BASH_ENV": str(self.fixture),
            "TEST_STARTS": str(self.starts),
            "TEST_BACKOFF": str(self.backoff),
            "TEST_MARKER": str(self.root / "marker"),
            "TEST_MODE": mode,
            "WAIT_FOR_IT_ADDRESS": "",
            "APPLY_MIGRATIONS": "False",
            "CREATE_SUPERUSER": "False",
            "PW_FOLDER_REFRESH_ENABLED": "True",
            "DEV_SERVER": "True",
        })
        entrypoint = Path(__file__).resolve().parents[2] / "docker-entrypoint.sh"
        process = subprocess.Popen(
            ["bash", str(entrypoint)], env=environment,
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, start_new_session=True,
        )
        self.addCleanup(self.cleanup_process, process)
        return process

    @staticmethod
    def cleanup_process(process):
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL)
        process.communicate(timeout=5)

    def wait_for(self, condition):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if condition():
                return
            time.sleep(0.02)
        self.fail("Timed out waiting for entrypoint process")

    def assert_process_gone(self, process_id):
        with self.assertRaises(ProcessLookupError):
            os.kill(process_id, 0)

    def test_scheduler_restarts_and_stops_with_container(self):
        process = self.start_entrypoint("restart")
        self.wait_for(lambda: self.starts.exists() and len(self.starts.read_text().splitlines()) >= 2)
        scheduler_pid = int(self.starts.read_text().splitlines()[1])
        process.terminate()
        _, stderr = process.communicate(timeout=5)
        self.assertIn(b"exited with status 17; restarting in 60 seconds", stderr)
        self.assert_process_gone(scheduler_pid)

    def test_shutdown_interrupts_restart_backoff(self):
        process = self.start_entrypoint("backoff")
        self.wait_for(lambda: self.backoff.exists() and self.backoff.read_text().strip())
        backoff_pid = int(self.backoff.read_text())
        process.terminate()
        process.communicate(timeout=5)
        self.assert_process_gone(backoff_pid)