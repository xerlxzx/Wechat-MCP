"""Public record/query API limits, reported verbatim by the MCP status tool.

These describe the client-facing query contract only. Unrelated bounds that
happen to share a value (SQLite row caps, source read batch sizes, schema
inspection caps) are deliberately NOT defined here, so changing one never moves
another.
"""
DEFAULT_RECORDS = 50
# list_moments pages: each post carries up to 5 comments and 10 likes, so a page of 50 posts is much larger
# than a page of 50 messages. Callers still get up to MAX_RECORDS by passing limit.
MOMENTS_DEFAULT_RECORDS = 20
MAX_RECORDS = 200
MAX_CONTEXT_NEIGHBORS = 100
MAX_QUERY_CHARACTERS = 256
