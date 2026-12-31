"""Versions that a new installation starts with.

AudioARR and Filmarr are pinned to a fixed release on purpose (never ``main``, never
``latest``): an update is a decision, made with ``arr update --audioarr X.Y.Z``. Bump the two
numbers when the apps publish a release that arr has been tried with.
"""

AUDIOARR_VERSION = "0.19.0"
FILMARR_VERSION = "0.10.0"
