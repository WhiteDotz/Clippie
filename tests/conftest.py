"""Defaults herméticos: la suite corre sin config real."""
import os
import tempfile

_TMP = tempfile.mkdtemp(prefix="clippy-tests-")
os.environ.setdefault("WA_FILES_DIR", os.path.join(_TMP, "files"))
