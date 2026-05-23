"""
- Maintain a pool of registered test runners.
- Accept commit hashes from the repository observer and route each one
  to an available runner.
- Heartbeat every runner; recover in-flight commits when a runner dies.
- Persist test output to disk under test_results/<commit_hash>.

Usage
-----
    python dispatcher.py [--host HOST] [--port PORT]
"""

import argparse
import os
import re
import socket
import socketserver
import threading
import time

import helpers

# How often the heartbeat thread wakes up (seconds)
HEARTBEAT_INTERVAL = 1

# How long to wait before retrying dispatch when no runner is free (seconds)
DISPATCH_RETRY_DELAY = 2

# How often the redistribution thread wakes up (seconds)
REDISTRIBUTE_INTERVAL = 5


# ---------------------------------------------------------------------------
# State container — attached to the server instance at startup
# ---------------------------------------------------------------------------


class DispatcherState:
    """Holds the mutable state shared between the server threads."""

    def __init__(self):
        self.runners = []  # list of {"host": str, "port": str}
        self.in_flight = {}  # commit_hash -> runner dict
        self.pending = []  # commit hashes awaiting a free runner
        self.alive = True  # set to False to stop background threads
        self._lock = threading.Lock()

    def register_runner(self, host, port):
        with self._lock:
            self.runners.append({"host": host, "port": str(port)})

    def remove_runner(self, runner):
        """Drop a dead runner and move its commit back to pending."""
        with self._lock:
            for commit, assigned in list(self.in_flight.items()):
                if assigned == runner:
                    del self.in_flight[commit]
                    self.pending.append(commit)
                    print("[dispatcher] re-queued commit %s after runner loss" % commit)
                    break
            if runner in self.runners:
                self.runners.remove(runner)

    def record_dispatch(self, commit_hash, runner):
        with self._lock:
            self.in_flight[commit_hash] = runner
            if commit_hash in self.pending:
                self.pending.remove(commit_hash)

    def record_result(self, commit_hash):
        with self._lock:
            self.in_flight.pop(commit_hash, None)


# ---------------------------------------------------------------------------
# Background workers
# ---------------------------------------------------------------------------


def _heartbeat_worker(state):
    """Ping every runner periodically; evict those that stop responding."""
    while state.alive:
        time.sleep(HEARTBEAT_INTERVAL)
        for runner in list(state.runners):
            try:
                reply = helpers.send_message(
                    runner["host"], int(runner["port"]), "ping"
                )
                if reply != "pong":
                    print(
                        "[dispatcher] unexpected ping reply from %s; evicting" % runner
                    )
                    state.remove_runner(runner)
            except socket.error:
                print("[dispatcher] runner %s unreachable; evicting" % runner)
                state.remove_runner(runner)


def _redistribute_worker(state):
    """Periodically retry any commits that lost their runner."""
    while state.alive:
        time.sleep(REDISTRIBUTE_INTERVAL)
        for commit in list(state.pending):
            print("[dispatcher] redistributing commit %s" % commit)
            _assign_commit(state, commit)


def _assign_commit(state, commit_hash):
    """
    Block until a free runner accepts *commit_hash*.
    Returns once the commit has been handed off.
    """
    while True:
        for runner in list(state.runners):
            try:
                reply = helpers.send_message(
                    runner["host"],
                    int(runner["port"]),
                    "runtest:%s" % commit_hash,
                )
                if reply == "OK":
                    state.record_dispatch(commit_hash, runner)
                    print("[dispatcher] assigned %s → %s" % (commit_hash, runner))
                    return
            except socket.error:
                pass  # heartbeat thread will evict this runner shortly
        time.sleep(DISPATCH_RETRY_DELAY)


# ---------------------------------------------------------------------------
# TCP server
# ---------------------------------------------------------------------------


class CIDispatcherServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    allow_reuse_address = True
    state = None  # DispatcherState, injected before serve_forever()


class RequestHandler(socketserver.BaseRequestHandler):
    """
    Wire protocol
    -------------
    status
        → "OK"
    register:<host>:<port>
        → "OK"
    dispatch:<commit_hash>
        → "OK"  or  "No runners registered"
    results:<commit_hash>:<byte_count>:<output>
        → "OK"
    """

    _CMD_RE = re.compile(r"(\w+)(:.+)?$")
    _BUF = 1024

    def handle(self):
        raw = self.request.recv(self._BUF).strip().decode("utf-8")
        match = self._CMD_RE.match(raw)
        if not match:
            self.request.sendall(b"ERR invalid command")
            return

        verb = match.group(1)
        payload = match.group(2)[1:] if match.group(2) else ""  # strip leading ":"
        state = self.server.state

        if verb == "status":
            self.request.sendall(b"OK")

        elif verb == "register":
            host, port = payload.split(":", 1)
            state.register_runner(host, port)
            print("[dispatcher] registered runner %s:%s" % (host, port))
            self.request.sendall(b"OK")

        elif verb == "dispatch":
            commit_hash = payload
            if not state.runners:
                self.request.sendall(b"No runners registered")
                return
            self.request.sendall(b"OK")
            # Assign on the handler thread; ThreadingMixIn keeps others free
            _assign_commit(state, commit_hash)

        elif verb == "results":
            # payload format: <commit_hash>:<byte_count>:<output>
            parts = payload.split(":", 2)
            commit_hash = parts[0]
            byte_count = int(parts[1])

            # Read any overflow that did not fit in the first recv()
            header_overhead = len(verb) + 1 + len(commit_hash) + 1 + len(parts[1]) + 1
            overflow = byte_count - (self._BUF - header_overhead)
            if overflow > 0:
                raw += self.request.recv(overflow).decode("utf-8")

            body = raw.split(":", 3)[3] if raw.count(":") >= 3 else ""

            state.record_result(commit_hash)
            os.makedirs("test_results", exist_ok=True)
            with open(os.path.join("test_results", commit_hash), "w") as fh:
                fh.write(body)
            print("[dispatcher] saved results for %s" % commit_hash)
            self.request.sendall(b"OK")

        else:
            self.request.sendall(b"ERR unknown command")


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def _parse_args():
    p = argparse.ArgumentParser(description="CI dispatcher service.")
    p.add_argument(
        "--host", default="localhost", help="Bind address (default: localhost)."
    )
    p.add_argument("--port", default=8888, type=int, help="Bind port (default: 8888).")
    return p.parse_args()


def run():
    args = _parse_args()
    state = DispatcherState()

    server = CIDispatcherServer((args.host, args.port), RequestHandler)
    server.state = state
    print("[dispatcher] listening on %s:%d" % (args.host, args.port))

    heartbeat = threading.Thread(target=_heartbeat_worker, args=(state,), daemon=True)
    redistributor = threading.Thread(
        target=_redistribute_worker, args=(state,), daemon=True
    )
    heartbeat.start()
    redistributor.start()

    try:
        server.serve_forever()
    except (KeyboardInterrupt, Exception):
        state.alive = False
        heartbeat.join(timeout=2)
        redistributor.join(timeout=2)
        print("[dispatcher] shut down.")


if __name__ == "__main__":
    run()
