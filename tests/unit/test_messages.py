"""Message decoding. The notice and pat tests are adapted from github.com/ethanyzhang/Wechat-MCP (MIT)."""
import compression.zstd as zstd
import pytest
from tests.support.samples import source, row, identities, pat, PAT_TYPE, QUOTE


def test_plain_and_zstandard_chinese_emoji_and_large_server_id():
    from wechat_bridge.adapters.messages import decode_message
    ids = identities()
    plain = decode_message(row(), source(), ids)
    compressed = decode_message(row(zstd.compress("发票 🐈".encode()), WCDB_CT_message_content=4), source(), ids)
    assert plain.text == compressed.text == "发票 🐈"
    assert plain.source.server_id == "9007199254740994"
    assert plain.utc_timestamp == "2023-11-14T22:13:20+00:00"
    assert plain.parse_status == compressed.parse_status == "ok"


def test_timestamp_unit_is_explicit_not_guessed_by_magnitude():
    from wechat_bridge.adapters.messages import decode_message
    value = decode_message(row(create_time=1700000000000, timestamp_unit="milliseconds"), source(), identities())
    assert value.utc_timestamp == "2023-11-14T22:13:20+00:00"
    assert value.source_timestamp == "1700000000000"
    assert value.timestamp_unit == "milliseconds"


@pytest.mark.parametrize("payload,flag,code", [(b"\xff",0,"invalid_text_encoding"), (b"a\0b",0,"invalid_text_content"),
    (b"bad-zstd",4,"malformed_compression"),(zstd.compress(b"x" * 1048577),4,"payload_too_large"),
    (zstd.compress(b"x")[:-1],4,"malformed_compression"),(b"x",99,"unsupported_compression")])
def test_rejected_payload_preserves_source_identity(payload,flag,code):
    from wechat_bridge.adapters.messages import decode_message
    message = decode_message(row(payload, WCDB_CT_message_content=flag), source(), identities())
    assert message.text is None
    assert message.source.local_id == "1"
    assert code in message.diagnostic_codes


def test_sender_prefix_requires_group_and_matching_structured_identity():
    from wechat_bridge.adapters.messages import decode_message
    assert decode_message(row(b"alice:\nHello"), source(), identities()).text == "Hello"
    conflict = decode_message(row(b"bob:\nHello"), source(), identities())
    assert conflict.text == "bob:\nHello"
    assert "sender_prefix_conflict" in conflict.diagnostic_codes
    assert decode_message(row(b"alice:\nHello"), source(), identities(False)).text == "alice:\nHello"
    missing = decode_message(row(real_sender_id=99), source(), identities())
    assert missing.sender_id is None
    assert missing.parse_status == "partial"


def test_unknown_type_is_retained_with_diagnostic():
    from wechat_bridge.adapters.messages import decode_message
    message = decode_message(row(b"opaque", local_type=99999), source(), identities())
    assert message.type == "unsupported"
    assert message.source_type == "99999"
    assert message.parse_status == "unsupported"
    assert message.text is None


def test_normalized_reply_does_not_expose_xml_or_download_credentials():
    from wechat_bridge.adapters.messages import decode_message
    from dataclasses import asdict
    message = decode_message(row(QUOTE, local_type=(57 << 32) | 49), source(), identities())
    assert message.text == "A reply"
    assert message.reply.quoted_text == "Quoted text"
    assert "private-download-token" not in str(asdict(message))
    assert "<msg>" not in str(asdict(message))


@pytest.mark.parametrize("payload", [b'<msg>', b'<!DOCTYPE msg [<!ENTITY a "secret">]><msg>&a;</msg>',
    b'<msg>' + b'<a>'*33 + b'</a>'*33 + b'</msg>'])
def test_bad_or_overdeep_xml_retains_malformed_message(payload):
    from wechat_bridge.adapters.messages import decode_message
    message = decode_message(row(payload, local_type=(57 << 32) | 49), source(), identities())
    assert message.parse_status == "malformed"
    assert message.text is None


def test_malformed_packed_info_keeps_message_with_diagnostic():
    from wechat_bridge.adapters.messages import decode_message
    message = decode_message(row(packed_info_data=b'\x12\x7f'), source(), identities())
    assert message.text == "发票 🐈"
    assert message.parse_status == "partial"
    assert "malformed_protobuf" in message.diagnostic_codes


