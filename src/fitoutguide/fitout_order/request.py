"""Request wiring for multi-operation fitout orders.

The order is an optional top-level request field.  It is only meaningful for
the permit desk: the same clause catalog that answers a single query is used to
cover every operation, so the order request reuses the existing subject, mall,
clock and authorization checks.
"""

from dataclasses import replace

from ..fitout_dialogue.contracts import InputProblem
from ..permit_editions.contracts import fingerprint
from ..settings import ORDER_FIELDS
from .contracts import operations_from

__all__ = ['ORDER_FIELDS', 'attach', 'order_id']


def attach(request, payload):
    """Return the request extended with parsed operations, or ``None``.

    A request without ``operations`` keeps the existing single-query behavior.
    """
    raw = payload.get('operations')
    if raw is None:
        if 'margin_minutes' in payload:
            raise InputProblem('margin_requires_operations', 'margin_minutes')
        return None
    base = {name: request.facts[name] for name in ('wing', 'work_type', 'noise_dba') if name in request.facts}
    operations = operations_from(raw, default_margin=payload.get('margin_minutes'), defaults=base)
    for operation in operations:
        if operation.declared_from < request.at:
            raise InputProblem('fitout_work_already_started', 'operations')
    return replace(request, operations=operations)


def order_id(request):
    """Stable identifier of the order, used for the single acceptance choice."""
    material = [
        ('scope', request.scope),
        ('subject', request.subject),
        ('as_of', request.at.isoformat()),
    ]
    for operation in request.operations:
        material.append(('operation', operation.name, operation.wing, operation.work_type,
                         operation.noise_dba, operation.declared_from.isoformat(),
                         operation.declared_until.isoformat(), operation.minutes,
                         operation.margin_minutes, operation.group))
    return 'order-' + fingerprint(material)[:24]
