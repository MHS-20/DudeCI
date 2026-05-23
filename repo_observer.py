"""
repo_observer.py

Monitors a Git repository for new commits and notifies the dispatcher
when one is detected. Polls every 5 seconds by running update_repo.sh,
which drops a .commit_id file if a new commit is found.

Usage:
    python repo_observer.py [--dispatcher-server HOST:PORT] REPO_PATH
"""

import argparse
import os
import re
import socket
import subprocess
import time

import helpers


def poll():
    """
    Main loop. Parses CLI args, then repeatedly:
      1. Runs update_repo.sh to check for new commits.
      2. If .commit_id exists, notifies the dispatcher.
      3. Sleeps 5 seconds and repeats.
    """
    parser = argparse.ArgumentParser(
        description="Observe a Git repository and dispatch test runs on new commits."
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
        help="Path to the repository clone this observer will watch.",
    )
    args = parser.parse_args()
    dispatcher_host, dispatcher_port = args.dispatcher_server.split(":")

    while True:
        try:
            # update_repo.sh writes .commit_id if a new commit is detected
            subprocess.check_output(["./update_repo.sh", args.repo])
        except subprocess.CalledProcessError as e:
            raise Exception(
                "Could not update and check repository. Reason: %s" % e.output
            )

        if os.path.isfile(".commit_id"):
            # Verify the dispatcher is alive before sending work
            try:
                response = helpers.communicate(
                    dispatcher_host, int(dispatcher_port), "status"
                )
            except socket.error as e:
                raise Exception(
                    "Could not communicate with dispatcher server: %s" % e
                )

            if response == "OK":
                commit = ""
                with open(".commit_id", "r") as f:
                    commit = f.readline().strip()

                response = helpers.communicate(
                    dispatcher_host,
                    int(dispatcher_port),
                    "dispatch:%s" % commit,
                )
                if response != "OK":
                    raise Exception("Could not dispatch the test: %s" % response)

                print("Dispatched commit %s" % commit)
            else:
                raise Exception(
                    "Could not dispatch the test: dispatcher responded '%s'" % response
                )

        time.sleep(5)


if __name__ == "__main__":
    poll()