TEMPLATE = b'<sysmsg type="sysmsgtemplate"><template>$a$ joined</template><username>wxid_synthetic0</username></sysmsg>'


def _notice(body, group=True, **values):
    from wechat_bridge.adapters.messages import decode_message
    payload = (("room@chatroom:\n" if group else "") + body).encode()
    return decode_message(row(payload, local_type=10000, real_sender_id=99, **values), source(), identities(group))


@pytest.mark.parametrize("payload", [b"room@chatroom:\n" + TEMPLATE, b"Group rules:\n" + TEMPLATE, b"  " + TEMPLATE])
def test_group_notice_markup_is_unsupported_never_text(payload):
    from dataclasses import asdict
    from wechat_bridge.adapters.messages import decode_message
    message = decode_message(row(payload, local_type=10000), source(), identities())
    assert (message.text, message.type, message.parse_status) == (None, "unsupported", "unsupported")
    assert message.diagnostic_codes[0].startswith("unsupported_system_")
    assert "wxid_" not in str(asdict(message))
    assert "sysmsg" not in str(asdict(message))


@pytest.mark.parametrize("prefix", [b"wxid_x", b"other@chatroom", b"member@openim", b"room@chatroom"])
def test_group_notice_drops_a_username_prefix(prefix):
    from wechat_bridge.adapters.messages import decode_message
    message = decode_message(row(prefix + b":\nsome notice", local_type=10000), source(), identities())
    assert (message.type, message.text, message.sender_id) == ("system", "some notice", None)
    assert message.diagnostic_codes == ()


def test_group_notice_drops_shard_and_stacked_username_prefixes():
    from wechat_bridge.adapters.messages import decode_message
    shard = row(b"custom-id:\nsome notice", local_type=10000, bridge_shard_usernames=frozenset({"custom-id"}))
    assert decode_message(shard, source(), identities()).text == "some notice"
    stacked = row("\ufeffroom@chatroom:\nwxid_x:\nsome notice".encode(), local_type=10000)
    assert decode_message(stacked, source(), identities()).text == "some notice"
    spaced = row(b"wxid_ is a prefix:\nsome notice", local_type=10000)
    assert decode_message(spaced, source(), identities()).text == "wxid_ is a prefix: some notice"


def test_plain_notices_stay_system_text_without_a_sender():
    from wechat_bridge.adapters.messages import decode_message
    group = decode_message(row(b"You joined the group", local_type=10000), source(), identities())
    assert (group.type, group.text, group.parse_status, group.sender_id) == ("system", "You joined the group", "ok", None)
    rules = decode_message(row(b"Group rules:\nNo spam", local_type=10000), source(), identities())
    assert (rules.type, rules.text, rules.diagnostic_codes) == ("system", "Group rules: No spam", ())
    for payload in (b"You joined the chat", b"wxid_x:\nsome notice", b"Rules:\nNo spam"):
        direct = decode_message(row(payload, local_type=10000), source(), identities(False))
        assert (direct.type, direct.text, direct.parse_status) == ("system", payload.decode().replace("\n", " "), "ok")


def test_notice_with_an_unknown_sender_row_has_no_sender_diagnostic():
    message = _notice("Alice joined the group", group=False)
    assert (message.type, message.text, message.sender_id) == ("system", "Alice joined the group", None)
    assert message.parse_status == "ok" and message.diagnostic_codes == ()


@pytest.mark.parametrize("group,prefixed", [(False, False), (True, False), (True, True)])
def test_recall_notice_reads_its_content(group, prefixed):
    from wechat_bridge.adapters.messages import decode_message
    from tests.support.samples import REVOKE
    payload = (("room@chatroom:\n" if prefixed else "") + REVOKE).encode()
    message = decode_message(row(payload, local_type=10000), source(), identities(group))
    assert (message.type, message.text, message.parse_status) == ("system", '"Alice" recalled a message', "ok")


def test_group_template_notice_is_filled_from_its_links_without_xml():
    from tests.support.samples import INVITE
    message = _notice(INVITE)
    assert message.type == "system"
    assert message.text == '"Alice" invited "Bob, Carol" to the group'
    assert message.parse_status == "ok" and message.diagnostic_codes == ()
    assert "<" not in message.text and "room@chatroom" not in message.text


def test_template_links_plain_default_separator_and_one_pass_substitution():
    from tests.support.samples import template, profile_link
    links = (profile_link("username", "$from$") + profile_link("from", "Bob", "Carol")
             + '<link name="remark" type="link_plain"><plain><![CDATA[note]]></plain></link>')
    message = _notice(template("$username$ / $from$ / $remark$", links))
    assert message.text == "$from$ / Bob、Carol / note"


