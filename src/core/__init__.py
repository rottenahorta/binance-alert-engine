"""Core infrastructure modules.

Heavy submodules (orchestration, background_tasks, monitoring) are NOT
eagerly imported here to avoid circular-import chains.  Import them
explicitly where needed::

    from src.core.orchestration import initialize_symbol_batches
    from src.core.background_tasks import sentiment_divergence_background_task
    from src.core.monitoring import calculate_memory_usage
"""

from .cache import cleanup_old_data

__all__ = [
    "cleanup_old_data",
]

