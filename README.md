# Minimal Distributed CI System

A bare-bones continuous integration system in Python consisting of three
independent processes that communicate over TCP sockets.

## Files

| File | Role |
|------|------|
| `helpers.py` | Shared TCP socket communication utility |
| `repo_observer.py` | Polls a Git repo; notifies dispatcher on new commits |
| `dispatcher.py` | Routes commits to runners; persists test results |
| `test_runner.py` | Checks out a commit, runs unittest, reports results |
| `update_repo.sh` | Bash helper used by repo_observer |
| `test_runner_script.sh` | Bash helper used by test_runner |
| `run_or_fail.sh` | Shared bash error-handling utility |

## Setup

### 1. Create the master repository
```bash
mkdir test_repo && cd test_repo
git init
mkdir tests
# add some tests, then:
git add tests/
git commit -m "add tests"
```

### 2. Create observer and runner clones
```bash
git clone /path/to/test_repo test_repo_clone_obs
git clone /path/to/test_repo test_repo_clone_runner
```

### 3. Make shell scripts executable
```bash
chmod +x update_repo.sh test_runner_script.sh run_or_fail.sh
```

## Running

Open three terminal windows in the directory containing these files.

**Terminal 1 — Dispatcher**
```bash
python dispatcher.py
# optionally: python dispatcher.py --host localhost --port 8888
```

**Terminal 2 — Test Runner**
```bash
python test_runner.py /path/to/test_repo_clone_runner
# optionally: python test_runner.py --port 8900 --dispatcher-server localhost:8888 /path/to/test_repo_clone_runner
```
You may start multiple test runners in separate terminals for parallelism.

**Terminal 3 — Repository Observer**
```bash
python repo_observer.py --dispatcher-server=localhost:8888 /path/to/test_repo_clone_obs
```

## Triggering a test run

```bash
cd /path/to/test_repo
touch new_file
git add new_file
git commit -m "trigger CI"
```

The observer detects the commit within 5 seconds, notifies the dispatcher,
which assigns it to a runner. Results are saved to `test_results/<commit_id>`.

## Fault tolerance

- **Runner dies** → dispatcher detects via ping, re-queues commit to another runner.
- **Dispatcher dies** → observer and runners both detect it and shut down.
- **No runners available** → dispatcher queues the commit and retries every 2 s.
