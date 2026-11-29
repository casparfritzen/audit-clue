"""Bottom-up business-process ('patterns') synthetic case generator for Audit Clue.

Overview:
    Simulates a fictional mid-market company from first principles across core
    accounting cycles (purchase-to-pay, order-to-cash, payroll, expenses,
    inventory, fixed assets/property, treasury/tax, and period-end close) plus
    corporate governance records, then executes both fraudulent wrongdoing
    schemes and innocent look-alike anomalies directly through those processes.

Use Cases:
    - Generating realistic, zero-Practice-overlap cases via ``generate.py``.
    - Validating contract compliance and anti-artifact separability via ``validate.py``.
    - Comparing statistical distributions against the Practice ledger via ``realism.py``.
"""

from forensics.gym.generators.patterns.chart_conventions import (
    ChartProfile,
    FOREIGN_CONVENTION_KEYS,
    build_chart_profile,
)
from forensics.gym.generators.patterns.config import (
    GENERATOR_NAME,
    LOOKALIKE_FAMILIES,
    SCHEME_FAMILIES,
)
from forensics.gym.generators.patterns.routine_renderer import (
    RoutineBundleRenderer,
    bind_routine_case,
    render_routine_bundle,
)

__all__ = [
    "ChartProfile",
    "FOREIGN_CONVENTION_KEYS",
    "GENERATOR_NAME",
    "LOOKALIKE_FAMILIES",
    "RoutineBundleRenderer",
    "SCHEME_FAMILIES",
    "bind_routine_case",
    "build_chart_profile",
    "render_routine_bundle",
]
