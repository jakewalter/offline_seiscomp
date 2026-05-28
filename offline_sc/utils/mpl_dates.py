"""Matplotlib date conversions compatible with matplotlib ≥3.7.

epoch2num/num2epoch were removed in 3.7; use these helpers instead.
"""
from datetime import datetime, timezone
from matplotlib.dates import date2num, num2date


def epoch_to_mpl(t_epoch: float) -> float:
    """POSIX timestamp → matplotlib date number."""
    dt = datetime.fromtimestamp(t_epoch, tz=timezone.utc)
    return date2num(dt)


def mpl_to_epoch(t_mpl: float) -> float:
    """Matplotlib date number → POSIX timestamp."""
    dt = num2date(t_mpl)  # returns timezone-aware datetime
    return dt.timestamp()
