#!/bin/bash
# run_or_fail.sh
#
# Provides the run_or_fail helper used by update_repo.sh and
# test_runner_script.sh.  Source this file at the top of each script.
#
# Usage:  run_or_fail "Error message if command fails" <command> [args...]

run_or_fail() {
    local error_message="$1"
    shift
    "$@"
    local exit_code=$?
    if [ $exit_code -ne 0 ]; then
        echo "$error_message" >&2
        exit $exit_code
    fi
}
