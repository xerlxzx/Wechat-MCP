#!/usr/bin/env python3
# Adapted from acmerfight toolkit capture_keys.py, revision c98dbb10cf23c30e83d5d744905101b0880887a0.
# MIT: see third_party/licenses/acmerfight-toolkit.txt and THIRD_PARTY_NOTICES.md.
"""Launch one explicitly selected local executable under LLDB; capture only
PBKDF arguments matching salts from selected local databases. Save verified raw
keys privately; never print secrets. Does not attach to arbitrary processes,
change signatures, obtain privileges, or persist administrator credentials.
"""
import argparse
import hashlib
import hmac
import json
import os
from pathlib import Path
import time
import subprocess


# Fixed exit status per failure cause. The parent maps exit statuses back to
# these codes from this table only, so no child text reaches the public error.
# 0 = keys found, 2 = unknown failure, 3 = timeout, 4 = process ended.
EXIT_CODES = {
    'debug_launch_failed': 10,
    'capture_output_exists': 11,
    'capture_source_symlink': 12,
    'capture_no_encrypted_pages': 13,
    'capture_launch_target_invalid': 14,
    'capture_breakpoint_failed': 15,
    'capture_owned_identity_unavailable': 16,
    'capture_arch_unsupported': 17,
    'capture_resume_failed': 18,
}


class CaptureFailure(Exception):
    """A known failure cause; carries only a code from EXIT_CODES."""
    def __init__(self, code):
        if code not in EXIT_CODES: code = 'capture_failed'
        self.code = code
        super().__init__(code)


def emit(kind, **kw):
    print(json.dumps(dict(type=kind, **kw)), flush=True)


def verified(key, page):
    if len(key) != 32 or len(page) != 4096:
        return False
    mac_key = hashlib.pbkdf2_hmac('sha512', key, bytes(x ^ 0x3a for x in page[:16]), 2, 32)
    actual = hmac.new(mac_key, page[16:4032]+b'\x01\x00\x00\x00', hashlib.sha512).digest()
    return hmac.compare_digest(actual, page[4032:4096])


def private_json(path, data):
    p = Path(path)
    p.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(p.parent, 0o700)
    tmp = p.with_suffix('.new')
    fd = os.open(tmp, os.O_WRONLY|os.O_CREAT|os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, 'w') as f:
            json.dump(data, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, p)
    finally:
        if tmp.exists(): tmp.unlink()