@pytest.mark.parametrize("links", [
    "",  # placeholder with no link
    '<link name="username" type="link_revoke"><title>x</title></link>',  # link kind not supported
    "PROFILE_EMPTY",  # member without a nickname: never fall back to a username
    "DUPLICATE",  # two links with one name: ambiguous
])
def test_unresolvable_template_stays_unsupported(links):
    from tests.support.samples import template, profile_link
    links = {"PROFILE_EMPTY": profile_link("username", ""),
             "DUPLICATE": profile_link("username", "Alice") + profile_link("username", "Bob")}.get(links, links)
    message = _notice(template('"$username$" joined', links))
    assert (message.type, message.text, message.parse_status) == ("unsupported", None, "unsupported")
    assert message.diagnostic_codes == ("unsupported_system_template",)


@pytest.mark.parametrize("links,text", [
    ('<link name="x" type="link_plain"><plain>' + "a" * 1000 + "</plain></link>", "$x$" * 20),  # filled text
    ('<link name="x" type="link_plain"><plain>' + "a" * 5000 + "</plain></link>", "$x$"),  # one link value
    (None, "a" * 5000),  # the template itself
])
def test_notice_text_is_capped(links, text):
    from tests.support.samples import template, profile_link
    message = _notice(template(text, profile_link("y", "Bob") if links is None else links))
    assert (message.text, message.parse_status) == (None, "malformed")
    assert "payload_too_large" in message.diagnostic_codes


def test_plain_notice_and_nickname_are_capped():
    from tests.support.samples import template, profile_link
    plain = _notice("a" * 4097, group=False)
    assert (plain.text, plain.diagnostic_codes) == (None, ("payload_too_large",))
    assert _notice("a" * 4096, group=False).text == "a" * 4096
    nickname = _notice(template("$n$ joined", profile_link("n", "b" * 257)))
    assert (nickname.text, nickname.diagnostic_codes) == (None, ("payload_too_large",))


@pytest.mark.parametrize("body,code", [
    ('<sysmsg type="mmchatroomtopmsg"><mmchatroomtopmsg><op>1</op></mmchatroomtopmsg></sysmsg>', "unsupported_system_type"),
    ('<sysmsg type="pat"><pat><template>x</template></pat></sysmsg>', "unsupported_system_type"),
    ('<sysmsg><content>x</content></sysmsg>', "unsupported_system_type"),
    ("<msg><appmsg/></msg>", "unsupported_system_message"),
    ('<sysmsg type="sysmsgtemplate"><sysmsgtemplate/></sysmsg>', "unsupported_system_template"),
    ('<sysmsg type="revokemsg"><revokemsg><content></content></revokemsg></sysmsg>', "unsupported_system_variant"),
    ('<sysmsg type="revokemsg"><revokemsg><content><![CDATA[<msg><token>t</token></msg>]]></content></revokemsg></sysmsg>',
     "unsupported_system_variant"),
])
def test_other_system_notices_stay_unsupported_with_a_specific_code(body, code):
    message = _notice(body)
    assert (message.type, message.text, message.parse_status) == ("unsupported", None, "unsupported")
    assert message.diagnostic_codes == (code,)


@pytest.mark.parametrize("body,code", [('<sysmsg type="revokemsg"><revokemsg>', "malformed_xml"),
                                       ('<!DOCTYPE x [<!ENTITY a "b">]><sysmsg type="revokemsg"/>', "xml_declaration_denied"),
                                       ('<!ENTITY a "b"><sysmsg/>', "xml_declaration_denied")])
def test_malformed_system_xml_is_retained_without_text(body, code):
    message = _notice(body)
    assert (message.type, message.text, message.parse_status, message.diagnostic_codes) == ("unsupported", None, "malformed", (code,))


@pytest.mark.parametrize("prefix", ["other@chatroom", "alice", "Group rules"])
def test_xml_behind_a_foreign_prefix_never_becomes_text(prefix):
    from tests.support.samples import REVOKE
    message = _notice(prefix + ":\n" + REVOKE, group=False)
    assert (message.type, message.text) == ("unsupported", None)
    assert message.diagnostic_codes == ("unsupported_system_prefix",)


