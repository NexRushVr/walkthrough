"""Start the live overlay without loading the report commands.

The app's hidden child runs `python -m walkthrough.live`. It takes the same arguments as
`python -m walkthrough live`, which keeps working, and behaves the same; only the analysis modules
that the overlay never uses stay unloaded.
"""
import ctypes
import os
import sys

from ..arguments import argument_parser
from . import server


def lower_priority():
    """BelowNormal on Windows, as report.lower_priority sets it. That module would load the analysis code."""
    if os.name != 'nt':
        return
    from ctypes import wintypes

    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.SetPriorityClass.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel.GetPriorityClass.argtypes = (wintypes.HANDLE,)
    process = kernel.GetCurrentProcess()
    below_normal = 0x4000
    if not kernel.SetPriorityClass(process, below_normal) or kernel.GetPriorityClass(process) != below_normal:
        raise ctypes.WinError(ctypes.get_last_error())


def main(argv=None):
    # The steps of cli.main for the live command, in its order.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors='backslashreplace')
        except (AttributeError, ValueError):
            pass
    argv = ['live', *(sys.argv[1:] if argv is None else argv)]
    parser = argument_parser(argv, prog='walkthrough', description='Show room tracking in OBS.')
    server.add_command(parser.add_subparsers(dest='command', required=True))
    args = parser.parse_args(argv)
    try:
        if args.demo:
            # The demo needs numpy. Load it here, as cli.py does: at normal priority, and before the child waits
            # on its input pipe. On Windows a library with its own C runtime cannot load while a thread reads it.
            os.environ.setdefault('OPENBLAS_NUM_THREADS', '1')  # as in cli.py: one thread, not one per core
            from . import demo  # noqa: F401
        lower_priority()
        return server.run(args)
    except KeyboardInterrupt:
        print('walkthrough: Cancelled.', file=sys.stderr)
        return 130
    except Exception as error:
        if args.app_child:
            from ..app import safety

            safety.record('overlay child', error)
        else:
            print('Walkthrough could not run the live overlay. Check the port and local settings.', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
