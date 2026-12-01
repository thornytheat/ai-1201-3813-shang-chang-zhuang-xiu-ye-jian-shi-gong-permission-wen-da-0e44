"""Fields accepted by the ask-permit intake."""

REQUEST_FIELDS = {'wing': 'text', 'work_type': 'text', 'proposed_at': 'time', 'noise_dba': 'number'}
ORDER_FIELDS = frozenset({'operations', 'margin_minutes'})