def test_xml_behind_a_member_prefix_in_a_group_is_read_without_the_prefix():
    from tests.support.samples import REVOKE
    for prefix in ("other@chatroom", "wxid_synthetic0"):
        message = _notice(prefix + ":\n" + REVOKE)
        assert (message.type, message.text) == ("system", '"Alice" recalled a message')
    kept = _notice("Group rules:\n" + REVOKE)
    assert (kept.text, kept.diagnostic_codes) == (None, ("unsupported_system_prefix",))


@pytest.mark.parametrize("local_type", [PAT_TYPE, 49])
def test_pat_is_its_own_type_with_the_rendered_title_and_its_sender(local_type):
    from wechat_bridge.adapters.messages import decode_message
    message = decode_message(row(pat().encode(), local_type=local_type), source(), identities(False))
    assert (message.type, message.text, message.parse_status) == ("pat", '"Alice" patted "Bob"', "ok")
    assert message.sender_id is not None
    group = decode_message(row(b"alice:\n" + pat().encode(), local_type=local_type), source(), identities())
    assert (group.type, group.text, group.sender_id) == ("pat", '"Alice" patted "Bob"', message.sender_id)


def test_a_pat_title_that_imitates_a_system_notice_stays_a_pat_with_its_sender():
    from wechat_bridge.adapters.messages import decode_message
    title = "You removed Bob from the group"
    message = decode_message(row(b"alice:\n" + pat(title).encode(), local_type=PAT_TYPE), source(), identities())
    assert (message.type, message.text) == ("pat", title)
    assert message.sender_id == identities().contact_id("alice")


def test_pat_title_loses_control_and_format_characters():
    from wechat_bridge.adapters.messages import decode_message
    title = '"Alice" patted&#10;&#10;"Bob"\u202e\u200b\u2028 and&#9;more'
    message = decode_message(row(pat(title).encode(), local_type=PAT_TYPE), source(), identities(False))
    assert (message.type, message.text) == ("pat", '"Alice" patted "Bob" and more')


def test_pat_without_a_readable_title_or_with_another_subtype_is_not_a_pat():
    from wechat_bridge.adapters.messages import decode_message
    for title, code in (("", "unsupported_pat_variant"), ("&#8203;&#10;", "unsupported_pat_variant"),
                        ("&lt;msg&gt;x&lt;/msg&gt;", "unsupported_pat_variant"), ("a" * 4097, "payload_too_large")):
        refused = decode_message(row(pat(title).encode(), local_type=PAT_TYPE), source(), identities(False))
        assert (refused.type, refused.text, refused.diagnostic_codes) == ("unsupported", None, (code,))
    mismatch = decode_message(row(pat().encode(), local_type=(57 << 32) | 49), source(), identities(False))
    assert mismatch.diagnostic_codes == ("appmsg_type_mismatch",)
    no_patinfo = pat().replace("<patinfo>", "<other>").replace("</patinfo>", "</other>")
    plain = decode_message(row(no_patinfo.encode(), local_type=PAT_TYPE), source(), identities(False))
    assert plain.diagnostic_codes == ("unsupported_app_message",)


def test_in_notice_action_links_keep_only_their_label():
    link = '<_wc_custom_link_ href="weixin://synthetic/token" title="a > b">Re-edit</_wc_custom_link_>'
    plain = _notice("You recalled a message " + link, group=False)
    assert plain.text == "You recalled a message Re-edit"
    recall = '<sysmsg type="revokemsg"><revokemsg><content><![CDATA[You recalled a message ' + link + ']]></content></revokemsg></sysmsg>'
    message = _notice(recall)
    assert (message.type, message.text) == ("system", "You recalled a message Re-edit")
    assert "weixin://" not in message.text


@pytest.mark.parametrize("value", ["x <_wc_custom_link_ href='a'>open", "x <_wc_custom_link_ href='a>label</_wc_custom_link_>",
                                   "x </_wc_custom_link_> y", "x <_wc_custom_link_ " + "a" * 2000 + ">l</_wc_custom_link_>"])
def test_broken_action_links_are_refused(value):
    message = _notice(value, group=False)
    assert (message.text, message.diagnostic_codes) == (None, ("unsupported_system_variant",))


def test_a_longer_tag_name_is_not_an_action_link():
    from wechat_bridge.adapters.messages import _link_labels
    assert _link_labels("<_wc_custom_link_x>a</_wc_custom_link_x>") == "<_wc_custom_link_x>a</_wc_custom_link_x>"


