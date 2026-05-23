"""
test_runner.py

Runs unittest-based tests against a specific Git commit and reports the
results back to the dispatcher.

Lifecycle
---------
1. Starts a ThreadingTCPServer on a port in the range 8900-9000.
2. Registers itself with the dispatcher.
3. Waits for 'runtest:<commit_id>' messages.
4. On receiving one: checks out the commit, discovers & runs tests,
   sends results back to dispatcher.
5. A background thread pings the dispatcher every 5 s; shuts down if
   the dispatcher disappears.

Usage:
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
import unittest.runner

import helpers


# ---------------------------------------------------------------------------
# Background thread: watch the dispatcher
# ---------------------------------------------------------------------------

def dispatcher_checker(server):
    """
    Pings the dispatcher every 5 seconds.
    If no response is received within 10 seconds of the last contact,
    the test runner shuts down — there is no point staying alive without
    a dispatcher to report to.
    """
    while not server.dead:
        time.sleep(5)
        if (time.time() - server.last_communication) > 10:
            try:
                response = helpers.communicate(
                    server.dispatcher_server["host"],
                    int(server.dispatcher_server["port"]),
                    "status",
                )
                if response != "OK":
                    print("Dispatcher is no longer functional. Shutting down.")
                    server.shutdown()
                    return
                # Refresh last_communication on a successful ping
                server.last_communication = time.time()
            except socket.error as e:
                print("Cannot communicate with dispatcher (%s). Shutting down." % e)
                server.shutdown()
                return


# ---------------------------------------------------------------------------
# Threading TCP server
# ---------------------------------------------------------------------------

class ThreadingTCPServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    """
    Handles dispatcher pings on one thread while running tests on another.
    """

    dispatcher_server = None   # {"host": ..., "port": ...}
    last_communication = None  # epoch seconds of last dispatcher contact
    busy = False               # True while a test job is in progress
    dead = False               # Set True to signal background thread to stop
    repo_folder = None         # Path to the repository clone

    allow_reuse_address = True


# ---------------------------------------------------------------------------
# Request handler
# ---------------------------------------------------------------------------

class TestHandler(socketserver.BaseRequestHandler):
    """
    Handles requests from the dispatcher.

    Supported commands
    ------------------
    ping
        Health check from the dispatcher. Returns "pong".

    runtest:<commit_id>
        Run tests against the given commit. Returns "OK" if accepted,
        "BUSY" if already running a job.
    """

    command_re = re.compile(r"(\w+)(:.+)*")
    BUF_SIZE = 1024

    def handle(self):
        self.data = self.request.recv(self.BUF_SIZE).strip().decode("utf-8")
        command_groups = self.command_re.match(self.data)

        if not command_groups:
            self.request.sendall(b"Invalid command")
            return

        command = command_groups.group(1)

        if command == "ping":
            print("[runner] pinged by dispatcher")
            self.server.last_communication = time.time()
            self.request.sendall(b"pong")

        elif command == "runtest":
            print("[runner] received runtest command (busy=%s)" % self.server.busy)
            if self.server.busy:
                self.request.sendall(b"BUSY")
            else:
                self.request.sendall(b"OK")
                commit_id = command_groups.group(2)[1:]  # strip leading ":"
                self.server.busy = True
                # Run tests in a separate thread so the server stays responsive
                t = threading.Thread(
                    target=self._run_tests_thread,
                    args=(commit_id, self.server.repo_folder),
                )
                t.daemon = True
                t.start()

        else:
            self.request.sendall(b"Unknown command")

    def _run_tests_thread(self, commit_id, repo_folder):
        """Wrapper so busy flag is always cleared after the job finishes."""
        try:
            self.run_tests(commit_id, repo_folder)
        finally:
            self.server.busy = False

    def run_tests(self, commit_id, repo_folder):
        """
        1. Update the repo clone to the requested commit via a shell script.
        2. Discover and run all tests in the repo's 'tests/' directory.
        3. Send results back to the dispatcher.
        """
        # -- Step 1: check out the right commit --------------------------------
        try:
            output = subprocess.check_output(
                ["./test_runner_script.sh", repo_folder, commit_id],
                stderr=subprocess.STDOUT,
            )
            print("[runner] repo updated:\n%s" % output.decode("utf-8"))
        except subprocess.CalledProcessError as e:
            error_msg = "Could not update repo: %s" % e.output.decode("utf-8")
            print("[runner]", error_msg)
            self._report_results(commit_id, error_msg)
            return

        # -- Step 2: run tests -------------------------------------------------
        test_folder = os.path.join(repo_folder, "tests")
        suite = unittest.TestLoader().discover(test_folder)

        result_path = "results_%s.txt" % commit_id
        with open(result_path, "w") as result_file:
            runner = unittest.TextTestRunner(result_file, verbosity=2)
            runner.run(suite)

        # -- Step 3: report results --------------------------------------------
        with open(result_path, "r") as result_file:
            output = result_file.read()

        self._report_results(commit_id, output)

        # Clean up temporary results file
        try:
            os.remove(result_path)
        except OSError:
            pass

    def _report_results(self, commit_id, output):
        """Send a results message to the dispatcher."""
        helpers.communicate(
            self.server.dispatcher_server["host"],
            int(self.server.dispatcher_server["port"]),
            "results:%s:%s:%s" % (commit_id, len(output), output),
        )
        print("[runner] reported results for commit %s" % commit_id)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def serve():
    parser = argparse.ArgumentParser(
        description="CI test runner: checks out a commit, runs tests, reports results."
    )
    parser.add_argument(
        "--host",
        help="Host for this test runner server. Default: localhost",
        default="localhost",
        action="store",
    )
    parser.add_argument(
        "--port",
        help="Port for this test runner (default: auto-select 8900-9000).",
        default=None,
        type=int,
        action="store",
    )
    parser.add_argument(
        "--dispatcher-server",
        help="Dispatcher host:port. Default: localhost:8888",
        default="localhost:8888",
        action="store",
    )
    parser.add_argument(
        "repo",
        metavar="REPO",
        type=str,
        help="Path to the repository clone used for running tests.",
    )
    args = parser.parse_args()

    dispatcher_host, dispatcher_port = args.dispatcher_server.split(":")

    # Auto-select a port in 8900-9000 if none specified
    runner_host = args.host
    runner_port = args.port
    if runner_port is None:
        for port in range(8900, 9000):
            try:
                server = ThreadingTCPServer((runner_host, port), TestHandler)
                runner_port = port
                break
            except OSError:
                continue
        else:
            raise RuntimeError("No free port found in range 8900-9000.")
    else:
        server = ThreadingTCPServer((runner_host, runner_port), TestHandler)

    server.repo_folder = args.repo
    server.dispatcher_server = {"host": dispatcher_host, "port": dispatcher_port}
    server.last_communication = time.time()

    print("Test runner serving on %s:%s" % (runner_host, runner_port))

    # Register with the dispatcher
    response = helpers.communicate(
        dispatcher_host,
        int(dispatcher_port),
        "register:%s:%s" % (runner_host, runner_port),
    )
    if response != "OK":
        raise RuntimeError("Could not register with dispatcher: %s" % response)
    print("Registered with dispatcher at %s:%s" % (dispatcher_host, dispatcher_port))

    # Start background dispatcher-health thread
    checker = threading.Thread(target=dispatcher_checker, args=(server,))
    checker.daemon = True
    checker.start()

    try:
        server.serve_forever()
    except (KeyboardInterrupt, Exception):
        server.dead = True
        checker.join(timeout=2)
        print("Test runner shut down.")


if __name__ == "__main__":
    serve()
