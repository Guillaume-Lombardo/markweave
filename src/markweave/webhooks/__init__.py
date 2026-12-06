"""Signed, content-free forward-conversion webhooks (D9).

Endpoints are owner-managed and sealed at rest. Terminal forward-conversion
transitions enqueue outbox rows in the same transaction as the job update; a
dispatcher in the API process delivers them through ``markweave.egress`` only.
"""
