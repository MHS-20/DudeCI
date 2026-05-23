"""

Executes unittest-based test suites against a specific Git commit and
reports the outcome to the dispatcher.

Usage
-----
    python test_runner.py [--host HOST] [--port PORT]
                         [--dispatcher-server HOST:PORT]
                         REPO_PATH
"""

import argparse
import os
import re
import socket
import socketserver
import subprocess
import threading
import time
import unittest

import helpers

WATCHDOG_INTERVAL = 5  # seconds between watchdog wake-ups
WATCHDOG_TIMEOUT = 10  # seconds of silence before declaring dispatcher dead
PORT_SCAN_RANGE = (8900, 9000)


# ---------------------------------------------------------------------------
# Watchdog thread
# ---------------------------------------------------------------------------


def _watchdog(server):
    """
    Wake every WATCHDOG_INTERVAL seconds.
    If the dispatcher has been silent for more than WATCHDOG_TIMEOUT seconds,
    attempt a status ping.  Shut down if the ping fails or returns an error.
    """
    while not server.cfg.dead:
        time.sleep(WATCHDOG_INTERVAL)
        silence = time.time() - server.cfg.last_contact
        if silence <= WATCHDOG_TIMEOUT:
            continue
        try:
            reply = helpers.send_message(
                server.cfg.dispatcher["host"],
                int(server.cfg.dispatcher["port"]),
                "status",
            )
            if reply == "OK":
                server.cfg.last_contact = time.time()
            else:
                print("[runner] dispatcher unhealthy (%s); shutting down." % reply)
                server.shutdown()
                return
        except socket.error as exc:
            print("[runner] dispatcher unreachable (%s); shutting down." % exc)
            server.shutdown()
            return


# ---------------------------------------------------------------------------
# Runner configuration — injected into the server before serve_forever()
# ---------------------------------------------------------------------------


class RunnerConfig:
    def __init__(self, repo_path, dispatcher_host, dispatcher_port):
        self.repo_path = repo_path
        self.dispatcher = {"host": dispatcher_host, "port": str(dispatcher_port)}
        self.last_contact = time.time()
        self.busy = False
        self.dead = False


# ---------------------------------------------------------------------------
# TCP server
# ---------------------------------------------------------------------------


class CIRunnerServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    allow_reuse_address = True
    cfg = None  # RunnerConfig, injected before serve_forever()


class RunnerHandler(socketserver.BaseRequestHandler):
    """
    Wire protocol
    -------------
    ping        → "pong"
    runtest:<commit_hash>  → "OK" (starts job) or "BUSY"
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
        payload = match.group(2)[1:] if match.group(2) else ""
        cfg = self.server.cfg

        if verb == "ping":
            cfg.last_contact = time.time()
            self.request.sendall(b"pong")

        elif verb == "runtest":
            if cfg.busy:
                self.request.sendall(b"BUSY")
                return
            self.request.sendall(b"OK")
            cfg.busy = True
            worker = threading.Thread(
                target=_job_wrapper,
                args=(cfg, payload),
                daemon=True,
            )
            worker.start()

        else:
            self.request.sendall(b"ERR unknown command")


# ---------------------------------------------------------------------------
# Test execution
# ---------------------------------------------------------------------------


def _job_wrapper(cfg, commit_hash):
    """Run a test job, ensuring cfg.busy is cleared on exit."""
    try:
        _execute_job(cfg, commit_hash)
    finally:
        cfg.busy = False


def _execute_job(cfg, commit_hash):
    """
    Three-phase job:
      1. Check out the requested commit via test_runner_script.sh.
      2. Discover and run unittest tests under <repo>/tests/.
      3. Send the results to the dispatcher.
    """
    # Phase 1 — repo update
    try:
        out = subprocess.check_output(
            ["./test_runner_script.sh", cfg.repo_path, commit_hash],
            stderr=subprocess.STDOUT,
        )
        print("[runner] repo ready for %s\n%s" % (commit_hash, out.decode()))
    except subprocess.CalledProcessError as exc:
        _send_results(cfg, commit_hash, "Repo checkout failed:\n" + exc.output.decode())
        return

    # Phase 2 — run tests
    tests_dir = os.path.join(cfg.repo_path, "tests")
    suite = unittest.TestLoader().discover(tests_dir)
    result_file_path = "run_%s.txt" % commit_hash

    with open(result_file_path, "w") as out_fh:
        unittest.TextTestRunner(stream=out_fh, verbosity=2).run(suite)

    with open(result_file_path, "r") as out_fh:
        test_output = out_fh.read()

    try:
        os.remove(result_file_path)
    except OSError:
        pass

    # Phase 3 — report
    _send_results(cfg, commit_hash, test_output)


def _send_results(cfg, commit_hash, output):
    helpers.send_message(
        cfg.dispatcher["host"],
        int(cfg.dispatcher["port"]),
        "results:%s:%d:%s" % (commit_hash, len(output), output),
    )
    print("[runner] results sent for commit %s" % commit_hash)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def _parse_args():
    p = argparse.ArgumentParser(description="CI test runner.")
    p.add_argument(
        "--host",
        default="localhost",
        help="Address to bind this runner on (default: localhost).",
    )
    p.add_argument(
        "--port",
        default=None,
        type=int,
        help="Port to bind (default: auto-select %d-%d)." % PORT_SCAN_RANGE,
    )
    p.add_argument(
        "--dispatcher-server",
        metavar="HOST:PORT",
        default="localhost:8888",
        help="Dispatcher address (default: localhost:8888).",
    )
    p.add_argument(
        "repo", metavar="REPO_PATH", help="Repository clone used for running tests."
    )
    return p.parse_args()


def _bind_server(host, preferred_port):
    """Return a bound CIRunnerServer on *preferred_port* or the first free port."""
    if preferred_port is not None:
        return CIRunnerServer((host, preferred_port), RunnerHandler), preferred_port

    for port in range(*PORT_SCAN_RANGE):
        try:
            srv = CIRunnerServer((host, port), RunnerHandler)
            return srv, port
        except OSError:
            continue
    raise RuntimeError("No free port found in range %d-%d." % PORT_SCAN_RANGE)


def run():
    args = _parse_args()
    dispatcher_host, dispatcher_port_str = args.dispatcher_server.split(":")
    dispatcher_port = int(dispatcher_port_str)

    server, bound_port = _bind_server(args.host, args.port)
    server.cfg = RunnerConfig(args.repo, dispatcher_host, dispatcher_port)

    print("[runner] serving on %s:%d" % (args.host, bound_port))

    # Register with dispatcher
    reply = helpers.send_message(
        dispatcher_host,
        dispatcher_port,
        "register:%s:%d" % (args.host, bound_port),
    )
    if reply != "OK":
        raise RuntimeError("Dispatcher rejected registration: %s" % reply)
    print(
        "[runner] registered with dispatcher at %s:%d"
        % (dispatcher_host, dispatcher_port)
    )

    watchdog = threading.Thread(target=_watchdog, args=(server,), daemon=True)
    watchdog.start()

    try:
        server.serve_forever()
    except (KeyboardInterrupt, Exception):
        server.cfg.dead = True
        watchdog.join(timeout=2)
        print("[runner] shut down.")


if __name__ == "__main__":
    run()
