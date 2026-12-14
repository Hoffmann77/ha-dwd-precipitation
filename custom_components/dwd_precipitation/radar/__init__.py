"""Readers for DWD radar data (ODIM_H5), each on the grid its own file describes.

Exports what the integration uses. The whole-grid readers and read_odim_grid
(radar.odim) are for the test tiers and scripts/, which import them from there.

"""

from .grid import OutsideGrid, UnsupportedGrid
from .nearby import (
    area_max,
    closest_approach,
    coming_from,
    compass,
    nearest_above,
    nearest_class,
    nearest_class_by_sector,
    rain_track,
    uniform_nearby,
    upstream_nearest,
    upstream_max,
)
from .odim import (
    read_odim_classification_at,
    read_odim_classification_near,
    read_odim_composite_at,
    read_odim_composite_near,
)

__all__ = [
    "OutsideGrid",
    "UnsupportedGrid",
    "area_max",
    "closest_approach",
    "coming_from",
    "compass",
    "nearest_above",
    "nearest_class",
    "nearest_class_by_sector",
    "rain_track",
    "uniform_nearby",
    "upstream_nearest",
    "upstream_max",
    "read_odim_classification_at",
    "read_odim_classification_near",
    "read_odim_composite_at",
    "read_odim_composite_near",
]