def main():
    import lldb
    ap = argparse.ArgumentParser()
    ap.add_argument('--exe', required=True)
    ap.add_argument('--db-root', required=True)
    ap.add_argument('--out', required=True)
    ap.add_argument('--owned', required=True)
    ap.add_argument('--timeout', type=int, default=150)
    args = ap.parse_args()
    if Path(args.out).exists():
        raise CaptureFailure('capture_output_exists')
    exe = Path(args.exe).resolve(strict=True)
    root = Path(args.db_root).resolve(strict=True)
    rows = []
    for p in sorted(root.rglob('*.db')):
        if any(part.is_symlink() for part in (p, *p.parents)):
            raise CaptureFailure('capture_source_symlink')
        with p.open('rb') as f: page = f.read(4096)
        if len(page)==4096 and not page.startswith(b'SQLite format 3\0'):
            rows.append((str(p.relative_to(root)), page))
    if not rows:
        raise CaptureFailure('capture_no_encrypted_pages')
    salts = {page[:16] for _,page in rows}
    macsalts = {bytes(x^0x3a for x in s): s for s in salts}
    found = {}
    counts = {'pbkdf_calls':0,'matched_salt_calls':0}
    os.umask(0o077)
    debugger = lldb.SBDebugger.Create()
    debugger.SetAsync(True)
    debugger.SkipLLDBInitFiles(True)
    listener = debugger.GetListener()
    target = debugger.CreateTarget(str(exe))
    if not target.IsValid(): raise CaptureFailure('capture_launch_target_invalid')
    bp = target.BreakpointCreateByName('CCKeyDerivationPBKDF')
    if not bp.IsValid(): raise CaptureFailure('capture_breakpoint_failed')
    launch = lldb.SBLaunchInfo([])
    launch.AddSuppressFileAction(0, True, False)
    launch.AddSuppressFileAction(1, False, True)
    launch.AddSuppressFileAction(2, False, True)
    launch.SetWorkingDirectory(str(exe.parent))
    err = lldb.SBError()
    process = None
    try:
        process = target.Launch(launch, err)
        if err.Fail() or not process.IsValid():
            emit('launch_failed', error='debug_launch_failed')
            return EXIT_CODES['debug_launch_failed']
        pid = process.GetProcessID()
        identity = subprocess.run(['/bin/ps', '-p', str(pid), '-o', 'lstart=', '-o', 'comm='], capture_output=True, text=True, timeout=5).stdout.strip().split(None, 5)
        if len(identity) != 6 or identity[5] != str(exe):
            raise CaptureFailure('capture_owned_identity_unavailable')
        private_json(args.owned, {'pid': pid, 'started': ' '.join(identity[:5]), 'executable': identity[5]})
        emit('launched', pid=process.GetProcessID(), database_count=len(rows), breakpoint_locations=bp.GetNumLocations())
        deadline = time.monotonic()+min(max(args.timeout,10),300)
        last_update = time.monotonic()
        process_ended = False
        def mem(addr,size):
            e=lldb.SBError(); b=process.ReadMemory(addr,size,e)
            return bytes(b) if e.Success() and len(b)==size else b''
        while time.monotonic()<deadline:
            event=lldb.SBEvent()
            if not listener.WaitForEvent(1,event):
                if time.monotonic()-last_update>15:
                    emit("waiting",verified_databases=len(found),**counts)
                    last_update=time.monotonic()
                continue
            if not lldb.SBProcess.EventIsProcessEvent(event): continue
            state=lldb.SBProcess.GetStateFromEvent(event)
            if state in (lldb.eStateExited,lldb.eStateCrashed,lldb.eStateDetached):
                process_ended = True
                emit('process_ended',state=state,exit_status=process.GetExitStatus())
                break
            if state==lldb.eStateStopped:
                for thread in process:
                    if thread.GetStopReason()!=lldb.eStopReasonBreakpoint: continue
                    if thread.GetStopReasonDataCount()<2 or thread.GetStopReasonDataAtIndex(0)!=bp.GetID(): continue
                    counts['pbkdf_calls']+=1
                    frame=thread.GetFrameAtIndex(0)
                    reg=lambda name: frame.FindRegister(name).GetValueAsUnsigned()
                    if not target.GetTriple().startswith('arm64'):
                        raise CaptureFailure('capture_arch_unsupported')
                    pp,pl,sp,sl,prf,rounds=[reg('x'+str(i)) for i in range(1,7)]
                    if not (sl==16 and 0<pl<=256 and prf==5 and rounds in (2,256000)): continue
                    salt_arg=mem(sp,16)
                    salt=salt_arg if rounds==256000 else macsalts.get(salt_arg)
                    if salt not in salts: continue
                    counts['matched_salt_calls']+=1
                    secret=mem(pp,pl)
                    if len(secret)!=pl: continue
                    key=hashlib.pbkdf2_hmac('sha512',secret,salt,256000,32) if rounds==256000 else secret
                    if len(key)!=32: continue
                    changed=False
                    for rel,page in rows:
                        if rel not in found and page[:16]==salt and verified(key,page):
                            found[rel]={'enc_key':key.hex()}
                            changed=True
                    if changed:
                        private_json(args.out, {'keys':found})
                        emit('verified_progress',verified_databases=len(found),total_databases=len(rows),**counts)
                # Resume only this launched process; no external attach or process-name cleanup.
                e=process.Continue()
                if e.Fail(): raise CaptureFailure('capture_resume_failed')
            if len(found)==len(rows): break
            if time.monotonic()-last_update>15:
                emit('waiting',verified_databases=len(found),**counts)
                last_update=time.monotonic()
        emit('capture_finished',verified_databases=len(found),total_databases=len(rows),**counts)
        if found:
            return 0
        return 4 if process_ended else 3
    finally:
        if process is not None and process.IsValid() and process.GetState() not in (lldb.eStateExited,lldb.eStateDetached,lldb.eStateInvalid):
            process.Kill()
            emit('owned_process_closed',pid=process.GetProcessID())
        lldb.SBDebugger.Destroy(debugger)


if __name__=='__main__':
    try: result=main()
    except CaptureFailure as e:
        emit('capture_error',error=e.code); result=EXIT_CODES.get(e.code, 2)
    except Exception:
        emit('capture_error',error='capture_failed'); result=2
    raise SystemExit(result)
