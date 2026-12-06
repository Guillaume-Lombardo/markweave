"""Shared outbound boundary for application-initiated HTTP and its secrets.

``markweave.egress.transport`` is the only egress path for application-initiated
outbound HTTP: it validates destinations, resolves and pins DNS on every call,
refuses redirects, and bounds time and response size. ``markweave.egress.secrets``
seals the operator-keyed secrets that such destinations need at rest. Neither
module depends on a feature that uses it.
"""
