"""Ordinary, quote-rich Markdown for forward-conversion regression tests."""

NESTED_QUOTATION = "## Example\n\n" + "> " * 18 + "<em>Private quotation</em>\n"

_EXCERPTS = {
    "technical": b"""> The following measurements use the production configuration.
>
> | Scenario | Result | Notes |
> | --- | --- | --- |
> | Cold start | 120 ms | Includes initialization |
> | Warm start | 45 ms | Uses a cached connection |
>
> ```text
> settings = load_settings()
> print(settings.region)
> ```
>
> - Confirm the environment.
> - Record the result in the runbook.

""",
    "email": b"""> From: Operations
> Subject: Release handover
>
> The release is ready for validation. Please check the deployment and
> record the status in the handover notes when you finish.
>
> On Monday, Support wrote:
>
> > The staging checks passed. The release notes and runbook are attached
> > to the handover. The next check is scheduled for Thursday morning.

""",
    "outline": b"""> ### Release notes
>
> The handover includes the checks from staging and the production rollout.
>
> ---
>
> - Check the rollout dashboard.
> - Review the deployment notes with the next shift.
>
> ### Follow-up
>
> Put any open questions in the handover.

""",
}


def quoted_document(kind: str, max_bytes: int) -> bytes:
    """Fill the document to within one complete excerpt of the size limit."""
    header = b"## Handover\n\n"
    excerpt = b"".join(_EXCERPTS.values()) if kind == "mixed" else _EXCERPTS[kind]
    return header + excerpt * ((max_bytes - len(header)) // len(excerpt))
