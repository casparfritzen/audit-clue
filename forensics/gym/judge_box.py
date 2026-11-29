"""Judge explicitly trusted hill commits and integrate only the accepted, tested revision."""

from __future__ import annotations

import argparse
import json
import logging
import re
import signal
import subprocess
import time

from forensics.gym.accept import DEFAULT_JOBS, compare
from forensics.gym.config import JUDGE_POLICY_VERSION, JUDGE_POLL_SECONDS, PROJECT_ROOT, SUITE_CACHE
from forensics.gym.git_worktree import checkout, git, resolve
from forensics.gym.publish import publish_hub
from forensics.gym.suite import file_lock, label_key

MAIN = "refs/remotes/origin/main"
HILL_REF_PREFIX = "refs/remotes/origin/hill/"
LOG = logging.getLogger(__name__)


def is_ancestor(ancestor, descendant):
    """Return Git's ancestry answer or raise on a Git error."""
    result = git("merge-base", "--is-ancestor", ancestor, descendant, check=False)
    if result.returncode not in (0, 1):
        result.check_returncode()
    return result.returncode == 0


def save_receipt(path, receipt):
    """Replace a branch receipt atomically before attempting integration."""
    stage = path.with_suffix(".tmp")
    stage.write_text(json.dumps(receipt), encoding="utf-8")
    stage.replace(path)


def post_blocked(branch, reason):
    """Expose a non-scored branch outcome in the War-Room."""
    return publish_hub(
        {"label": branch, "mode": "fast", "branch": branch},
        "reverted", reason=reason,
    )


def accept_head(branch, head, baseline, jobs):
    """Rebase in isolation and judge the exact tree eligible for an ordinary push."""
    with checkout(head) as tree:
        if not is_ancestor(baseline, head):
            result = git("rebase", baseline, cwd=tree, check=False)
            if result.returncode:
                git("rebase", "--abort", cwd=tree, check=False)
                note = "REJECT: rebase onto main failed."
                if not post_blocked(branch, note):
                    raise RuntimeError("Could not post the rebase rejection.")
                return {"verdict": "REJECT", "reason": note}
        rebased = git("rev-parse", "HEAD", cwd=tree).stdout.strip()
        label = f"{branch.removeprefix(HILL_REF_PREFIX)} ({head[:12]})"
        result = compare(rebased, baseline, "fast", jobs, label=label, recheck=True)
        if result["candidate_publication"]["warroom"] != "published":
            raise RuntimeError("Could not post the candidate verdict.")
        return {"verdict": result["verdict"], "reason": result["reason"],
                "merge_sha": rebased, "baseline": baseline}


def judge_head(branch, head, state, jobs):
    """Resume an accepted push or judge a new branch head."""
    path = state / f"{label_key(branch)}-{head}.json"
    receipt = json.loads(path.read_text()) if path.is_file() else {}
    if receipt.get("policy") != JUDGE_POLICY_VERSION:
        receipt = {}
    if receipt.get("done"):
        return
    baseline = resolve(MAIN)
    if receipt.get("verdict") == "ACCEPT" and is_ancestor(receipt["merge_sha"], baseline):
        receipt["done"] = True
        save_receipt(path, receipt)
        return
    if not receipt or receipt["baseline"] != baseline:
        if is_ancestor(head, baseline):
            receipt = {"verdict": "NEUTRAL", "baseline": baseline, "reason": "Already in main."}
        else:
            receipt = {"baseline": baseline, **accept_head(branch, head, baseline, jobs)}
        LOG.info("%s %s %s", branch, head[:12], receipt["reason"])
        receipt["policy"] = JUDGE_POLICY_VERSION
        receipt["done"] = receipt["verdict"] != "ACCEPT"
        save_receipt(path, receipt)
        if receipt["done"]:
            return

    git("fetch", "origin", "--prune")
    current = git("rev-parse", "--verify", branch, check=False)
    if current.returncode or current.stdout.strip() != head:
        receipt.update(done=True, reason="Source branch changed or was removed before integration.")
        save_receipt(path, receipt)
        LOG.info("%s %s superseded before integration", branch, head[:12])
        return
    if resolve(MAIN) != receipt["baseline"]:
        LOG.info("Main advanced, evaluation will be repeated against the new base.")
        return
    if not is_ancestor(receipt["baseline"], receipt["merge_sha"]):
        raise RuntimeError("Accepted revision is not a fast-forward of tested main.")
    git("push", "origin", f"{receipt['merge_sha']}:refs/heads/main")
    receipt["done"] = True
    save_receipt(path, receipt)
    LOG.info("Integrated %s into main", receipt["merge_sha"])


def scan_branches(state, jobs, trusted_heads):
    """Fetch once and judge only remote heads whose exact commits the operator trusts."""
    git("fetch", "origin", "--prune")
    refs = git("for-each-ref", "--format=%(refname) %(objectname)", HILL_REF_PREFIX).stdout
    for line in refs.splitlines():
        branch, head = line.split()
        if head not in trusted_heads:
            continue
        try:
            judge_head(branch, head, state, jobs)
        except (subprocess.CalledProcessError, OSError, RuntimeError, ValueError) as exc:
            LOG.error("%s %s will retry (%s)", branch, head[:12], type(exc).__name__)


def main():
    """Require reviewed commits before polling under a single judge lock."""
    from dotenv import load_dotenv

    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--once", action="store_true")
    cli.add_argument("--jobs", type=int, default=DEFAULT_JOBS)
    cli.add_argument(
        "--trusted-head", action="append", required=True, metavar="FULL_SHA",
        help="Exact reviewed hill commit trusted to execute locally. Repeat for multiple commits.",
    )
    args = cli.parse_args()
    if args.jobs < 1:
        cli.error("--jobs must be positive")
    if any(not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", head) for head in args.trusted_head):
        cli.error("--trusted-head must be a full Git commit SHA")
    trusted_heads = frozenset(args.trusted_head)
    load_dotenv(PROJECT_ROOT / ".env", override=False)
    state = SUITE_CACHE / "judge"
    state.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(filename=state / "judge.log", level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")

    def stop(signum, _frame):
        """Exit via context managers to release the lock and temporary worktrees."""
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, stop)
    try:
        with file_lock(state / "judge.lock", blocking=False):
            while True:
                try:
                    scan_branches(state, args.jobs, trusted_heads)
                except subprocess.CalledProcessError:
                    LOG.error("Remote fetch failed.")
                if args.once:
                    return 0
                time.sleep(JUDGE_POLL_SECONDS)
    except BlockingIOError:
        cli.error("Another Gym judge already holds the lock.")
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
