# Copyright (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""YAML flow nesting that PyYAML cannot compose: the input of the tests of every ``RecursionError`` guard (#1596).

PyYAML's composer spends at least one Python frame per level, so ``DEPTH`` levels end in a ``RecursionError``
whatever the limit. At the default limit the run also stays under the 1024 characters a simple key may span on
one line, which PyYAML's scanner reads ahead to rule out: a longer line costs ~0.6 s a parse for the same error.
"""

import sys

DEPTH = sys.getrecursionlimit()
OPEN = "[" * DEPTH
# Balanced, with the closers on the next line: one line of 2 * DEPTH brackets is past the look-ahead.
CLOSED = OPEN + "\n" + "]" * DEPTH
