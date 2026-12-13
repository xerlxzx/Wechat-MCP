"""One machine-readable next step per result: a fixed word, never a path or private value.

Every error code maps to exactly one action in ERROR_ACTIONS. An unknown code
gets DEFAULT_ACTION, which runs nothing. No action runs key capture: any step
that needs setup is ask_user_consent_for_setup, so the person decides first.
"""

# The whole vocabulary. docs/mcp.md and docs/troubleshooting.md describe each word.
ACTIONS = frozenset({
    "none",                        # Nothing to do.
    "install_requirements",        # Install a missing tool (sqlcipher, Apple developer tools, WeChat, a decoder).
    "run_discover",                # Run `wechat-bridge discover`; it creates config.json and reads no messages.
    "select_account",              # More than one WeChat account: the person picks one (docs/architecture.md).
    "run_verify_keys",             # Run `wechat-bridge verify-keys` and read `issues`.
    "ask_user_consent_for_setup",  # Key capture is needed: explain it and wait for the person's yes.
    "run_setup_recover",           # Run `wechat-bridge setup recover --plan-id <plan>` for the unrecovered plan.
    "retry_later",                 # A busy or transient state: wait, then retry once.
    "call_again",                  # Repeat the same call with the same arguments; each call continues the work.
    "fix_request",                 # Change the arguments of this call (see docs/mcp.md).
    "ask_user",                    # Only the person can act (permission, sign-in, open WeChat).
    "wait_for_project_update",     # This WeChat build is not supported for this step; do not run setup.
    "stop_and_report",             # Stop and report the code; no safe automatic step exists.
})

DEFAULT_ACTION = "stop_and_report"