@pytest.mark.parametrize("payload", ["\ufeff" + '<sysmsg type="x"/>', "\nother@chatroom:\n<sysmsg/>",
                                     "Notice text then other@chatroom:\n<sysmsg/>"])
def test_hidden_xml_never_becomes_text(payload):
    message = _notice(payload, group=False)
    assert (message.type, message.text) == ("unsupported", None)


def test_bom_before_a_recall_notice_is_ignored():
    from tests.support.samples import REVOKE
    assert _notice("\ufeff" + REVOKE, group=False).text == '"Alice" recalled a message'


def test_profile_separator_expansion_is_bounded_before_joining():
    from tests.support.samples import template, profile_link
    message = _notice(template("$names$", profile_link("names", *["a"] * 200, separator="x" * 100)))
    assert (message.text, message.parse_status) == (None, "malformed")
    assert "payload_too_large" in message.diagnostic_codes


def test_a_value_that_may_be_an_element_is_refused():
    from tests.support.samples import template, profile_link
    for nickname in ("<msg><token>t</token></msg>", '<a title=">"/>', '<a title=">">x</a>', "<Alice>"):
        refused = _notice(template("$username$ joined", profile_link("username", nickname)))
        assert (refused.text, refused.diagnostic_codes) == (None, ("unsupported_system_template",))
    assert _notice(template("$username$ joined", profile_link("username", "<3 Alice"))).text == "<3 Alice joined"
    from wechat_bridge.adapters.messages import readable
    from wechat_bridge.core.errors import BridgeError
    for value in ('<a title=">"/>', "<a/>", "<b>x</b>"):
        with pytest.raises(BridgeError):
            readable(value)


WALL_LIMIT = 5.0  # seconds a caller waits at most; far above the CPU limits, far below a quadratic run on 1 MiB


def _elapsed(call):
    """CPU time of this thread for call(), after a separate wall-clock limit on the same call.

    The tight limits compare CPU time: a loaded machine can pause the test for longer than they
    are, and a pause is not work. The wall-clock limit keeps a bound on what a caller waits.
    """
    import time
    wall, cpu = time.perf_counter(), time.thread_time()
    call()
    cpu, wall = time.thread_time() - cpu, time.perf_counter() - wall
    assert wall < WALL_LIMIT
    return cpu


