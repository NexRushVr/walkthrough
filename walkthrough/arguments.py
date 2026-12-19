"""Shared argument handling without loading analysis commands."""

import argparse
import sys


def argument_parser(argv, **kwargs):
    # argparse can echo unrecognized arguments before it returns a namespace.
    tokens = sys.argv[1:] if argv is None else argv
    live = kwargs.get('prog') == 'walkthrough' and next(
        (token for token in tokens if not token.startswith('-')), None) == 'live'
    if not live and '--anonymize' not in tokens:
        return argparse.ArgumentParser(**kwargs)

    class AnonymousParser(argparse.ArgumentParser):
        def error(self, message):
            if live:
                super().error('Use live [calibrate] with --layout corner|vertical, --rotate 0|90|180|270, '
                              '--turn 0 to 359, --knees balanced|smooth|fast, --show-all-stations or --demo.')
            super().error('Invalid arguments. See --help for usage.')

    return AnonymousParser(**kwargs)
