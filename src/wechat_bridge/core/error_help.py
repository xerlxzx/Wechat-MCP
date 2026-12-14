"""A short sentence and, when one exists, a terminal command for each error, next to its code.

The code and next_action stay the machine-readable contract. `message` says what to do (and what went wrong
when the code alone does not say it), in fixed text that never holds a path, a name or any other private
value. `fix_command` is the one terminal command that fixes the state; it is left out when the fix is not a
command (change the arguments, wait, ask the person). No fix_command runs key capture: setup always waits
for the person's consent.
"""
from .next_action import ACTIONS

# One message for each next_action; a code in CODE_MESSAGES gets its own message instead.
ACTION_MESSAGES = {
    "none": "No action is needed.",
    "install_requirements": "A required tool is missing. Run wechat-bridge doctor to see which one, then install it.",
    "run_discover": "The bridge is not set up on this Mac yet. Run wechat-bridge discover; it reads no messages.",
    "select_account": "More than one WeChat account is on this Mac. Ask the person which account to use.",
    "run_verify_keys": "A saved key does not open a database. Run wechat-bridge verify-keys and read its issues.",
    "ask_user_consent_for_setup": "A key capture is needed. Explain the setup to the person and wait for their yes.",
    "run_setup_recover": "An earlier setup did not finish. Run wechat-bridge setup recover with its plan ID.",
    "retry_later": "WeChat or the bridge is busy. Wait a few seconds, then try the same call once more.",
    "call_again": "The work continues on each call. Repeat the same call with the same arguments.",
    "fix_request": "An argument of this call is not valid. Change it and call again.",
    "ask_user": "Only the person can fix this, for example by opening WeChat or granting a permission.",
    "wait_for_project_update": "This WeChat build is not supported for this step yet. Do not run setup.",
    "stop_and_report": "No safe automatic step exists. Stop and report the error code.",
}

ACTION_COMMANDS = {
    "install_requirements": "wechat-bridge doctor",
    "run_discover": "wechat-bridge discover",
    "run_verify_keys": "wechat-bridge verify-keys",
    "run_setup_recover": "wechat-bridge setup recover --plan-id PLAN_ID",
}

CODE_MESSAGES = {
    "invalid_arguments": "An argument is unknown, of the wrong type or out of range. Pass full IDs from the page's ids table, not page aliases such as c3e26f7a1.",
    "invalid_time_range": "start and end must be ISO-8601 times with a timezone, for example 2026-01-31T09:00:00+08:00.",
    "invalid_timestamp": "A time must be ISO-8601 with a timezone, for example 2026-01-31T09:00:00+08:00.",
    "invalid_limit": "limit must be a whole number from 1 to 200.",
    "invalid_context_limit": "before plus after must be at most 100.",
    "invalid_content_limit": "max_bytes must be from 1 to 8388608.",
    "invalid_id": "An ID is not in the right form. Copy the full ID from an earlier result; a page alias such as c3e26f7a1 is not an ID.",
    "invalid_query": "The query must be 1 to 256 characters.",
    "invalid_filter": "A filter value is not one of the accepted values (see the tool's argument descriptions).",
    "invalid_parameters": "An argument value is not one of the accepted values.",
    "invalid_sort": "sort must be name or recent.",
    "invalid_order": "order must be desc or asc.",
    "start_required": "start is required: an ISO-8601 time with a timezone.",
    "invalid_cursor": "Pass the cursor exactly as returned, with the same other arguments.",
    "cursor_expired": "The cursor has expired. Start again without a cursor.",
    "invalid_representation": "representation must be auto, source or decoded.",
    "unsupported_representation": "Only images have a decoded representation. Use source.",
    "invalid_offset": "offset must be from 0 to the file size, and only source content takes an offset.",
    "content_too_large": "The content is larger than max_bytes. Pass offset=0 and follow next_offset, or raise max_bytes.",
    "conversation_not_found": "Find the ID again with list_conversations.",
    "contact_not_found": "Find the ID again with list_contacts.",
    "message_not_found": "Find the ID again with get_messages or search_messages.",
    "attachment_not_found": "Find the ID again with list_attachments.",
    "group_not_found": "This conversation is not a group, or the group is not on this Mac.",
    "moment_not_found": "Find the ID again with list_moments.",
    "index_building": "The search index is still being built. Repeat the same call.",
    "key_coverage_incomplete": "Some message databases have no verified key, so results can be incomplete. Run wechat-bridge verify-keys.",
    "source_busy": "WeChat is writing to its database. Wait a few seconds, then try the same call once more.",
    "call_timeout": "The call took too long. Narrow it with a conversation, time range or smaller limit, or try again.",
    "query_timeout": "The query took too long. Narrow it with a conversation, time range or smaller limit, or try again.",
    "unsupported_build": "This WeChat build is not supported yet. Do not run setup; wait for a project update.",
    "setup_build_unvalidated": "Setup is not validated for this WeChat build yet. Do not run setup; wait for a project update.",
    "send_disabled": "Sending is off (read-only mode). Only the person can turn it on: run wechat-bridge enable-send in a terminal, start the server without --read-only, then restart the client.",
    "refused_recipient_mismatch": "Nothing was sent: recipient_name is not this conversation's display name, nor a remark or nickname only it holds. Take the ID and name from one result. If more than one chat fits, ask the user.",
    "refused_context_mismatch": "Nothing was sent: the context message is not in this conversation. Take the ID and name from the result that holds it. Do not drop context_message_id to pass. If unsure, ask the user.",
    "refused_recipient_unverifiable": "Nothing was sent: this chat has no recent text message that only it holds, so its window cannot be told from another chat. A new text message in the chat fixes this. Tell the user.",
    "refused_chat_unverified": "Nothing was sent: the chat that WeChat opened under this name does not show this conversation's recent messages. It may be another chat or scrolled up. Do not call again; tell the user.",
    "send_cancelled": "The send was cancelled before anything was sent. Do not call again unless the user asks.",
    "send_confirmation_unavailable": "The send-message command has no terminal to ask the person in. Nothing was sent.",
    "cdn_download_disabled": "The CDN download is off. Only the person can turn it on, in a terminal.",
    "moments_unavailable": "Moments cannot be read on this Mac. Other tools still work.",
    "internal_error": "An unexpected error occurred. Stop and report the error code.",
}


# A (code, reason) pair here gets its own message instead of the code's.
REASON_MESSAGES = {
    ("invalid_id", "id_from_older_version"): ("This message or attachment ID is from an older version of the bridge. "
                                              "Read the message or attachment again to get its current ID."),
}


def error_help(code: str, action: str, reason: str | None = None) -> dict:
    """{'message'} for one error code, its next_action and its reason, plus 'fix_command' when one exists; fixed text only."""
    if action not in ACTIONS:
        action = "stop_and_report"
    message = REASON_MESSAGES.get((code, reason)) or CODE_MESSAGES.get(code) or ACTION_MESSAGES[action]
    command = ACTION_COMMANDS.get(action)
    return {"message": message} | ({"fix_command": command} if command else {})
