"""Publish finished worker output on the destination volume."""

from contextlib import contextmanager
import os
from pathlib import Path
from secrets import token_hex

from walkthrough import replay, safe_tree, saved


def destination(parent, prefix):
    parent = replay._scratch_location(parent)
    saved.check_output(parent)
    return parent / (prefix + token_hex(8))


@contextmanager
def staged_output(target, cancel):
    """Leave the final name absent until the last write, close and cancellation check."""
    replay.check_cancel(cancel)
    saved.check_output(target)
    if os.path.lexists(target):
        raise FileExistsError(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    with safe_tree.TemporaryFolder(prefix='.pending-', dir=target.parent) as temporary:
        # The private root stays held. Only its completed child leaves the tree.
        staged = Path(temporary) / target.name
        yield staged
        if os.name != 'nt' and staged.is_file():
            # A racing file must never be overwritten by a clip on POSIX.
            replay.check_cancel(cancel)
            os.link(staged, target)
        else:
            replay.check_cancel(cancel)
            staged.rename(target)
