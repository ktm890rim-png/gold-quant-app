"""Gold Quant App backend package.

Default mode is PAPER / DRY_RUN. Live trading requires the environment
variable GOLDQUANT_LIVE=1 plus the in-app master switch; see
app.core.config and the project README for the full safety rules.
"""

__version__ = "0.1.0"

__all__ = ["__version__"]