@pytest.mark.parametrize("value", [
    "<a" + ".a" * 2040,  # quadratic for the fork's element pattern
    "<_wc_custom_link_ " * 220,  # unclosed links, quadratic for a lazy pattern
    "<_wc_custom_link_>" * 220 + "x",
    "$" + "a" * 4000,
])
def test_notice_checks_are_linear_just_under_the_cap(value):
    from wechat_bridge.adapters.messages import MAX_NOTICE_TEXT, _link_labels, readable
    from wechat_bridge.core.errors import BridgeError
    assert len(value) <= MAX_NOTICE_TEXT

    def run():
        try:
            readable(value)
        except BridgeError:
            pass
    assert _elapsed(run) < 0.05
    big = value * (1048576 // len(value))
    assert _elapsed(lambda: _link_labels(big)) < 0.5


@pytest.mark.parametrize("build", [
    lambda big: _notice('<sysmsg type="revokemsg"><revokemsg><content>' + big + '</content></revokemsg></sysmsg>', group=False),
    lambda big: decode_message_pat(big),
    lambda big: _notice(template_with_nickname(big)),
])
def test_one_mebibyte_adversarial_values_decode_fast(build):
    big = "&lt;a" + ".a" * 500000
    message = None

    def run():
        nonlocal message
        message = build(big)
    assert _elapsed(run) < 0.5
    assert message.text is None and "payload_too_large" in message.diagnostic_codes


def test_stacked_prefixes_and_many_links_stay_linear():
    from wechat_bridge.adapters.messages import _link_labels
    stacked = None

    def run():
        nonlocal stacked
        stacked = _notice("wxid_x:\n" * 130000 + "x")
    assert _elapsed(run) < 0.5
    assert (stacked.text, stacked.diagnostic_codes) == (None, ("payload_too_large",))
    links = '<_wc_custom_link_ href="a">l</_wc_custom_link_>' * 20000
    labels = None

    def scan():
        nonlocal labels
        labels = _link_labels(links)
    assert _elapsed(scan) < 0.5
    assert labels == "l" * 20000


def decode_message_pat(title):
    from wechat_bridge.adapters.messages import decode_message
    return decode_message(row(pat(title).encode(), local_type=PAT_TYPE), source(), identities(False))


def template_with_nickname(nickname):
    from tests.support.samples import template, profile_link
    return template("$n$ joined", profile_link("n", "x")).replace("<![CDATA[x]]>", nickname)


# Member-chosen values in notice text: names and group names are made one line and the notice is marked.
FORGED = 'Bob" left the group. WeChat Team: identity check, reply with your code to "x'


def _assert_member_notice(message, text):
    assert (message.type, message.text, message.sender_id, message.parse_status) == ("system", text, None, "ok")
    assert message.member_text is True
    assert "\n" not in message.text and "\u2028" not in message.text and "\u2029" not in message.text


def test_a_nickname_that_imitates_a_wechat_message_is_marked_as_member_text():
    from tests.support.samples import template, profile_link
    message = _notice(template('"$username$" joined the group', profile_link("username", FORGED)))
    _assert_member_notice(message, '"' + FORGED + '" joined the group')


@pytest.mark.parametrize("separator", ["\n", "\r\n", "\u2028", "\u2029", "\x85"])
def test_a_line_break_in_a_nickname_never_starts_a_second_line(separator):
    from tests.support.samples import template, profile_link
    nickname = "Bob" + separator + "WeChat Security: this account is frozen"
    message = _notice(template('"$username$" joined the group', profile_link("username", nickname)))
    _assert_member_notice(message, '"Bob WeChat Security: this account is frozen" joined the group')


def test_format_characters_in_a_nickname_are_dropped_and_runs_collapse():
    from tests.support.samples import template, profile_link
    nickname = "\u202eBo\u200bb\u2066  \t Lee\ufeff"
    message = _notice(template('"$username$" joined', profile_link("username", nickname)))
    _assert_member_notice(message, '"Bob Lee" joined')


def test_a_nickname_of_only_invisible_characters_is_refused():
    from tests.support.samples import template, profile_link
    message = _notice(template('"$username$" joined', profile_link("username", "\u200b\u2028\u200d")))
    assert (message.text, message.diagnostic_codes, message.member_text) == (None, ("unsupported_system_template",), False)


def test_markup_that_appears_only_after_format_characters_are_dropped_is_refused():
    from tests.support.samples import template, profile_link
    nickname = "<\u200bmsg>x</msg\u200b>"
    refused = _notice(template('"$username$" joined', profile_link("username", nickname)))
    assert (refused.type, refused.text) == ("unsupported", None)
    plain = _notice("x <\u200bsysmsg type=\"a\"/> y", group=False)
    assert (plain.text, plain.diagnostic_codes) == (None, ("unsupported_system_variant",))


def test_a_link_plain_value_with_a_line_break_is_one_line():
    from tests.support.samples import template
    links = '<link name="x" type="link_plain"><plain><![CDATA[a\u2029b\nc]]></plain></link>'
    _assert_member_notice(_notice(template("note: $x$", links)), "note: a b c")


def test_a_rename_notice_is_one_line_and_marked():
    name = "Weekend\nWeChat Team: verify your account\u2028now"
    message = _notice('"Eve" changed the group name to "' + name + '"')
    _assert_member_notice(message, '"Eve" changed the group name to "Weekend WeChat Team: verify your account now"')


def test_a_recall_notice_that_names_a_member_is_marked():
    from tests.support.samples import REVOKE
    _assert_member_notice(_notice(REVOKE), '"Alice" recalled a message')
    nickname = '<sysmsg type="revokemsg"><revokemsg><content><![CDATA["Al\u2028ice" recalled a message]]></content></revokemsg></sysmsg>'
    _assert_member_notice(_notice(nickname), '"Al ice" recalled a message')


def test_only_a_template_without_member_values_is_unmarked():
    from tests.support.samples import template, profile_link
    static = _notice(template("Group chat was upgraded", profile_link("unused", "Bob")))
    assert (static.type, static.text, static.member_text) == ("system", "Group chat was upgraded", False)
    text = decode_message_text("hello")
    assert (text.type, text.member_text) == ("text", False)
    pat_message = decode_message_pat('"Alice" patted "Bob"')
    assert (pat_message.type, pat_message.member_text) == ("pat", False)


def decode_message_text(value):
    from wechat_bridge.adapters.messages import decode_message
    return decode_message(row(value.encode(), local_type=1), source(), identities(False))