_GROUPS = {
    "install_requirements": (
        "sqlcipher_unavailable", "setup_command_failed", "source_version_unavailable", "wxgf_decoder_unavailable"),
    "run_discover": ("invalid_private_state",),
    "select_account": ("account_selection_required", "account_selection_conflict"),
    # text_index_unavailable: the action for reasons key_missing and unreadable; REASON_ACTIONS holds the others.
    # verify-keys derives a missing key from a saved master secret and asks for setup only when that fails.
    "run_verify_keys": ("key_coverage_incomplete", "key_or_format_mismatch", "text_index_unavailable"),
    # Every code whose next step is another key capture.
    "ask_user_consent_for_setup": (
        "setup_required", "setup_plan_stale", "invalid_setup_plan", "client_exit_required",
        "partial_coverage", "cancelled", "capture_timeout", "capture_process_ended", "debug_launch_failed",
        "capture_launch_target_invalid", "capture_owned_identity_unavailable", "capture_resume_failed",
        "invalid_capture_output", "setup_io_failed", "journal_write_failed"),
    "run_setup_recover": (
        "setup_recovery_required", "setup_copy_exists", "invalid_setup_copy", "capture_output_exists",
        "manual_restore_required", "copy_cleanup_failed"),
    "retry_later": (
        "operation_cancelled", "setup_busy", "source_busy", "source_changed", "query_timeout",
        "call_timeout", "result_too_large",
        "process_inspection_unknown", "image_decode_timeout", "ui_automation_timeout",
        "ui_automation_unavailable", "ui_automation_failed"),
    "fix_request": (
        "invalid_arguments", "invalid_filter", "invalid_query", "invalid_time_range", "invalid_timestamp",
        "invalid_limit", "invalid_context_limit", "invalid_content_limit", "invalid_id", "invalid_parameters",
        "invalid_representation", "unsupported_representation", "invalid_cursor", "cursor_expired",
        "invalid_offset", "content_too_large", "result_limit", "command_removed",
        "invalid_proof_selection", "synthetic_selection_not_allowed", "unsupported_attachment_kind",
        "conversation_not_found", "contact_not_found", "message_not_found", "attachment_not_found",
        "group_not_found", "unvalidated_build_mismatch", "cdn_output_refused",
        # The sql tool: each refusal names what to change in the statement or target.
        "sql_target_required", "sql_unknown_database", "sql_target_not_allowed", "sql_placeholder_missing",
        "sql_invalid_query", "sql_single_statement_required", "sql_write_denied", "sql_temp_object_denied",
        "sql_attach_denied", "sql_pragma_denied", "sql_function_denied", "sql_transaction_denied",
        "sql_statement_failed", "sql_duplicate_column", "sql_text_encoding_invalid", "sql_too_many_rows",
        "sql_result_too_large", "sql_timeout"),
    "ask_user": (
        "source_not_found", "source_unreadable", "ui_automation_disabled", "ui_automation_permission_missing",
        "wechat_window_unavailable", "ui_automation_unverified", "conversation_name_unavailable",
        "setup_copy_failed", "unvalidated_build_not_confirmed",
        # archive-remove: only a person at a terminal confirms, and only after a v0.2.0 server stopped.
        "confirmation_required", "archive_in_use",
        # The experimental CDN download: only the person turns it on, in a terminal.
        "cdn_download_disabled", "cdn_enable_requires_terminal", "cdn_enable_cancelled", "cdn_output_exists",
        # ui-automation on: only the person turns the helper on, in a terminal.
        "ui_automation_enable_requires_terminal", "ui_automation_enable_cancelled"),
    "wait_for_project_update": (
        "unsupported_build", "setup_build_unvalidated", "unsupported_schema", "unsupported_cipher_version"),
    "stop_and_report": (
        # Setup failures that must not be retried.
        "setup_prerequisites_missing", "capture_failed", "capture_breakpoint_failed", "capture_arch_unsupported",
        "capture_source_symlink", "capture_no_encrypted_pages", "original_signature_changed",
        "setup_sign_failed", "setup_entitlements_mismatch",
        # Private state and source integrity. inventory_missing and invalid_inventory: the database IDs
        # that saved keys are bound to are gone or damaged; a new registry would silently orphan every key.
        "inventory_missing", "invalid_inventory", "invalid_key_manifest", "invalid_master_secrets", "private_permissions", "unsafe_state_path", "state_unreadable",
        "state_too_large", "state_write_failed", "state_inside_repository",
        "source_symlink", "media_material_symlink",
        "source_inventory_limit", "source_header_invalid", "source_identity_invalid",
        "source_corrupt", "source_query_failed", "operation_denied", "source_table_not_allowed",
        "selected_source_missing_or_replaced", "selected_sample_missing", "selected_identity_conflicting",
        "coverage_manifest_mismatch", "invalid_cipher_configuration", "invalid_identity_components",
        "invalid_identity_key", "invalid_identity_kind", "invalid_source_reference",
        "invalid_payload", "invalid_wire_input", "invalid_text_content", "invalid_text_encoding",
        "adapter_not_bound", "reader_closed", "transaction_closed", "nested_transaction",
        "multiple_or_empty_statements", "schema_limit", "integer_overflow", "group_identity_conflicting",
        # Raised inside the sql reader; adapters/sql.py turns each one into a sql_* code.
        "statement_not_read_only", "duplicate_column",
        "conversation_has_no_local_message_table", "conversation_mapping_missing", "membership_unsupported",
        "timeline_tie_limit",
        # Message and attachment content the bridge cannot interpret.
        "appmsg_type_mismatch", "unsupported_app_message", "unsupported_message_type", "unsupported_image_message",
        "unsupported_compression", "malformed_compression", "malformed_protobuf", "protobuf_field_limit",
        "malformed_xml", "xml_declaration_denied", "xml_structure_limit", "payload_too_large",
        "attachment_identity_mismatch", "attachment_metadata_variant_unsupported", "attachment_path_invalid",
        "attachment_unavailable", "malformed_image", "malformed_image_header", "unsupported_image_format",
        "image_dimensions_limit", "decoded_image_too_large", "image_key_ambiguous", "image_key_mismatch",
        "image_key_unavailable", "image_material_limit", "image_material_unreadable", "invalid_image_material",
        "wxgf_decode_failed", "internal_error",
        # The experimental CDN download: never retried automatically, so an agent cannot loop on the network.
        "cdn_fields_missing", "cdn_url_refused", "cdn_request_failed", "cdn_too_large", "cdn_decrypt_failed",
        "cdn_write_failed",
        # System notices and pats the bridge cannot read as text: the message stays with text null.
        "unsupported_system_message", "unsupported_system_type", "unsupported_system_template",
        "unsupported_system_variant", "unsupported_system_prefix", "unsupported_pat_variant"),
}

