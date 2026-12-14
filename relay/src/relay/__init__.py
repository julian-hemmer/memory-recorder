"""Linux BLE relay for the memory-recorder pin."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("memory-recorder-relay")
except PackageNotFoundError:  # running from a source tree without install
    __version__ = "0.0.0"
