"""Verified bounded bytes and safe status, independently of protocol encoding."""
from functools import cached_property

from ..archive.importer import archive_status
from ..attachments.resolver import DigestCache, resolve_attachment
from ..core.config import Config, read_private_json, reject_symlinks
from ..core.errors import BridgeError
from ..core.limits import DEFAULT_RECORDS, MAX_RECORDS, MAX_CONTEXT_NEIGHBORS, MAX_QUERY_CHARACTERS
from ..search.repository import QueryRepository
from ..core.validate import require_int_range
from ..source.keys import load_manifest
from ..attachments.wxgf import available_decoders
from ..ui_automation import ui_automation_status
from ..attachments import cdn

DEFAULT_CONTENT_BYTES = 1048576
MAX_CONTENT_BYTES = 8388608


def blocked_status(state_dir, code: str) -> dict:
    """Status while setup is incomplete: the blocking code, its next_action and the environment."""
    from ..cli import doctor, error_action
    return {'error': code, 'next_action': error_action(code, state_dir), 'ready_for_local_queries': False,
            'source': 'local_mac_history', 'read_only': True, 'environment': doctor(state_dir)}


class ToolService:
    """Query and attachment operations behind the MCP tools; read-only, bounded, redacted status."""
    def __init__(self, config: Config, *, watcher_running=None):
        # watcher_running(config) -> True, False or None (unknown); None skips the restart check.
        self.config = config
        self._watcher_running = watcher_running
        # Verified digests, so each page of a paged read does not hash the whole file again.
        self._digests = DigestCache(32)

    @cached_property
    def queries(self):
        """Repository over the archive, created on first use."""
        return QueryRepository(self.config)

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
        """Archive status, key count, acceptance state, public limits and next_action; no key material or paths."""
        from ..cli import doctor, saved_key_error, status_action
        result = archive_status(self.config)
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
        watcher = self._watcher_running(self.config) if self._watcher_running else None
        # A missing keys.json reads as invalid_private_state; the action uses the same stat as the CLI.
        action_key_error = saved_key_error(self.config.state_dir) or key_error
        action = status_action(environment, result, key_error=action_key_error, watcher_running=watcher)
        return result | {'source': 'local_mac_history', 'read_only': True, 'next_action': action,
                         'environment': environment,
                         'saved_key_count': count, 'saved_key_error': key_error,
                         'source_acceptance': acceptance,
                         'limits': {'default_records': DEFAULT_RECORDS, 'maximum_records': MAX_RECORDS,
                                    'context_neighbors': MAX_CONTEXT_NEIGHBORS, 'query_characters': MAX_QUERY_CHARACTERS,
                                    'default_content_bytes': DEFAULT_CONTENT_BYTES,
                                    'maximum_content_bytes': MAX_CONTENT_BYTES},
                         'image_decoding': self._image_decoding(),
                         'ui_automation': ui_automation_status(self.config),
                         'cdn_download': cdn.cdn_download_status(self.config)}

    @staticmethod
    def _image_decoding() -> dict:
        decoders = available_decoders()
        supported = ['JPEG', 'PNG', 'WEBP', 'legacy_XOR', 'V1_DAT', 'V2_DAT'] + (['WXGF'] if decoders else [])
        unsupported = ['animated', 'WXGF_alpha', 'WXGF_animated'] + ([] if decoders else ['WXGF'])
        return {'supported': supported, 'unsupported': unsupported, 'wxgf_decoders': decoders}

    def missing_attachments(self, conversation_id: str | None = None, *, kind: str | None = None, limit: int = DEFAULT_RECORDS, cursor: str | None = None) -> dict:
        """Originals that are not on this Mac, plus how to get each one: open it in WeChat, then refresh."""
        result = self.queries.list_missing_attachments(conversation_id, kind=kind, limit=limit, cursor=cursor)
        return result | {'how_to_get': 'Open each item in WeChat on this Mac (conversation, then the message at its time) so WeChat downloads it; the next archive refresh then finds it.',
                         'open_in_wechat': ui_automation_status(self.config) | {
                                            'command': 'wechat-bridge reveal MESSAGE_ID',
                                            'toggle': 'wechat-bridge ui-automation on|off [--mode background|focus|offspace]'}}

    def cdn_download(self, attachment_id: str, *, output_dir=None) -> dict:
        """EXPERIMENTAL, untested: download one missing original from the CDN as a new private file.

        The MCP tool never passes output_dir, so its files go to the state folder.
        Raises cdn_download_disabled unless the person turned the option on in a terminal.
        """
        from .cdn_source import message_xml
        return cdn.download(self.config, attachment_id, source=message_xml, output_dir=output_dir)

    def attachment(self, attachment_id: str, *, representation: str = 'auto', max_bytes: int = DEFAULT_CONTENT_BYTES, generation: int | None = None, offset: int | None = None) -> tuple:
        """Return (metadata, bytes or None) for one attachment, at most max_bytes.

        With offset, source bytes are read from that position, so a file larger
        than max_bytes arrives in parts: follow next_offset until it is None.
        Raises invalid_content_limit, invalid_representation, unsupported_representation,
        invalid_offset or content_too_large.
        """
        require_int_range(max_bytes, 1, MAX_CONTENT_BYTES, 'invalid_content_limit')
        if offset is not None:
            require_int_range(offset, 0, (1 << 63) - 1, 'invalid_offset')
        if representation not in ('auto', 'source', 'decoded'):
            raise BridgeError('invalid_representation')
        ref, generation = self.queries.attachment_ref(attachment_id, generation=generation)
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
            metadata = {'attachment_id': ref.attachment_id, 'message_id': ref.message_id, 'kind': ref.kind,
                        'generation': generation, 'original_filename': ref.original_filename,
                        'availability': result.availability, 'representation': result.representation,
                        'content_representation': content, 'diagnostic_code': result.diagnostic_code,
                        'source_sha256': result.source_sha256, 'decoded_sha256': result.decoded_sha256,
                        'verification_basis': result.verification_basis, 'decoded_available': result.decoded is not None,
                        'mime_type': 'application/octet-stream', 'resource_uri': None}
            if result.handle is None:
                return metadata, None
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
            uri = f'wechat-attachment://content/{generation}/{attachment_id}/{content}'
            metadata |= {'size': len(data), 'resource_uri': uri + (f'#offset={offset}' if offset else '')}
            return metadata, data
