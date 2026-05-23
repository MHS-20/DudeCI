#!/bin/bash
# test_runner_script.sh <repo_path> <commit_id>
#
# Called by test_runner.py before running tests.
# Cleans the repo clone and checks out the exact commit to be tested.

REPO=$1
COMMIT=$2

source run_or_fail.sh

run_or_fail "Repository folder not found" pushd "$REPO" 1>/dev/null
run_or_fail "Could not clean repository"  git clean -d -f -x
run_or_fail "Could not pull from repository" git pull
run_or_fail "Could not update to given commit hash" git reset --hard "$COMMIT"
