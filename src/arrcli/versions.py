"""Which version of AudioARR and Filmarr arr takes: the newest release each app has published on
GitHub. So a new release of an app needs nothing new in arr.

``.env`` of an installation still holds a number, never ``latest``: arr has to know what runs, to
go back to it when an update goes wrong. ``arr update`` moves it on (``safeupdate.py``). Whoever
names a version (``arr update --audioarr X.Y.Z``) keeps the app there (``State.fixed``).
"""

FALLBACK = {"audioarr": "0.20.0", "filmarr": "0.11.0"}
"""Only for the case that GitHub does not answer while a new installation is set up. It needs no
care: the next ``arr update`` brings the newest."""
