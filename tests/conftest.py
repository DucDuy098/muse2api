"""Script-style tests run their checks at import and share the cached `app` module, so pytest skips
collecting them; test_scripts.py runs each in its own interpreter."""
from test_scripts import SCRIPTS

collect_ignore = SCRIPTS
