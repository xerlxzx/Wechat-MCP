"""Moments parsing: bounded, never raises for bad content, and copies only whitelisted fields."""
import json
from dataclasses import asdict

from tests.support.moments import comment, like, post
from wechat_bridge.adapters import moments
from wechat_bridge.adapters.identity import IdentityLookup

IDENTITIES = IdentityLookup("account-synthetic", bytes(range(32)))


def parse(content, **arguments):
    return moments.parse_moment(42, "fictional-alice", content, IDENTITIES, **arguments)


def test_unreadable_content_gives_a_status_record_without_text():
    assert parse(None).parse_status == "oversize"
    assert parse(b"x" * (moments.MAX_CONTENT_BYTES + 1)).diagnostic_codes == ("moment_content_oversize",)
    assert parse("<SnsDataItem>\0</SnsDataItem>").diagnostic_codes == ("moment_invalid_text_content",)
    assert parse(b"<SnsDataItem>\xff</SnsDataItem>").diagnostic_codes == ("moment_invalid_text_encoding",)
    assert parse('<!DOCTYPE a [<!ENTITY b "c">]><SnsDataItem/>').diagnostic_codes == ("moment_xml_declaration_denied",)
    assert parse('<!ENTITY b "c"><SnsDataItem/>').diagnostic_codes == ("moment_xml_declaration_denied",)
    assert parse("<Other><TimelineObject/></Other>").diagnostic_codes == ("moment_unexpected_structure",)
    assert parse("<a>" * 40 + "</a>" * 40).diagnostic_codes == ("moment_xml_structure_limit",)
    for record in (parse(None), parse("<broken")):
        assert record.text is None and record.author_id.startswith("contact_") and record.moment_id.startswith("moment_")


def test_lists_media_and_text_are_capped():
    comments = "".join(comment("fictional-bob", "n", f"c{i}", 1800000000 + i) for i in range(150))
    likes = "".join(like("fictional-bob", "n", 1800000000 + i) for i in range(250))
    record = parse(post(42, "fictional-alice", "t" * (moments.MAX_TEXT + 5), 1800000000, comments=comments, likes=likes, count=40))
    assert record.parse_status == "ok" and len(record.text) == moments.MAX_TEXT and record.text_truncated
    assert len(record.comments) == moments.MAX_COMMENTS and record.comment_count == 150 and record.comments_truncated
    assert record.comments[-1]["text"] == "c149" and record.comments[0]["text"] == "c50"
    assert len(record.likes) == moments.MAX_LIKES and record.like_count == 250 and record.likes_truncated
    assert len(record.media) == moments.MAX_MEDIA and record.media_count == 40


def test_only_whitelisted_values_are_copied():
    record = asdict(parse(post(42, "fictional-alice", "hello", 1800000000, comments=comment("fictional-bob", "n", "x", 1800000001))))
    text = json.dumps(record, ensure_ascii=False)
    for value in ("fictional-alice", "fictional-bob", "media.invalid", "SYNTH", "777001", "12.3456", "9 Synthetic Lane"):
        assert value not in text, value
    assert set(record["media"][0]) == {"type_code", "kind_inferred", "width", "height"}


def test_unknown_delete_flag_drops_comment_text_and_odd_values_are_left_out():
    xml = post(42, "fictional-alice", "hello", 1800000000,
               comments=comment("fictional-bob", "n", "kept only when live", 1800000001, deleted=5))
    xml = xml.replace('width="640"', 'width="9' + "9" * 20 + '"').replace('poiName="Invented Teahouse"', 'poiName=" "')
    record = parse(xml)
    assert record.comments[0]["deleted"] is None and record.comments[0]["text"] is None
    assert record.media[0]["width"] is None and record.location == {"poi_name": None, "city": "Sample City"}


def test_time_falls_back_to_the_feed_then_to_none():
    xml = post(42, "fictional-alice", "hello", None, created_tag=False)
    assert parse(xml, fallback_time=1800000000).utc_timestamp == "2027-01-15T08:00:00+00:00"
    missing = parse(xml)
    assert (missing.utc_timestamp, missing.time_sort, missing.parse_status) == (None, moments.NO_TIME, "partial")


def test_a_notification_with_bad_values_is_kept_with_codes():
    row = {"local_id": 7, "create_time": "soon", "type": 2, "feed_id": None, "is_unread": None, "from_username": "\0",
           "from_nickname": "n" * 300, "to_username": None, "content": "", "del_status": None, "is_relative_me": "yes"}
    record = moments.notification(row, IDENTITIES, "database-synthetic", "SnsMessage_tmp3")
    assert record.parse_status == "partial" and record.time_sort == moments.NO_TIME
    assert record.diagnostic_codes == ("notification_invalid_time", "notification_unknown_delete_flag")
    assert record.kind_inferred == "unknown" and record.from_id is None and len(record.from_nickname) == moments.MAX_NAME
    assert record.moment_id is None and record.involves_me is None and record.text is None
