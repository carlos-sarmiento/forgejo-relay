"""forgejo-relay: in-memory Forgejo open-PR relay."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("forgejo-relay")
except PackageNotFoundError:  # running from a source tree without install
    __version__ = "0+unknown"
