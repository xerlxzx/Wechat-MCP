"""The WeChat window may show a chat under another name than the one the databases give as its display name: a
remark, a nickname, or the interface label of a system chat. The sender tries each unique name in the chat list, and
the proof text still decides which chat it is."""
import pytest

from wechat_bridge.core.errors import BridgeError
from wechat_bridge.send.driver import UiError
from wechat_bridge.send.recipient import Recipient, _resolve

from tests.unit.test_send import Fake, build, code

from tests.unit.test_send import CONV  # noqa: E402
STORED = '文件传输助手'


class Listed(Fake):
    """A chat list that holds only the names in listed."""
    def __init__(self, listed, **kwargs):
        super().__init__(title='nobody', **kwargs)
        self.listed, self.tried = set(listed), []

    def open_chat(self, pid, name, kind):
        self.tried.append(name)
        if name not in self.listed:
            self.calls.append('open')
            raise UiError('chat_not_in_list')
        super().open_chat(pid, name, kind)


def sender_for(tmp_path, driver, windows, later=None):
    sender, driver, log, _ = build(tmp_path, driver, name=STORED)
    answers = iter([Recipient(STORED, 'direct', 1, ('older',), windows)] + ([later] if later else []))
    last = []

    def resolve(conversation_id):
        last[:] = [next(answers, last[0] if last else None)]
        return last[0]
    sender.resolve = resolve
    return sender


def test_a_chat_that_the_list_shows_under_its_label_is_opened_and_sent_under_that_label(tmp_path):
    driver = Listed({'File Transfer'})
    reply = sender_for(tmp_path, driver, (STORED, 'File Transfer')).send(CONV, STORED, 'hello')
    assert reply['state'] == 'sent'
    assert driver.tried == [STORED, 'File Transfer'] and driver.title == 'File Transfer'
    assert driver.bubbles[-1] == 'hello'


def test_the_stored_name_is_tried_first(tmp_path):
    driver = Listed({STORED, 'File Transfer'})
    assert sender_for(tmp_path, driver, (STORED, 'File Transfer')).send(CONV, STORED, 'hello')['state'] == 'sent'
    assert driver.tried == [STORED]


def test_without_other_names_a_chat_that_is_not_listed_is_refused(tmp_path):
    driver = Listed({'File Transfer'})
    assert code(lambda: sender_for(tmp_path, driver, ()).send(CONV, STORED, 'hello')) == 'refused_chat_not_in_list'
    assert driver.tried == [STORED] and 'set:hello' not in driver.calls


def test_another_refusal_of_the_open_step_is_not_tried_under_another_name(tmp_path):
    class Ambiguous(Listed):
        def open_chat(self, pid, name, kind):
            self.tried.append(name)
            raise UiError('chat_name_ambiguous')
    driver = Ambiguous(set())
    assert code(lambda: sender_for(tmp_path, driver, (STORED, 'File Transfer')).send(CONV, STORED, 'hi')) == 'refused_chat_ambiguous'
    assert driver.tried == [STORED]


def test_a_label_still_needs_a_proof_text_in_the_window(tmp_path):
    driver = Listed({'File Transfer'})
    driver.bubbles = ['a message of some other chat']
    assert code(lambda: sender_for(tmp_path, driver, (STORED, 'File Transfer')).send(CONV, STORED, 'hi')) == 'refused_chat_unverified'
    assert 'click' not in driver.calls and driver.composer == ''


def test_names_that_change_during_the_send_refuse_it(tmp_path):
    driver = Listed({'File Transfer'})
    later = Recipient(STORED, 'direct', 1, ('older',), ())
    assert code(lambda: sender_for(tmp_path, driver, (STORED, 'File Transfer'), later).send(CONV, STORED, 'hi')) == 'refused_state_changed'
    assert 'click' not in driver.calls


class Repo:
    def __init__(self, conversations, contacts):
        self.data = (conversations, contacts)
    def directory(self):
        return self.data
    def proof_texts(self, conversation_id):
        return ('older',)


def conv(cid, username, name, kind='direct'):
    return {'conversation_id': cid, 'source_username': username, 'display_name': name, 'kind': kind}


def contact(username, display, remark='', nickname=''):
    return {'source_username': username, 'display_name': display, 'remark': remark, 'nickname': nickname}


def test_the_file_transfer_chat_gets_its_interface_label():
    repo = Repo([conv(CONV, 'filehelper', STORED)], [contact('filehelper', STORED, nickname=STORED)])
    assert _resolve(repo, CONV, True).window_names == (STORED, 'File Transfer')


def test_a_person_gets_the_remark_and_nickname_that_no_one_else_holds():
    repo = Repo([conv(CONV, 'fictional-dana', 'Dana Quill')],
                [contact('fictional-dana', 'Dana Quill', remark='Dana Quill', nickname='danaq_88')])
    assert _resolve(repo, CONV, True).window_names == ('Dana Quill', 'danaq_88')


@pytest.mark.parametrize('holder', [contact('fictional-other', 'File Transfer'), contact('fictional-other', 'x', remark='FILE TRANSFER'),
                                    contact('fictional-other', 'x', nickname='File' + chr(0x200B) + 'Transfer')])
def test_a_label_that_another_account_holds_or_looks_like_is_not_used(holder):
    repo = Repo([conv(CONV, 'filehelper', STORED)], [contact('filehelper', STORED), holder])
    assert _resolve(repo, CONV, True).window_names == ()


def test_a_chat_with_a_shared_display_name_gets_no_other_names():
    repo = Repo([conv(CONV, 'filehelper', STORED)], [contact('filehelper', STORED), contact('fictional-other', STORED)])
    recipient = _resolve(repo, CONV, True)
    assert recipient.name_count == 2 and recipient.window_names == ()


def test_an_unsafe_other_name_is_not_used():
    repo = Repo([conv(CONV, 'fictional-dana', 'Dana Quill')], [contact('fictional-dana', 'Dana Quill', nickname='Da' + chr(0x202E) + 'na')])
    assert _resolve(repo, CONV, True).window_names == ()


def test_the_caller_may_name_the_chat_by_any_of_its_unique_names(tmp_path):
    driver = Listed({'File Transfer'})
    assert sender_for(tmp_path, driver, (STORED, 'File Transfer')).send(CONV, 'File Transfer', 'hello')['state'] == 'sent'


def test_a_name_that_is_not_one_of_the_chat_names_is_refused(tmp_path):
    driver = Listed({'File Transfer'})
    assert code(lambda: sender_for(tmp_path, driver, (STORED, 'File Transfer')).send(CONV, 'Files', 'hi')) == 'refused_recipient_mismatch'
    assert driver.calls == []
