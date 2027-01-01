"""The exception every failure of this tool is reported through.

The command line prints the message of a ``YcVpnError`` and exits 1, so each
message is written for the person running the command.
"""


class YcVpnError(Exception):
    pass
