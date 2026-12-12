"""Load the same demo used by the CLI for offscreen desktop runs."""

from walkthrough.demo import run


def make_result(root):
    return run(root / 'synthetic-report', scratch_dir=root)
