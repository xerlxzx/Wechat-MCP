"""Public errors contain codes, never source material."""

# Redacted reasons for an unsupported_build refusal of an unlisted build, for
# the check that stopped the ui_automation helper (ui_automation_unverified) and
# for an unreadable text index (text_index_unavailable). Each is a fixed word;
# none carries a path, name or count.
REFUSAL_REASONS = frozenset({"invalid_version", "no_baseline", "invalid_baseline", "state_permissions",
                             "missing_key", "key_coverage_incomplete", "schema_changed", "new_table",
                             "not_frontmost", "search_field_not_found", "search_field_not_verified",
                             "search_value_not_set", "search_field_ambiguous", "result_ambiguous",
                             "no_ax_action", "window_not_on_current_space", "search_field_not_empty",
                             "private_api_missing", "wechat_not_running", "wechat_process_ambiguous",
                             "window_not_found", "chat_list_not_found", "main_window_ambiguous",
                             "chat_not_in_recent_list", "press_failed", "open_not_confirmed",
                             "press_not_confirmed", "row_ambiguous",
                             "not_present", "key_missing", "unsupported_schema", "unreadable"})
# session_activity_unavailable: the SessionTable column that unread_only or sort="recent" needs is missing.
REFUSAL_REASONS = REFUSAL_REASONS | frozenset({"unread_count_missing", "last_timestamp_missing"})
# fetch (ax_fetch.py): the check that stopped the download through Accessibility.
REFUSAL_REASONS |= {"mode_not_offspace", "file_name_unavailable", "chat_window_not_found", "chat_window_ambiguous",
                    "message_list_not_found", "message_list_ambiguous", "file_not_in_loaded_messages",
                    "file_row_ambiguous", "download_control_ambiguous"}
REFUSAL_REASONS |= {"row_too_large", "chat_name_ambiguous", "chat_name_unsafe"}
# invalid_id: a message or attachment ID made before v0.4.0. Read the message or attachment again to get its new ID.
REFUSAL_REASONS |= {"id_from_older_version"}


class BridgeError(Exception):
    """Snake_case error code; native_code carries the SQLite result code when one applies.

    reason, when given, must be one of REFUSAL_REASONS.
    """
    def __init__(self, code: str, *, native_code: int | None = None, reason: str | None = None):
        if reason is not None and reason not in REFUSAL_REASONS:
            raise ValueError("unknown refusal reason")
        self.code = code
        self.native_code = native_code
        self.reason = reason
        super().__init__(code)

    def public_dict(self) -> dict:
        """Wire shape for callers: the code, plus the redacted reason when one applies."""
        return {"error": self.code} | ({"reason": self.reason} if self.reason else {})