# The send path (send/). No send code maps to retry_later: a send is never retried automatically.
_SEND_GROUPS = {
    "fix_request": ("invalid_text", "refused_recipient_mismatch", "refused_context_mismatch"),
    "install_requirements": ("send_helper_unavailable",),
    "ask_user": (
        "send_disabled", "send_enable_requires_terminal", "send_enable_cancelled", "send_confirmation_unavailable",
        "invalid_send_allowlist", "refused_recipient_not_allowed",
        "refused_recipient_unnamed", "refused_recipient_ambiguous", "refused_conversation_blocked",
        "refused_recipient_name_unsafe",
        "refused_no_accessibility", "refused_wechat_not_running", "refused_wechat_ambiguous", "refused_wrong_account",
        "refused_wechat_not_frontmost", "refused_target_obscured", "refused_no_window", "refused_chat_list_not_showing",
        "refused_chat_not_in_list", "refused_chat_ambiguous", "refused_row_not_visible", "refused_draft_present",
        "refused_recipient_unverifiable"),
    "stop_and_report": (
        "send_cancelled", "throttled", "duplicate_send", "refused_busy", "send_log_unavailable",
        "refused_account_unverified", "refused_state_changed", "refused_send_control_not_found",
        "refused_ui_unavailable", "refused_wrong_chat", "refused_chat_unverified", "refused_composer_mismatch",
        "send_helper_untrusted"),
}

# Moments (search/moments.py). moments_unavailable: the action for reasons key_missing and unreadable;
# REASON_ACTIONS holds the others. A missing or unreadable sns.db never blocks another tool.
_MOMENTS_GROUPS = {
    "run_verify_keys": ("moments_unavailable",),
    "fix_request": ("moment_not_found",),
    # The feed is larger than the in-memory index bound; no step of the caller changes that.
    "stop_and_report": ("moments_feed_limit",),
}

ERROR_ACTIONS = {code: action for groups in (_GROUPS, _SEND_GROUPS, _MOMENTS_GROUPS) for action, codes in groups.items() for code in codes}

# Unread counts, recency and recent_messages (search/live.py).
ERROR_ACTIONS.update({code: action for action, codes in {
    "fix_request": ("invalid_sort", "invalid_order", "start_required"),
    # This build's SessionTable lacks unread_count or last_timestamp; reason names the column.
    "wait_for_project_update": ("session_activity_unavailable",),
}.items() for code in codes})

# fetch through Accessibility (ax_fetch.py). Codes after its press never map to retry_later or call_again, so an
# agent cannot loop on presses; download_in_progress comes before the download press, and its retry reads first.
_FETCH_GROUPS = {
    "fix_request": ("unsupported_kind", "attachment_already_local"),
    "retry_later": ("download_in_progress",),
    "ask_user": ("ui_element_not_found", "ui_element_ambiguous", "download_control_missing", "download_timeout"),
}
ERROR_ACTIONS |= {code: action for action, codes in _FETCH_GROUPS.items() for code in codes}

# index builds and scans continue on the next identical call; stop when the result changes
ERROR_ACTIONS.update({"index_building": "call_again"})

# (code, reason) pairs whose action differs from the code's own action. Each reason is a REFUSAL_REASONS word.
REASON_ACTIONS = {
    # WeChat has not created message_fts.db yet; only WeChat itself builds it.
    ("text_index_unavailable", "not_present"): "ask_user",
    ("text_index_unavailable", "unsupported_schema"): "wait_for_project_update",
    # WeChat has not created sns.db yet; only WeChat itself creates it.
    ("moments_unavailable", "not_present"): "ask_user",
    ("moments_unavailable", "unsupported_schema"): "wait_for_project_update",
}


def for_error(code: str, *, setup_allowed: bool | None = None, reason: str | None = None) -> str:
    """The action for one error code and its reason; DEFAULT_ACTION for an unknown code.

    A (code, reason) pair in REASON_ACTIONS wins over the code's own action.
    setup_allowed=False (the installed WeChat build is not validated for setup)
    turns ask_user_consent_for_setup into wait_for_project_update.
    """
    action = REASON_ACTIONS.get((code, reason)) or ERROR_ACTIONS.get(code, DEFAULT_ACTION)
    if action == "ask_user_consent_for_setup" and setup_allowed is False:
        return "wait_for_project_update"
    return action


def for_state(*, requirements_met: bool = True, configured: bool = True, key_error: str | None = None,
              setup_allowed: bool | None = None, source_error: str | None = None,
              setup_active: bool = False) -> str:
    """The first blocking step, in pipeline order: an unrecovered setup plan, requirements, a capture that
    setup refuses on this build, config, keys, then the source open.

    None means unknown and never blocks. Shared by doctor, verify-keys and the status tool.
    """
    if setup_active:
        # A setup run that ended before its recovery left the trial copy or raw-key copies.
        return "run_setup_recover"
    if not requirements_met:
        return "install_requirements"
    if key_error and setup_allowed is False and for_error(key_error) == "ask_user_consent_for_setup":
        # Only a capture can add the keys, and setup refuses this build: say so before discover.
        return "wait_for_project_update"
    if not configured:
        return "run_discover"
    for code in (key_error, source_error):
        if code:
            return for_error(code, setup_allowed=setup_allowed)
    return "none"
