"""The exact error reply of an MCP tool: code, next_action, then the fixed message and, when one exists, fix_command."""
from wechat_bridge.core.error_help import error_help
from wechat_bridge.core.serialize import compact_json


def tool_error(code, action, **extra):
    """The structured content of one tool error, with any extra fields (reason, warning) after the help."""
    return {'error': code, 'next_action': action} | error_help(code, action, extra.get('reason')) | extra


def tool_error_text(code, action, **extra):
    """The text content of the same reply."""
    return compact_json(tool_error(code, action, **extra))
