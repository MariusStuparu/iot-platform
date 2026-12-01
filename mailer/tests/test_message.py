from src.message import build_message, referenced_cids
from src.render import RenderedEmail

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16


def _rendered(**overrides) -> RenderedEmail:
    base = dict(
        subject="[Home] Daily report — 2026-09-24",
        html='<html><body><p>hi</p><img src="cid:breakdown"></body></html>',
        text="hi",
        images={"breakdown": PNG},
    )
    base.update(overrides)
    return RenderedEmail(**base)


def test_top_level_is_alternative_with_two_parts():
    msg = build_message(_rendered(), sender="a@example.com", recipients=["b@example.com"])
    assert msg.get_content_type() == "multipart/alternative"
    assert len(msg.get_payload()) == 2


def test_plain_text_comes_first():
    msg = build_message(_rendered(), sender="a@example.com", recipients=["b@example.com"])
    assert msg.get_payload()[0].get_content_type() == "text/plain"


def test_html_is_wrapped_in_related_with_the_image():
    msg = build_message(_rendered(), sender="a@example.com", recipients=["b@example.com"])
    related = msg.get_payload()[1]
    assert related.get_content_type() == "multipart/related"
    types = [p.get_content_type() for p in related.get_payload()]
    assert types == ["text/html", "image/png"]


def test_image_cid_matches_the_html_reference():
    rendered = _rendered()
    msg = build_message(rendered, sender="a@example.com", recipients=["b@example.com"])
    image = msg.get_payload()[1].get_payload()[1]
    assert image["Content-ID"] == "<breakdown>"
    assert image.get_content_disposition() == "inline"
    assert referenced_cids(rendered.html) == {"breakdown"}


def test_no_images_leaves_a_plain_alternative():
    msg = build_message(
        _rendered(images={}, html="<html><body><p>hi</p></body></html>"),
        sender="a@example.com",
        recipients=["b@example.com"],
    )
    assert msg.get_content_type() == "multipart/alternative"
    assert [p.get_content_type() for p in msg.get_payload()] == ["text/plain", "text/html"]


def test_multiple_recipients_are_joined():
    msg = build_message(
        _rendered(), sender="a@example.com", recipients=["b@example.com", "c@example.com"]
    )
    assert msg["To"] == "b@example.com, c@example.com"


def test_subject_and_sender_are_set():
    msg = build_message(_rendered(), sender="a@example.com", recipients=["b@example.com"])
    assert msg["Subject"] == "[Home] Daily report — 2026-09-24"
    assert msg["From"] == "a@example.com"
