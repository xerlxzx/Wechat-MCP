"""Verified bounded bytes and safe status, independently of protocol encoding.

Every query runs inside a call budget (core/budget.py). A query that meets a locked or replaced source
database is retried at most twice with a short backoff, each time on a freshly opened adapter (the failure
closes the kept one, search/live.py), while enough of the budget remains.

The switch of the tools to live reads is adapted from github.com/ethanyzhang/Wechat-MCP (MIT).
"""
from contextlib import contextmanager
from contextvars import ContextVar
from functools import cached_property, wraps
import random
import time

from ..adapters import wechat_4_1
from ..attachments.resolver import DigestCache, resolve_attachment
from ..core import budget
from ..core.config import Config, read_private_json, reject_symlinks
from ..core.errors import BridgeError
from ..core.next_action import for_error
from ..core.limits import DEFAULT_RECORDS, MOMENTS_DEFAULT_RECORDS, MAX_RECORDS, MAX_CONTEXT_NEIGHBORS, MAX_QUERY_CHARACTERS
from ..search.live import LiveRepository
from ..search.query import CONTENT_TRUST
from ..core.validate import require_int_range
from ..source.keys import load_manifest
from ..attachments.wxgf import available_decoders
from ..core.ui_switch import ui_automation_status
from ..attachments import cdn

LEGACY_ARCHIVE_HINT = 'optional: wechat-bridge archive-remove deletes the v0.2.0 copy'

DEFAULT_CONTENT_BYTES = 1048576
MAX_CONTENT_BYTES = 8388608
# Transient source states that a fresh adapter can clear; never retried for anything that writes.
RETRY_CODES = frozenset({'source_busy', 'source_changed'})
RETRY_BACKOFF = (0.15, 0.6)
# A retry starts only when at least this many seconds of the call budget remain after its pause.
RETRY_MIN_REMAINING = 1.5
# Lookups that miss while shards are skipped: the record may sit in a skipped shard, so they become
# key_coverage_incomplete rather than a definite *_not_found.
SKIPPED_SHARD_MISSES = frozenset({'message_not_found', 'attachment_not_found'})
# The message shards the adapter of the current attempt left out for want of a verified key ([count]).
_UNREADABLE_SHARDS: ContextVar = ContextVar('wechat_bridge_unreadable_shards', default=None)


# True in [0] once an adapter of the current tool call came from an unlisted WeChat build (provisional path).
_PROVISIONAL: ContextVar = ContextVar('wechat_bridge_provisional', default=None)


@contextmanager
def track_provisional():
    """Yield a one-item list that becomes [True] when a call inside the block reads through a provisional adapter."""
    holder = [False]
    token = _PROVISIONAL.set(holder)
    try:
        yield holder
    finally:
        _PROVISIONAL.reset(token)


def _open_adapter(config, reuse=None):
    """The live adapter: message shards without a verified key are skipped and counted (_count_unreadable)."""
    return wechat_4_1.open_adapter(config, skip_unreadable_shards=True, reuse=reuse)


def _count_unreadable(adapter):
    """Record the skipped shards and the provisional path of the adapter that serves this attempt, fresh or kept."""
    seen = _PROVISIONAL.get()
    if seen is not None and str(getattr(adapter, 'version', '')).endswith(wechat_4_1.PROVISIONAL_SUFFIX):
        seen[0] = True
    holder = _UNREADABLE_SHARDS.get()
    if holder is not None:
        holder[0] = getattr(adapter, 'unreadable_shard_count', 0)


def _flag(result, unreadable):
    """A dict result read while shards were skipped carries key_coverage_incomplete true; absent otherwise."""
    return result | {'key_coverage_incomplete': True} if unreadable and isinstance(result, dict) else result


def blocked_status(state_dir, code: str) -> dict:
    """Status while setup is incomplete: the blocking code, its next_action and the environment."""
    from ..environment import doctor, error_action
    from ..core.error_help import error_help
    action = error_action(code, state_dir)
    return {'error': code, 'next_action': action, **error_help(code, action), 'ready_for_local_queries': False,
            'source': 'local_mac_history', 'read_only': True, 'environment': doctor(state_dir)}


