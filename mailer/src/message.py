from __future__ import annotations

import re
from collections.abc import Sequence
from email.message import EmailMessage

from .render import RenderedEmail

_CID_REF = re.compile(r'cid:([A-Za-z0-9._-]+)')


def build_message(
    rendered: RenderedEmail, *, sender: str, recipients: Sequence[str]
) -> EmailMessage:
    """Assemble multipart/alternative [ text/plain, multipart/related [ html, images ] ].

    Kept in its own module because this nesting is the single easiest thing to get
    subtly wrong, and it is trivially assertable once isolated.
    """
    msg = EmailMessage()
    msg["Subject"] = rendered.subject
    msg["From"] = sender
    msg["To"] = ", ".join(recipients)

    msg.set_content(rendered.text)
    msg.add_alternative(rendered.html, subtype="html")

    if not rendered.images:
        return msg

    # add_alternative appended the HTML part; related images attach to that part,
    # not to the top-level message, or clients will show them as attachments.
    # iter_parts() rather than get_payload(): the legacy accessor is untyped and
    # returns str | list[Message], which pyright cannot narrow.
    html_part = next(p for p in msg.iter_parts() if p.get_content_type() == "text/html")
    for cid, png in rendered.images.items():
        html_part.add_related(png, maintype="image", subtype="png", cid=f"<{cid}>")

    return msg


def referenced_cids(html: str) -> set[str]:
    """Every cid: the HTML points at — used by tests to prove nothing dangles."""
    return set(_CID_REF.findall(html))
