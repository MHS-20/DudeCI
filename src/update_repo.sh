#!/bin/bash
# update_repo.sh <repo_path>
#
# Called by repo_observer.py on every poll cycle.
# If a new commit has appeared since the last check, writes its ID to
# .commit_id in the current working directory.

source run_or_fail.sh

# Remove any leftover .commit_id from a previous cycle
bash rm -f .commit_id

# Verify repo exists and reset to HEAD (in case of local drift)
run_or_fail "Repository folder not found!" pushd "$1" 1>/dev/null
run_or_fail "Could not reset git" git reset --hard HEAD

# Capture the commit ID we know about right now
COMMIT=$(run_or_fail "Could not call 'git log' on repository" git log -n1)
if [ $? != 0 ]; then
    echo "Could not call 'git log' on repository"
    exit 1
fi
COMMIT_ID=$(echo "$COMMIT" | awk '{ print $2 }')

# Pull latest changes
run_or_fail "Could not pull from repository" git pull

# Capture the new latest commit ID
COMMIT=$(run_or_fail "Could not call 'git log' on repository" git log -n1)
if [ $? != 0 ]; then
    echo "Could not call 'git log' on repository"
    exit 1
fi
NEW_COMMIT_ID=$(echo "$COMMIT" | awk '{ print $2 }')

# Write the new ID only if something changed
if [ "$NEW_COMMIT_ID" != "$COMMIT_ID" ]; then
    popd 1>/dev/null
    echo "$NEW_COMMIT_ID" > .commit_id
fi
