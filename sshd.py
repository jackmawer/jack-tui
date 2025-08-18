#!/usr/bin/env python3
"""
ssh_textual_server.py

- Runs a Textual TUI over SSH.
- Applies initial PTY size before starting the app.
- Handles live window-change resizing.
- Loads host key from file (ed25519 preferred, rsa fallback).
- Robust to disconnects and errors.
- AUTH_MODE: "none" (no prompt), "password" (prompt), "publickey" (client key).
"""

import os
import pty
import socket
import struct
import fcntl
import termios
import threading
import traceback
import paramiko
import signal
import sys
from typing import Optional
import datetime

# ==========================
# CONFIG
# ==========================
HOST = "0.0.0.0"
PORT = 2222

# Textual entrypoint (adjust)
APP_CMD = ["python", "main.py"]

# Host key files
HOST_ED25519_KEY = os.environ.get("SSH_HOST_ED25519_KEY", "./ssh_host_ed25519_key")
HOST_RSA_KEY = os.environ.get("SSH_HOST_RSA_KEY", "./ssh_host_rsa_key")

# AUTH_MODE: "none" | "password" | "publickey"
# - "none": accept SSH 'none' (no prompt) — INSECURE: anyone can connect
# - "password": accept any password (demo)
# - "publickey": accept any public key the client presents (replace with whitelist in prod)
AUTH_MODE = os.environ.get("AUTH_MODE", "none")
# ==========================

def log(msg: str):
     timestamp = datetime.datetime.now().isoformat()
     print(f"[{timestamp}] {msg}", file=sys.stderr)

def load_host_key() -> paramiko.PKey:
    # Try files first, then fall back to trying to use the variable as a key
    if os.path.exists(HOST_ED25519_KEY):
        try:
            return paramiko.Ed25519Key.from_private_key_file(HOST_ED25519_KEY)
        except Exception:
            traceback.print_exc()
    elif HOST_ED25519_KEY:
        try:
            import io
            return paramiko.Ed25519Key.from_private_key(io.StringIO(HOST_ED25519_KEY))
        except Exception:
            traceback.print_exc()

    if os.path.exists(HOST_RSA_KEY):
        try:
            return paramiko.RSAKey.from_private_key_file(HOST_RSA_KEY)
        except Exception:
            traceback.print_exc()
    elif HOST_RSA_KEY:
        try:
            import io
            return paramiko.RSAKey.from_private_key(io.StringIO(HOST_RSA_KEY))
        except Exception:
            traceback.print_exc()

    sys.stderr.write("WARNING: No host key file or variable found; generating ephemeral RSA key\n")
    return paramiko.RSAKey.generate(2048)


HOST_KEY = load_host_key()


def set_winsize(fd: int, rows: int, cols: int) -> None:
    try:
        winsize = struct.pack("HHHH", int(rows), int(cols), 0, 0)
        fcntl.ioctl(fd, termios.TIOCSWINSZ, winsize)
    except Exception:
        traceback.print_exc()


class SSHServer(paramiko.ServerInterface):
    def __init__(self):
        super().__init__()
        self.term: str = "xterm-256color"
        self.initial_rows: int = 24
        self.initial_cols: int = 80
        self._pty_event = threading.Event()
        self._shell_event = threading.Event()
        self.master_fd: Optional[int] = None

    # Advertise allowed auth methods to the client
    def get_allowed_auths(self, username):
        if AUTH_MODE == "none":
            return "none"
        if AUTH_MODE == "publickey":
            return "publickey"
        return "password"

    # 'none' auth handler
    def check_auth_none(self, username):
        if AUTH_MODE == "none":
            return paramiko.AUTH_SUCCESSFUL
        return paramiko.AUTH_FAILED

    # password handler (demo: accept any username/password if AUTH_MODE == "password")
    def check_auth_password(self, username, password):
        if AUTH_MODE == "password" and username is not None:
            return paramiko.AUTH_SUCCESSFUL
        return paramiko.AUTH_FAILED

    # publickey handler (demo: accept any provided key if AUTH_MODE == 'publickey')
    def check_auth_publickey(self, username, key):
        if AUTH_MODE == "publickey":
            return paramiko.AUTH_SUCCESSFUL
        return paramiko.AUTH_FAILED

    def check_channel_request(self, kind, chanid):
        return (
            paramiko.OPEN_SUCCEEDED
            if kind == "session"
            else paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED
        )

    def check_channel_pty_request(self, channel, term, width, height, pixelwidth, pixelheight, modes):
        try:
            self.term = term.decode("utf-8", errors="replace") if isinstance(term, (bytes, bytearray)) else str(term)
        except Exception:
            self.term = "xterm-256color"
        try:
            self.initial_cols = max(1, int(width))
            self.initial_rows = max(1, int(height))
        except Exception:
            self.initial_cols, self.initial_rows = 80, 24
        self._pty_event.set()
        return True

    def check_channel_shell_request(self, channel):
        self._shell_event.set()
        return True

    def check_channel_exec_request(self, channel, command):
        self._shell_event.set()
        return True

    def check_channel_window_change_request(self, channel, width, height, pixelwidth, pixelheight):
        if self.master_fd is not None:
            try:
                set_winsize(self.master_fd, int(height), int(width))
            except Exception:
                traceback.print_exc()
        return True

    def wait_for_pty_and_shell(self, timeout: float = 5.0):
        self._pty_event.wait(timeout=timeout)
        self._shell_event.wait(timeout=timeout)


