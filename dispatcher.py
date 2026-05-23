"""
dispatcher.py

Central coordinator of the CI system. Responsibilities:
  - Accepts test runner registrations.
  - Receives commit IDs from the repository observer and dispatches them
    to available test runners.
  - Monitors runner health via periodic pings; re-queues commits if a
    runner goes down.
  - Saves test results to the local filesystem under test_results/.

Usage:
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


# ---------------------------------------------------------------------------
# Background threads
# ---------------------------------------------------------------------------

def runner_checker(server):
    """
    Runs in a background thread.
    Pings every registered test runner once per second.
    If a runner does not respond with 'pong', it is removed from the pool
    and its in-flight commit ID is moved to pending_commits for retry.
    """

    def manage_commit_lists(runner):
        """Move a dead runner's dispatched commit back to the pending queue."""
        for commit, assigned_runner in list(server.dispatched_commits.items()):
            if assigned_runner == runner:
                del server.dispatched_commits[commit]
                server.pending_commits.append(commit)
                break
        server.runners.remove(runner)

    while not server.dead:
        time.sleep(1)
        for runner in list(server.runners):
            try:
                response = helpers.communicate(
                    runner["host"], int(runner["port"]), "ping"
                )
                if response != "pong":
                    print("Runner %s gave unexpected ping response; removing." % runner)
                    manage_commit_lists(runner)
            except socket.error:
                print("Runner %s unreachable; removing from pool." % runner)
                manage_commit_lists(runner)


def redistribute(server):
    """
    Runs in a background thread.
    Every 5 seconds, attempts to dispatch any commits sitting in
    pending_commits (i.e. commits whose runner died before finishing).
    """
    while not server.dead:
        for commit in list(server.pending_commits):
            print("Redistributing pending commit: %s" % commit)
            dispatch_tests(server, commit)
        time.sleep(5)


# ---------------------------------------------------------------------------
# Dispatch helper
# ---------------------------------------------------------------------------

def dispatch_tests(server, commit_id):
    """
    Find an available (non-busy) test runner and send it a runtest message.
    Loops with a 2-second sleep until a runner accepts the job.
    Once dispatched, records the assignment in dispatched_commits and
    removes the commit from pending_commits (if present).
    """
    while True:
        print("Trying to dispatch commit %s to a runner..." % commit_id)
        for runner in server.runners:
            try:
                response = helpers.communicate(
                    runner["host"],
                    int(runner["port"]),
                    "runtest:%s" % commit_id,
                )
                if response == "OK":
                    print("Dispatched %s to runner %s" % (commit_id, runner))
                    server.dispatched_commits[commit_id] = runner
                    if commit_id in server.pending_commits:
                        server.pending_commits.remove(commit_id)
                    return
            except socket.error:
                print("Could not reach runner %s; skipping." % runner)
        time.sleep(2)


# ---------------------------------------------------------------------------
# Threading TCP server
# ---------------------------------------------------------------------------

class ThreadingTCPServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    """
    A TCPServer that handles each connection in its own thread so the
    dispatcher can talk to multiple runners and the observer simultaneously.
    """

    runners = []             # List of registered runner dicts {host, port}
    dead = False             # Set True to signal background threads to stop
    dispatched_commits = {}  # commit_id -> runner dict
    pending_commits = []     # commit IDs waiting to be (re)dispatched

    # Allow rapid restart without "address already in use" errors
    allow_reuse_address = True


# ---------------------------------------------------------------------------
# Request handler
# ---------------------------------------------------------------------------

class DispatcherHandler(socketserver.BaseRequestHandler):
    """
    Handles every inbound connection to the dispatcher.

    Supported commands
    ------------------
    status
        Health check. Returns "OK".

    register:<host>:<port>
        Register a test runner at the given address.

    dispatch:<commit_id>
        Request that commit_id be tested. Sent by the repo observer.

    results:<commit_id>:<byte_length>:<output>
        Sent by a test runner when tests finish. Saves output to disk.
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

        if command == "status":
            print("[dispatcher] status check")
            self.request.sendall(b"OK")

        elif command == "register":
            # Payload format:  register:<host>:<port>
            print("[dispatcher] registering runner")
            address = command_groups.group(2)             # ":<host>:<port>"
            host, port = re.findall(r":([^:]+)", address) # extract both parts
            runner = {"host": host, "port": port}
            self.server.runners.append(runner)
            print("[dispatcher] registered runner at %s:%s" % (host, port))
            self.request.sendall(b"OK")

        elif command == "dispatch":
            print("[dispatcher] received dispatch request")
            commit_id = command_groups.group(2)[1:]  # strip leading ":"
            if not self.server.runners:
                self.request.sendall(b"No runners are registered")
            else:
                self.request.sendall(b"OK")
                dispatch_tests(self.server, commit_id)

        elif command == "results":
            # Payload format:  results:<commit_id>:<byte_length>:<output>
            print("[dispatcher] received test results")
            results_raw = command_groups.group(2)[1:]   # strip leading ":"
            parts = results_raw.split(":", 2)
            commit_id = parts[0]
            length_msg = int(parts[1])

            # How many bytes of the results body are already in self.data?
            # Subtract the lengths of the fixed header portions.
            header_len = len("results") + 1 + len(commit_id) + 1 + len(parts[1]) + 1
            remaining_buffer = self.BUF_SIZE - header_len
            if length_msg > remaining_buffer:
                self.data += self.request.recv(
                    length_msg - remaining_buffer
                ).decode("utf-8")

            # Remove from in-flight tracking
            if commit_id in self.server.dispatched_commits:
                del self.server.dispatched_commits[commit_id]

            # Persist results to disk
            if not os.path.exists("test_results"):
                os.makedirs("test_results")

            with open("test_results/%s" % commit_id, "w") as f:
                # Everything after the third ":" is the actual test output
                data = self.data.split(":", 3)
                if len(data) >= 4:
                    f.write(data[3])
                else:
                    f.write("")

            print("[dispatcher] saved results for commit %s" % commit_id)
            self.request.sendall(b"OK")

        else:
            self.request.sendall(b"Unknown command")


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def serve():
    parser = argparse.ArgumentParser(
        description="CI dispatcher: routes commits to test runners."
    )
    parser.add_argument(
        "--host",
        help="Dispatcher hostname. Default: localhost",
        default="localhost",
        action="store",
    )
    parser.add_argument(
        "--port",
        help="Dispatcher port. Default: 8888",
        default=8888,
        type=int,
        action="store",
    )
    args = parser.parse_args()

    server = ThreadingTCPServer((args.host, args.port), DispatcherHandler)
    print("Dispatcher serving on %s:%s" % (args.host, args.port))

    runner_heartbeat = threading.Thread(target=runner_checker, args=(server,))
    redistributor = threading.Thread(target=redistribute, args=(server,))
    runner_heartbeat.daemon = True
    redistributor.daemon = True

    try:
        runner_heartbeat.start()
        redistributor.start()
        server.serve_forever()
    except (KeyboardInterrupt, Exception):
        server.dead = True
        runner_heartbeat.join(timeout=2)
        redistributor.join(timeout=2)
        print("Dispatcher shut down.")


if __name__ == "__main__":
    serve()
