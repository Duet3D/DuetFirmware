# pyright: strict
"""A Renode process, driven through its monitor socket.

Every command waits for the monitor's prompt before returning, and `emulation RunFor` only returns
once the emulated time has passed, so a test is a deterministic sequence of commands: nothing runs
between them, and the same commands always give the same result."""

from __future__ import annotations

import os
import re
import shutil
import socket
import subprocess
import time
from pathlib import Path
from types import TracebackType

# The monitor's prompt is the current machine's name (or "monitor") in brackets
_PROMPT = re.compile(rb'\n\r?\((?P<context>[^()\r\n]+)\) $')
# Telnet option negotiation that Renode sends when a client connects
_TELNET = re.compile(rb'\xff[\xfb-\xfe].')
_ERROR = re.compile(r'^(There was an error executing command|Errors during compilation|Could not find|No such command|'
                    r'Parameters did not match|.*does not provide a field, method or property)', re.MULTILINE)


class RenodeError(Exception):
    """A monitor command failed."""


def find_renode() -> Path:
    """The renode executable: $RENODE, then /opt/renode, then the PATH."""
    candidates = [os.environ.get('RENODE'), '/opt/renode/renode', shutil.which('renode')]
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return Path(candidate)
    raise RenodeError('Renode not found: install it in /opt/renode or set $RENODE')


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return int(s.getsockname()[1])


class Renode:
    """A headless Renode instance. Its own log (everything it prints) goes to `log_path`."""

    def __init__(self, log_path: Path, renode: Path | None = None, timeout: float = 600):
        self.log_path = log_path
        self.timeout = timeout
        self.context = 'monitor'
        port = _free_port()
        self._log = log_path.open('wb')
        self._process = subprocess.Popen(
            [str(renode or find_renode()), '--disable-gui', '--plain', '--hide-log', '--port', str(port)],
            stdin=subprocess.DEVNULL, stdout=self._log, stderr=subprocess.STDOUT)
        self._socket = self._connect(port)
        self._read_to_prompt()

    def _connect(self, port: int) -> socket.socket:
        deadline = time.monotonic() + 60
        while True:
            try:
                connection = socket.create_connection(('127.0.0.1', port))
                connection.settimeout(self.timeout)
                return connection
            except OSError:
                if self._process.poll() is not None:
                    raise RenodeError(f'Renode exited with code {self._process.returncode}; see {self.log_path}')
                if time.monotonic() > deadline:
                    raise RenodeError(f'Renode did not open its monitor port; see {self.log_path}')
                time.sleep(0.1)

    def _read_to_prompt(self) -> str:
        received = b''
        while True:
            try:
                data = self._socket.recv(65536)
            except TimeoutError:
                raise RenodeError(f'Renode did not answer within {self.timeout}s; see {self.log_path}') from None
            if not data:
                raise RenodeError(f'Renode closed the monitor connection; see {self.log_path}')
            received += data
            match = _PROMPT.search(received)
            if match:
                self.context = match['context'].decode()
                return _TELNET.sub(b'', received[:match.start()]).decode(errors='replace')

    def execute(self, command: str, check: bool = True) -> str:
        """Run one monitor command and return what it printed."""
        if '\n' in command:
            raise ValueError('one command at a time')
        self._socket.sendall(command.encode() + b'\n')
        output = self._read_to_prompt()
        # The monitor echoes the command before its output
        echo, _, output = output.partition('\n')
        if echo.strip() != command.strip():
            output = echo + '\n' + output
        output = output.replace('\r', '').strip()
        if check and _ERROR.search(output):
            raise RenodeError(f'{command}\n{output}')
        return output

    def value(self, command: str) -> int:
        """Run a command that prints a number, and return it."""
        output = self.execute(command)
        try:
            return int(output.split()[-1], 0)
        except (ValueError, IndexError):
            raise RenodeError(f'{command} printed {output!r}, not a number') from None

    def close(self) -> None:
        if self._process.poll() is None:
            try:
                self._socket.sendall(b'quit\n')
                self._process.wait(10)
            except (OSError, subprocess.TimeoutExpired):
                self._process.kill()
                self._process.wait()
        self._socket.close()
        self._log.close()

    def __enter__(self) -> Renode:
        return self

    def __exit__(self, exc_type: type[BaseException] | None, exc: BaseException | None,
                 traceback: TracebackType | None) -> None:
        self.close()