def bridge_pty_to_chan(master_fd: int, chan: paramiko.Channel):
    try:
        while True:
            try:
                data = os.read(master_fd, 4096)
            except OSError:
                break
            if not data:
                break
            try:
                chan.sendall(data)
            except Exception:
                break
    finally:
        try:
            chan.shutdown_write()
        except Exception:
            pass


def bridge_chan_to_pty(master_fd: int, chan: paramiko.Channel):
    try:
        while True:
            try:
                data = chan.recv(4096)
            except Exception:
                break
            if not data:
                break
            try:
                os.write(master_fd, data)
            except Exception:
                break
    finally:
        pass


def handle_client(client_sock: socket.socket):
    try:
        client_addr = client_sock.getpeername()
    except Exception:
        client_addr = ("unknown", 0)

    log(f"Incoming connection from {client_addr[0]}:{client_addr[1]}")
    
    transport = None
    chan = None
    master_fd = None
    pid = None

    try:
        transport = paramiko.Transport(client_sock)
        transport.add_server_key(HOST_KEY)
        server = SSHServer()

        # Connection logging
        # Wrap auth check logging
        original_check_auth_none = server.check_auth_none
        original_check_auth_password = server.check_auth_password
        original_check_auth_publickey = server.check_auth_publickey

        def log_none(username):
            result = original_check_auth_none(username)
            log(f"Auth none for '{username}': {'SUCCESS' if result == paramiko.AUTH_SUCCESSFUL else 'FAIL'}")
            return result

        def log_password(username, password):
            result = original_check_auth_password(username, password)
            log(f"Auth password for '{username}': {'SUCCESS' if result == paramiko.AUTH_SUCCESSFUL else 'FAIL'}")
            return result

        def log_publickey(username, key):
            result = original_check_auth_publickey(username, key)
            log(f"Auth publickey for '{username}': {'SUCCESS' if result == paramiko.AUTH_SUCCESSFUL else 'FAIL'}")
            return result
            
        server.check_auth_none = log_none
        server.check_auth_password = log_password
        server.check_auth_publickey = log_publickey

        try:
            transport.start_server(server=server)
        except paramiko.SSHException:
            log(f"SSH negotiation failed for {client_addr[0]}:{client_addr[1]}")
            return

        chan = transport.accept(20)
        if chan is None:
            log(f"No channel opened for {client_addr[0]}:{client_addr[1]}")
            return

        server.wait_for_pty_and_shell(timeout=5.0)
        log(f"Session started for {client_addr[0]}:{client_addr[1]}")

        sync_r, sync_w = os.pipe()

        pid, master_fd = pty.fork()

        if pid == 0:
            # Child: wait until parent sets winsize, then exec app
            try:
                os.close(sync_w)
                os.environ["TERM"] = server.term
                os.read(sync_r, 1)
                os.close(sync_r)
                signal.signal(signal.SIGINT, signal.SIG_DFL)
                signal.signal(signal.SIGTERM, signal.SIG_DFL)
                os.execvp(APP_CMD[0], APP_CMD)
            except Exception:
                traceback.print_exc()
                os._exit(1)

        # Parent
        os.close(sync_r)
        server.master_fd = master_fd
        set_winsize(master_fd, server.initial_rows, server.initial_cols)
        try:
            os.write(sync_w, b"\x00")
        finally:
            try:
                os.close(sync_w)
            except Exception:
                pass

        t1 = threading.Thread(target=bridge_pty_to_chan, args=(master_fd, chan), daemon=True)
        t2 = threading.Thread(target=bridge_chan_to_pty, args=(master_fd, chan), daemon=True)
        t1.start()
        t2.start()

        while True:
            if chan.closed or chan.exit_status_ready():
                try:
                    os.kill(pid, signal.SIGTERM)
                except Exception:
                    pass
                break
            try:
                ended_pid, status = os.waitpid(pid, os.WNOHANG)
                if ended_pid == pid:
                    try:
                        exit_code = os.waitstatus_to_exitcode(status)
                    except Exception:
                        exit_code = 0
                    try:
                        chan.send_exit_status(exit_code)
                    except Exception:
                        pass
                    break
            except ChildProcessError:
                break
            except Exception:
                pass
            try:
                paramiko.util.sleep(0.05)
            except Exception:
                pass

    except Exception:
        traceback.print_exc()
    finally:
        for fd in (master_fd,):
            if isinstance(fd, int):
                try:
                    os.close(fd)
                except Exception:
                    pass
        if chan is not None:
            try:
                chan.close()
            except Exception:
                pass
        if transport is not None:
            try:
                transport.close()
            except Exception:
                pass
        log(f"Connection closed for {client_addr[0]}:{client_addr[1]}")
        try:
            client_sock.close()
        except Exception:
            pass


def main():
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((HOST, PORT))
    sock.listen(100)
    print(f"SSH server listening on {HOST}:{PORT}", file=sys.stderr)

    while True:
        try:
            client, addr = sock.accept()
        except Exception:
            traceback.print_exc()
            continue
        threading.Thread(target=handle_client, args=(client,), daemon=True).start()


if __name__ == "__main__":
    main()
