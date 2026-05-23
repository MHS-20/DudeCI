"""
Watches a local Git repository clone for new commits.
When a new commit is detected it forwards the commit hash to the
dispatcher so that a test run can be scheduled.

Usage
-----
    python repo_observer.py [--dispatcher-server HOST:PORT] REPO_PATH
"""

import argparse
import os
import socket
import subprocess
import time

import helpers

POLL_INTERVAL = 5  # seconds between repository checks


def _parse_args():
    p = argparse.ArgumentParser(
        description="Watch a Git repo and notify the dispatcher on new commits."
    )
    p.add_argument(
        "--dispatcher-server",
        metavar="HOST:PORT",
        default="localhost:8888",
        help="Address of the dispatcher service (default: localhost:8888).",
    )
    p.add_argument(
        "repo",
        metavar="REPO_PATH",
        help="Filesystem path of the repository clone to observe.",
    )
    return p.parse_args()


def _check_dispatcher(host, port):
    """Raise if the dispatcher is not reachable or not healthy."""
    try:
        reply = helpers.send_message(host, port, "status")
    except socket.error as exc:
        raise RuntimeError("Cannot reach dispatcher at %s:%s — %s" % (host, port, exc))
    if reply != "OK":
        raise RuntimeError("Dispatcher returned unexpected status: %s" % reply)


def _notify_dispatcher(host, port, commit_hash):
    """Send the commit hash to the dispatcher and verify acceptance."""
    reply = helpers.send_message(host, port, "dispatch:%s" % commit_hash)
    if reply != "OK":
        raise RuntimeError("Dispatcher refused commit %s: %s" % (commit_hash, reply))
    print("[observer] dispatched commit %s" % commit_hash)


def _poll_once(repo_path):
    """
    Invoke update_repo.sh for *repo_path*.
    Returns the new commit hash as a string if one was found, else None.
    """
    try:
        subprocess.check_output(
            ["./update_repo.sh", repo_path], stderr=subprocess.STDOUT
        )
    except subprocess.CalledProcessError as exc:
        raise RuntimeError("update_repo.sh failed: %s" % exc.output.decode())

    if not os.path.isfile(".commit_id"):
        return None

    with open(".commit_id", "r") as fh:
        return fh.readline().strip()


def run():
    args = _parse_args()
    dispatcher_host, dispatcher_port_str = args.dispatcher_server.split(":")
    dispatcher_port = int(dispatcher_port_str)

    print(
        "[observer] watching %s, dispatcher at %s:%s"
        % (args.repo, dispatcher_host, dispatcher_port)
    )

    while True:
        new_commit = _poll_once(args.repo)

        if new_commit:
            _check_dispatcher(dispatcher_host, dispatcher_port)
            _notify_dispatcher(dispatcher_host, dispatcher_port, new_commit)

        time.sleep(POLL_INTERVAL)


if __name__ == "__main__":
    run()
