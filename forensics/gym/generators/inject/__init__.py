"""Inject case generator package.

Builds realistic synthetic audit cases by taking the real Practice dataset as a
statistical background, consistently renaming every entity and shifting the fiscal
year, neutralizing known original Practice anomalies, and planting fresh culprit
schemes and innocent look-alikes with matching Cortea-format PBC document bundles
plus on-demand routine bundles for ordinary entries.
"""

from forensics.gym.generators.inject.routine_renderer import (
    RoutineBundleRenderer,
    render_routine_bundle,
)

__all__ = ["RoutineBundleRenderer", "render_routine_bundle"]