def error_fields(code: str, reason: str | None = None, state_dir=None) -> dict:
    """error, next_action and, while a setup plan waits for recovery, setup_plan_id for one tool error.

    With state_dir, an action that would ask for setup becomes run_setup_recover while a plan is active.
    """
    if state_dir is not None and for_error(code, reason=reason) in ('ask_user_consent_for_setup', 'run_setup_recover'):
        from ..environment import setup_plan_pending
        pending, plan_id = setup_plan_pending(state_dir)
        if pending:
            return {'error': code, 'next_action': 'run_setup_recover', 'setup_plan_id': plan_id}
    return {'error': code, 'next_action': error_action(code, reason)}


def error_action(code: str, reason: str | None = None) -> str:
    """next_action of one tool error and its reason; setup is never suggested on a build that setup refuses."""
    action = for_error(code, reason=reason)
    if action == 'ask_user_consent_for_setup':
        from ..environment import setup_allowed
        from ..source import release
        try:
            build, version = release.read_installed_release(release.INFO_PLIST)
        except BridgeError:
            return action
        action = for_error(code, reason=reason, setup_allowed=setup_allowed({'wechat_build': build, 'wechat_version': version}))
    return action


def moments_block(status):
    """The status tool's Moments block from the sns.db binding status; None when the source did not open.

    A missing or unreadable sns.db is reported here and never changes the top-level next_action.
    """
    if status is None:
        return None
    if status == 'available':
        return {'available': True, 'error': None, 'reason': None, 'next_action': 'none'}
    if status == 'busy':
        return {'available': False, 'error': 'source_busy', 'reason': None, 'next_action': error_action('source_busy')}
    return {'available': False, 'error': 'moments_unavailable', 'reason': status,
            'next_action': error_action('moments_unavailable', status)}


# Repository methods that read no message shard (Moments reads only sns.db and contact.db): their results never
# carry key_coverage_incomplete, because a skipped shard cannot change them.
SHARD_FREE_METHODS = frozenset({'list_moments', 'get_moment', 'list_moment_notifications'})


class _Budgeted:
    """Calls each public method of the repository through the service's budget and retry runner."""
    def __init__(self, target, run, run_shard_free=None):
        self._target, self._run = target, run
        self._run_shard_free = run_shard_free or run

    def __getattr__(self, name):
        value = getattr(self._target, name)
        if name.startswith('_') or not callable(value):
            return value

        @wraps(value)
        def call(*args, **kwargs):
            runner = self._run_shard_free if name in SHARD_FREE_METHODS else self._run
            return runner(lambda: value(*args, **kwargs))
        return call


