"""Allow ``python -m shconfparser``."""

import sys

from .cli import main

sys.exit(main())