class ToolService:
    """Query and attachment operations behind the MCP tools; read-only, bounded, redacted status."""
    def __init__(self, config: Config, *, call_seconds=budget.CALL_SECONDS,
                 sleep=time.sleep, jitter=lambda: random.uniform(0.5, 1.5)):
        self.config = config
        self._call_seconds, self._sleep, self._jitter = call_seconds, sleep, jitter
        # Verified digests, so each page of a paged read does not hash the whole file again.
        self._digests = DigestCache(32)

    @cached_property
    def repository(self):
        """Live repository over WeChat's databases, created on first use; its caches live as long as the service."""
        return LiveRepository(self.config, adapter_factory=_open_adapter, on_call=_count_unreadable)

    @cached_property
    def queries(self):
        """The repository with each call bounded by the call budget and retried on transient source states."""
        return _Budgeted(self.repository, self.run, lambda callback: self._run(callback)[0])

    def run(self, callback):
        """Run callback inside one call budget; retry RETRY_CODES at most twice while the budget allows.

        A dict result read while message shards were skipped carries key_coverage_incomplete true.
        """
        return _flag(*self._run(callback))

    def _run(self, callback):
        """(result, count of message shards skipped by the last attempt) of run()."""
        with budget.call_budget(self._call_seconds):
            for attempt in range(len(RETRY_BACKOFF) + 1):
                holder = [0]
                token = _UNREADABLE_SHARDS.set(holder)
                try:
                    return callback(), holder[0]
                except BridgeError as error:
                    if holder[0] and error.code in SKIPPED_SHARD_MISSES:
                        raise BridgeError('key_coverage_incomplete') from None
                    if error.code not in RETRY_CODES or attempt == len(RETRY_BACKOFF):
                        raise
                    pause = RETRY_BACKOFF[attempt] * self._jitter()
                    if budget.remaining() - pause < RETRY_MIN_REMAINING:
                        raise
                    self._sleep(pause)
                finally:
                    _UNREADABLE_SHARDS.reset(token)

    # Reads at most 64 proof files; the newest live proof wins.
    def _acceptance(self) -> dict:
        root = self.config.state_dir / 'proofs'
        reject_symlinks(root, 'unsafe_state_path')
        paths = []
        for path in root.glob('*.json'):
            paths.append(path)
            if len(paths) > 64:
                return {'status': 'unavailable', 'diagnostic_code': 'proof_inventory_limit'}
        for path in sorted(paths, key=lambda p: p.stat().st_mtime_ns, reverse=True):
            value = read_private_json(path)
            if value.get('proof_scope') == 'live':
                return {'status': value.get('status', 'unavailable'),
                        'expectation_basis': value.get('expectation_basis', 'unknown'),
                        'checks': value.get('checks', {})}
        return {'status': 'not_attested'}

    def status(self) -> dict:
        """Live readiness, key count, acceptance state, public limits and next_action; no key material or paths.

        A source that cannot be opened is reported as source_error (with its redacted reason), never raised.
        """
        from ..environment import doctor, live_status_action, saved_key_error
        try:
            count = len(load_manifest(self.config.state_dir / 'keys.json').entries)
            key_error = None
        except BridgeError as error:
            count, key_error = None, error.code
        try:
            acceptance = self._acceptance()
        except (BridgeError, OSError):
            acceptance = {'status': 'unavailable'}
        environment = doctor(self.config.state_dir)
        try:
            live, unreadable = self._run(self.repository.source_status)
            source_error = reason = None
        except BridgeError as error:
            live, source_error, reason = {'ready_for_local_queries': False, 'ignored_new_tables': {}}, error.code, error.reason
            unreadable = None
        # A missing keys.json reads as invalid_private_state; the action uses the same stat as the CLI.
        action_key_error = saved_key_error(self.config.state_dir) or key_error
        action = live_status_action(environment, key_error=action_key_error, source_error=source_error)
        if unreadable and action == 'none':
            # The other shards are readable; verify-keys can add the missing keys (or says what else to do).
            action = error_action('key_coverage_incomplete')
        legacy_archive = self._legacy_archive()
        # The archive never sets next_action: it can hold messages that WeChat no longer has.
        hint = {'legacy_archive_hint': LEGACY_ARCHIVE_HINT} if legacy_archive else {}
        return _flag(live, unreadable) | {'unreadable_shard_count': unreadable,'source': 'local_mac_history', 'read_only': True, 'reading': 'live',
                       'source_error': source_error, 'source_error_reason': reason,
                       'legacy_archive_present': legacy_archive, **hint,
                       'next_action': action, 'environment': environment,
                       'saved_key_count': count, 'saved_key_error': key_error,
                       'source_acceptance': acceptance,
                       'moments': moments_block(live.get('moments_status')),
                       'limits': {'default_records': DEFAULT_RECORDS, 'moments_default_records': MOMENTS_DEFAULT_RECORDS, 'maximum_records': MAX_RECORDS,
                                  'context_neighbors': MAX_CONTEXT_NEIGHBORS, 'query_characters': MAX_QUERY_CHARACTERS,
                                  'default_content_bytes': DEFAULT_CONTENT_BYTES,
                                  'maximum_content_bytes': MAX_CONTENT_BYTES,
                                  'call_seconds': self._call_seconds},
                       'image_decoding': self._image_decoding(),
                       'ui_automation': ui_automation_status(self.config),
                       'cdn_download': cdn.cdn_download_status(self.config)}

    def _legacy_archive(self):
        """True when an archive file from an earlier version exists; None when the check fails. A stat only, never opened."""
        try:
            return (self.config.state_dir / 'archive.sqlite3').exists()
        except OSError:
            return None

    @staticmethod
    def _image_decoding() -> dict:
        decoders = available_decoders()
        supported = ['JPEG', 'PNG', 'WEBP', 'legacy_XOR', 'V1_DAT', 'V2_DAT'] + (['WXGF'] if decoders else [])
        unsupported = ['animated', 'WXGF_alpha', 'WXGF_animated'] + ([] if decoders else ['WXGF'])
        return {'supported': supported, 'unsupported': unsupported, 'wxgf_decoders': decoders}

    def missing_attachments(self, conversation_id: str | None = None, *, kind: str | None = None, limit: int = DEFAULT_RECORDS, cursor: str | None = None) -> dict:
        """Originals that are not on this Mac, plus how to get each one: open it in WeChat, then call again."""
        result = self.queries.list_missing_attachments(conversation_id, kind=kind, limit=limit, cursor=cursor)
        return result | {'how_to_get': 'Open each item in WeChat on this Mac (conversation, then the message at its time) so WeChat downloads it; the next call then finds it.',
                         # The helper's state only: the commands that drive WeChat are for the person, in docs/mcp.md.
                         'open_in_wechat': ui_automation_status(self.config) | {'docs': 'docs/mcp.md#opening-a-missing-file-in-wechat'}}

    def cdn_download(self, attachment_id: str, *, output_dir=None) -> dict:
        """EXPERIMENTAL, untested: download one missing original from the CDN as a new private file.

        The MCP tool never passes output_dir, so its files go to the state folder.
        Raises cdn_download_disabled unless the person turned the option on in a terminal. The message
        payload is read through self.queries, so the read keeps the call budget, the source_busy retry and
        the in-memory indexes; the download itself runs after that read and is never retried.
        """
        return cdn.download(self.config, attachment_id, output_dir=output_dir,
                            source=lambda config, attachment_id: self.queries.message_payload(attachment_id))

    def attachment(self, attachment_id: str, *, representation: str = 'auto', max_bytes: int = DEFAULT_CONTENT_BYTES, offset: int | None = None,
                   expected_sha256: str | None = None) -> tuple:
        """Return (metadata, bytes or None) for one attachment, at most max_bytes.

        With offset, source bytes are read from that position, so a file larger
        than max_bytes arrives in parts: follow next_offset until it is None.
        Raises invalid_content_limit, invalid_representation, unsupported_representation,
        invalid_offset or content_too_large.

        With expected_sha256 (the source_sha256 of an earlier page), bytes on disk that hash differently
        raise source_changed. An image carries no recorded digest, so this is the only way to pin it.
        """
        require_int_range(max_bytes, 1, MAX_CONTENT_BYTES, 'invalid_content_limit')
        if offset is not None:
            require_int_range(offset, 0, (1 << 63) - 1, 'invalid_offset')
        if representation not in ('auto', 'source', 'decoded'):
            raise BridgeError('invalid_representation')
        ref, unreadable = self._run(lambda: self.repository.attachment_ref(attachment_id))
        content = ('decoded' if ref.kind == 'image' else 'source') if representation == 'auto' else representation
        if content == 'decoded' and ref.kind != 'image':
            raise BridgeError('unsupported_representation')
        if content == 'decoded' and offset is not None:
            raise BridgeError('invalid_offset')
        # Paged reads verify the whole file once, then return one window of it; later
        # pages of the unchanged file reuse the verified digest.
        budget = max_bytes if content == 'source' and offset is None else None
        with resolve_attachment(ref, self.config, decode=content == 'decoded', max_source_bytes=budget,
                                digest_cache=self._digests) as result:
            metadata = {'content_trust': CONTENT_TRUST, 'attachment_id': ref.attachment_id, 'message_id': ref.message_id, 'kind': ref.kind,
                        'original_filename': ref.original_filename,
                        'availability': result.availability, 'representation': result.representation,
                        'content_representation': content, 'diagnostic_code': result.diagnostic_code,
                        'source_sha256': result.source_sha256, 'decoded_sha256': result.decoded_sha256,
                        'verification_basis': result.verification_basis, 'decoded_available': result.decoded is not None,
                        'mime_type': 'application/octet-stream', 'resource_uri': None}
            metadata = _flag(metadata, unreadable)
            if result.handle is None:
                return metadata, None
            if expected_sha256 is not None and result.source_sha256 != expected_sha256.lower():
                raise BridgeError('source_changed')
            if content == 'decoded':
                data = result.decoded.data
                if len(data) > max_bytes:
                    raise BridgeError('content_too_large')
                metadata |= {'mime_type': {'PNG': 'image/png', 'JPEG': 'image/jpeg', 'WEBP': 'image/webp'}[result.decoded.format],
                             'width': result.decoded.width, 'height': result.decoded.height,
                             'decoder_version': result.decoded.decoder_version}
            else:
                total = result.handle.seek(0, 2)
                start = 0 if offset is None else offset
                if start > total:
                    raise BridgeError('invalid_offset')
                result.handle.seek(start)
                data = result.handle.read(max_bytes if offset is not None else max_bytes + 1)
                if len(data) > max_bytes:
                    raise BridgeError('content_too_large')
                end = start + len(data)
                metadata |= {'offset': start, 'total_size': total, 'next_offset': end if end < total else None}
            uri = f'wechat-attachment://content/{attachment_id}/{content}'
            metadata |= {'size': len(data), 'resource_uri': uri + (f'#offset={offset}' if offset else '')}
            return metadata, data
