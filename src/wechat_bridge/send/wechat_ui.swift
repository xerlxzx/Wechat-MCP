// Adapted from github.com/ethanyzhang/Wechat-MCP (MIT).
//
// WeChat window helper for the send path. One command per run; prints one JSON object. It runs as a child of
// the bridge process, so Accessibility trust is the host app's. It never types a keystroke; all writes are AX
// value sets and real mouse clicks. argv carries only the command word. Every command except `trusted` and `pid`
// reads one JSON object on stdin: {"pid": Int, "name": String, "kind": "direct"|"group", "text": String,
// "proof": [String]}, so the chat name never appears in the process list. A window shows a title and no chat ID, so
// the steps that write the text and press Send also need a visible message bubble equal to one of the proof texts
// (texts that the databases hold for this chat only). Commands:
//   trusted | pid | activate | state | open | set_composer | click_send | clear_composer
import ApplicationServices
import AppKit

func attr(_ e: AXUIElement, _ n: String) -> AnyObject? {
    var v: CFTypeRef?
    return AXUIElementCopyAttributeValue(e, n as CFString, &v) == .success ? (v as AnyObject?) : nil
}
func children(_ e: AXUIElement) -> [AXUIElement] { (attr(e, kAXChildrenAttribute) as? [AXUIElement]) ?? [] }
func ident(_ e: AXUIElement) -> String { attr(e, kAXIdentifierAttribute) as? String ?? "" }
func frameOf(_ e: AXUIElement) -> CGRect? {
    guard let f = attr(e, "AXFrame"), CFGetTypeID(f) == AXValueGetTypeID() else { return nil }
    var r = CGRect.zero; AXValueGetValue(f as! AXValue, .cgRect, &r); return r
}
var visited = 0
func find(_ root: AXUIElement, _ depth: Int = 0, _ pred: (AXUIElement) -> Bool) -> AXUIElement? {
    if depth > 16 || visited > 6000 { return nil }
    visited += 1
    if pred(root) { return root }
    for k in children(root) { if let f = find(k, depth + 1, pred) { return f } }
    return nil
}
func findFresh(_ root: AXUIElement, _ pred: (AXUIElement) -> Bool) -> AXUIElement? { visited = 0; return find(root, 0, pred) }
func out(_ o: [String: Any]) -> Never {
    let d = try! JSONSerialization.data(withJSONObject: o, options: [.sortedKeys])
    print(String(data: d, encoding: .utf8)!); exit(0)
}
func fail(_ code: String) -> Never { out(["error": code]) }

guard CommandLine.arguments.count == 2 else { fail("usage") }
let command = CommandLine.arguments[1]
if command == "trusted" { out(["trusted": AXIsProcessTrusted()]) }
guard AXIsProcessTrusted() else { fail("no_accessibility") }
let running = NSRunningApplication.runningApplications(withBundleIdentifier: "com.tencent.xinWeChat")
guard !running.isEmpty else { fail("wechat_not_running") }
guard running.count == 1 else { fail("wechat_ambiguous") }
let app = running[0]
if command == "pid" { out(["pid": Int(app.processIdentifier)]) }

// The request on stdin. The pid must be the one the account check approved.
let request: [String: Any] = {
    let data = FileHandle.standardInput.readDataToEndOfFile()
    guard data.count <= 131072, let o = try? JSONSerialization.jsonObject(with: data), let d = o as? [String: Any] else { fail("usage") }
    return d
}()
guard let expectedPid = request["pid"] as? Int, expectedPid == Int(app.processIdentifier) else { fail("wechat_changed") }
let name = request["name"] as? String ?? ""
let group = (request["kind"] as? String) == "group"
let text = request["text"] as? String ?? ""
/// Names and texts are compared scalar by scalar, never with String == (which treats canonically equivalent strings,
/// such as NFC and NFD forms, as equal). The bridge sends the database name unchanged in JSON, and JSON decoding keeps
/// every scalar, so this matches the bridge's own code point comparison.
func scalars(_ s: String) -> [Unicode.Scalar] { Array(s.unicodeScalars) }
func same(_ a: String?, _ b: String) -> Bool { a.map { scalars($0) == scalars(b) } ?? false }
let nameScalars = scalars(name)
let proof = ((request["proof"] as? [Any]) ?? []).compactMap { $0 as? String }.filter { !$0.isEmpty }.map(scalars)

let ax = AXUIElementCreateApplication(app.processIdentifier)
/// The main window is the one with the chat list. A chat can also be open in a window of its own, and that window can
/// be first in the list, so the window with the chat list is taken when there is one. With none (the main window
/// shows another tab), the first window is taken as before: `open` then succeeds only when that window already shows
/// the named chat, and every later check runs on that same window.
func window() -> AXUIElement? {
    let all = (attr(ax, kAXWindowsAttribute) as? [AXUIElement]) ?? []
    return all.first(where: { w in findFresh(w, { ident($0) == "session_list" }) != nil }) ?? all.first
}
func isFront() -> Bool { NSWorkspace.shared.frontmostApplication?.processIdentifier == app.processIdentifier }
func run(_ path: String, _ args: [String]) { let p = Process(); p.executableURL = URL(fileURLWithPath: path); p.arguments = args; try? p.run(); p.waitUntilExit() }
let systemWide = AXUIElementCreateSystemWide()
/// Every mouse event is preceded by this check: WeChat frontmost and the element under the point is `target` itself or
/// one of its descendants. A different WeChat window or control covering the point therefore fails it.
func guardPoint(_ p: CGPoint, within target: AXUIElement) {
    guard isFront() else { fail("wechat_not_frontmost") }
    var hit: AXUIElement?
    guard AXUIElementCopyElementAtPosition(systemWide, Float(p.x), Float(p.y), &hit) == .success, var e = hit else { fail("target_obscured") }
    for _ in 0..<60 {
        if CFEqual(e, target) { return }
        guard let parent = attr(e, kAXParentAttribute), CFGetTypeID(parent) == AXUIElementGetTypeID() else { break }
        e = parent as! AXUIElement
    }
    fail("target_obscured")
}
func moveMouse(_ p: CGPoint, within target: AXUIElement) { guardPoint(p, within: target); CGEvent(mouseEventSource: nil, mouseType: .mouseMoved, mouseCursorPosition: p, mouseButton: .left)?.post(tap: .cghidEventTap) }
/// Click the centre of `target`: one down/up pair. After the pause the target's geometry must be unchanged, `recheck`
/// runs, and the point guard runs again; between that last check and the press there is no sleep.
func mouseClick(_ target: AXUIElement, recheck: (() -> Void)? = nil) {
    guard let f = frameOf(target) else { fail("target_obscured") }
    let p = CGPoint(x: f.midX, y: f.midY)
    // Keep this pause. click_send writes pressMark before this call, and the bridge reads a mark only when it reached
    // stderr before the time limit killed the helper. The pause puts the press well after the mark.
    moveMouse(p, within: target); usleep(60_000)
    guard let f2 = frameOf(target), f2 == f else { fail("state_changed") }
    recheck?()
    guardPoint(p, within: target)
    CGEvent(mouseEventSource: nil, mouseType: .leftMouseDown, mouseCursorPosition: p, mouseButton: .left)?.post(tap: .cghidEventTap)
    usleep(40_000)
    CGEvent(mouseEventSource: nil, mouseType: .leftMouseUp, mouseCursorPosition: p, mouseButton: .left)?.post(tap: .cghidEventTap)
    usleep(60_000)
}
func str(_ e: AXUIElement?, _ a: String = kAXValueAttribute) -> String? { e.flatMap { attr($0, a) as? String } }

/// The Send control: exactly one AXButton with the Send title of a WeChat language, right of the composer centre and
/// just below its top edge. Zero or several candidates mean the layout changed: no match.
let sendTitles: Set<String> = ["发送", "Send"]
func sendButton(_ w: AXUIElement, _ cf: CGRect) -> AXUIElement? {
    var found: [AXUIElement] = []
    visited = 0
    func walk(_ e: AXUIElement, _ depth: Int) {
        if depth > 16 || visited > 6000 { return }
        visited += 1
        if (attr(e, kAXRoleAttribute) as? String) == "AXButton", sendTitles.contains(str(e, kAXTitleAttribute) ?? ""), let f = frameOf(e),
           f.minX > cf.midX, f.minY >= cf.maxY - 20, f.minY < cf.maxY + 120, f.maxX <= cf.maxX + 40 { found.append(e) }
        for k in children(e) { walk(k, depth + 1) }
    }
    walk(w, 0)
    return found.count == 1 ? found[0] : nil
}

func chatState(_ w: AXUIElement) -> [String: Any]? {
    guard let label = findFresh(w, { ident($0) == "current_chat_name_label" }) else { return nil }
    let composer = findFresh(w) { ident($0) == "chat_input_field" }
    let send = composer.flatMap(frameOf).flatMap { sendButton(w, $0) }
    var bubbles: [String] = []
    var shown = 0
    if let list = findFresh(w, { ident($0) == "chat_message_list" }) {
        let items = children(list).filter { ident($0) == "chat_bubble_item_view" }
        shown = items.count
        bubbles = items.compactMap { str($0, kAXTitleAttribute) }
    }
    var r: [String: Any] = ["title": str(label) ?? NSNull(), "bubbles": bubbles, "bubble_count": shown]
    r["count_label"] = str(findFresh(w) { ident($0) == "current_chat_count_label" }) ?? NSNull()
    r["composer_text"] = composer.flatMap { str($0) } ?? NSNull()
    r["send_enabled"] = send.flatMap { attr($0, kAXEnabledAttribute) as? Bool } ?? NSNull()
    return r
}
/// The named chat is open, with the right kind, in this same run.
func chatIs(_ s: [String: Any]?) -> Bool { same(s?["title"] as? String, name) && (s?["count_label"] is String) == group }
/// The databases compare a proof text with this many messages of every other chat (PROOF_TAIL in search/live.py).
/// A window that shows more bubbles than that can show an older message of another chat, so it proves nothing.
let proofWindow = 40
/// The open chat shows a bubble equal, scalar by scalar, to one of the proof texts. No proof text means no proof.
func proven(_ s: [String: Any]?) -> Bool {
    guard !proof.isEmpty, let bubbles = s?["bubbles"] as? [String] else { return false }
    guard let shown = s?["bubble_count"] as? Int, shown <= proofWindow else { return false }
    return bubbles.contains { b in let bs = scalars(b); return proof.contains { $0 == bs } }
}

/// The window gives no scroll position, and a chat that is scrolled up shows old messages, which the proof check does
/// not cover. So the message list is wheeled down until three steps in a row change nothing that it shows: the chat
/// is then at its end. Each step waits for the list to draw. A missing list or a list that still changes after
/// scrollSteps steps ends the command with chat_unverified; a covered list ends it with the code of guardPoint.
/// Nothing is written or pressed after any of them. 24 steps take about 9 seconds, inside the time that the driver
/// gives each command. The steps that write and press call this in their own run, right before they look for a
/// proof text, so the proof is always read from the end of the chat that is open at that moment.
let scrollSteps = 24
/// Written to stderr right before the press (PRESS_MARK in macos.py).
let pressMark = "wechat_ui: pressing"
func scrollToEnd(_ w: AXUIElement) {
    func messageList() -> AXUIElement? { findFresh(w) { ident($0) == "chat_message_list" } }
    func shown() -> String? {
        messageList().map { l in children(l).map { ident($0) + "\u{1}" + (str($0, kAXTitleAttribute) ?? "") }.joined(separator: "\u{2}") }
    }
    guard var last = shown() else { fail("chat_unverified") }
    var still = 0
    for _ in 0..<scrollSteps {
        guard let l = messageList(), let f = frameOf(l) else { fail("chat_unverified") }
        let p = CGPoint(x: f.midX, y: f.midY)
        moveMouse(p, within: l); usleep(40_000)
        guardPoint(p, within: l)
        CGEvent(scrollWheelEvent2Source: nil, units: .line, wheelCount: 1, wheel1: -30, wheel2: 0, wheel3: 0)?.post(tap: .cghidEventTap)
        usleep(250_000)
        guard let now = shown() else { fail("chat_unverified") }
        still = now == last ? still + 1 : 0
        last = now
        if still >= 3 { return }
    }
    fail("chat_unverified")
}

switch command {
case "activate":
    if !isFront() { run("/usr/bin/open", ["-b", "com.tencent.xinWeChat"]) }
    for _ in 0..<20 { if isFront() { break }; usleep(100_000) }
    isFront() ? out(["ok": true]) : fail("wechat_not_frontmost")
case "state":
    guard let w = window() else { fail("no_window") }
    guard let s = chatState(w) else { out(["state": NSNull()]) }
    out(["state": s])
case "open":
    guard !name.isEmpty, let w = window() else { fail("usage") }
    func list() -> AXUIElement? { findFresh(w) { ident($0) == "session_list" } }
    // Rows are direct children of the list. The name must match scalar by scalar (no normalization and no trimming,
    // so "A" never opens a row named "A " and an NFC name never opens an NFD row), like every title check that
    // follows. The prefix is stripped on scalars too, so a leading combining mark stays part of the name.
    let rowPrefix = scalars("session_item_")
    func rowName(_ e: AXUIElement) -> [Unicode.Scalar]? {
        let id = scalars(ident(e))
        return id.starts(with: rowPrefix) ? Array(id.dropFirst(rowPrefix.count)) : nil
    }
    func rows() -> [AXUIElement] { list().map { l in children(l).filter { rowName($0) != nil } } ?? [] }
    func matches(_ rs: [AXUIElement]) -> [AXUIElement] { rs.filter { rowName($0) == nameScalars } }
    // Two exposed rows with the same name: refuse rather than pick one.
    func matching(_ rs: [AXUIElement]) -> AXUIElement? {
        let m = matches(rs)
        if m.count > 1 { fail("chat_name_ambiguous") }
        return m.first
    }
    func row() -> AXUIElement? { matching(rows()) }
    // The chat list must already show. The helper never presses a tab or other control it cannot identify, so
    // it does not switch tabs to find the list: the user opens the Chats tab.
    guard list() != nil else { fail("chat_list_not_showing") }
    // The named chat is wheeled to its end here too, so that the caller reads the proof from the end of the chat.
    if chatIs(chatState(w)), matches(rows()).count <= 1 { scrollToEnd(w); out(["ok": true]) }
    func scroll(_ lines: Int32) {
        guard let l = list(), let f = frameOf(l) else { return }
        let p = CGPoint(x: f.midX, y: f.midY)
        moveMouse(p, within: l); usleep(40_000)
        guardPoint(p, within: l)
        CGEvent(scrollWheelEvent2Source: nil, units: .line, wheelCount: 1, wheel1: lines, wheel2: 0, wheel3: 0)?.post(tap: .cghidEventTap); usleep(120_000)
    }
    // Counts only, never names: how many rows were ever exposed, scroll steps, and whether the list end was reached.
    var steps = 0, seen = 0, atEnd = false
    func diag(_ code: String) -> Never { out(["error": code, "diag": "rows_now=\(rows().count) rows_max=\(seen) steps=\(steps) at_end=\(atEnd) list=\(list() != nil) front=\(isFront())"]) }
    for _ in 0..<12 { scroll(30) }
    // Progress is the exposed rows' ids and positions: when three wheel steps change neither, the list has ended.
    // The deadline leaves time for the steps after it (the row, the title wait, the scroll of the chat) under the
    // driver's timeout, so the failure still reports its counts.
    func signature(_ rs: [AXUIElement]) -> String {
        guard let f = rs.first else { return "" }
        return rs.map { ident($0) }.joined(separator: "|") + "@\(Int(frameOf(f)?.minY ?? 0))"
    }
    let started = Date()
    var lastSignature = "", still = 0
    while steps < 300 {
        let rs = rows(); seen = max(seen, rs.count)
        if matching(rs) != nil { break }
        let sig = signature(rs)
        still = sig == lastSignature ? still + 1 : 0
        lastSignature = sig
        if still >= 3 { atEnd = true; break }
        if Date().timeIntervalSince(started) > 70 { break }
        scroll(-4); steps += 1
    }
    guard row() != nil else { diag("chat_not_in_list") }
    for _ in 0..<30 {   // bring the whole row inside the list, then click once
        guard let l = list(), let rw = row(), let lf = frameOf(l), let rf = frameOf(rw) else { diag("chat_not_in_list") }
        if rf.minY >= lf.minY && rf.maxY <= lf.maxY && rf.width > 0 {
            mouseClick(rw)
            // The caller checks which chat the click opened. Only the named chat is scrolled; another chat is left
            // as it is, and the caller refuses it.
            for _ in 0..<20 { if chatIs(chatState(w)) { break }; usleep(100_000) }
            if chatIs(chatState(w)) { scrollToEnd(w) }
            out(["ok": true])
        }
        scroll(rf.maxY > lf.maxY ? -1 : 1)
    }
    diag("row_not_visible")
case "set_composer":
    // Writes only if, in this same run, the named chat is open, shows a proof text and the composer is still empty,
    // so a chat switch or a draft typed since the last read is never overwritten.
    guard !name.isEmpty, let w = window() else { fail("usage") }
    guard chatIs(chatState(w)) else { fail("state_changed") }
    scrollToEnd(w)   // in this run: the proof below is read from the end of the chat that is open now
    let s = chatState(w)
    if chatIs(s), !proven(s) { fail("chat_unverified") }
    guard chatIs(s), (s?["composer_text"] as? String) == "", let c = findFresh(w, { ident($0) == "chat_input_field" }) else { fail("state_changed") }
    AXUIElementSetAttributeValue(c, kAXValueAttribute as CFString, text as CFString) == .success ? out(["ok": true]) : fail("ui_unavailable")
case "click_send":
    // Everything is re-verified in this same run, right before the click, so a chat switch or a draft edit since the
    // last read cannot send the wrong thing. Any `fail` here happens before the click; after the click the only reply
    // is ok.
    guard !name.isEmpty, let w = window() else { fail("usage") }
    func verified() -> Bool {
        let s = chatState(w)
        return chatIs(s) && proven(s) && same(s?["composer_text"] as? String, text) && (s?["send_enabled"] as? Bool) == true
    }
    guard chatIs(chatState(w)) else { fail("state_changed") }
    scrollToEnd(w)   // in this run: the proof below is read from the end of the chat that is open now
    let first = chatState(w)
    if chatIs(first), !proven(first) { fail("chat_unverified") }
    guard verified() else { fail("state_changed") }
    guard let composer = findFresh(w, { ident($0) == "chat_input_field" }), let cf = frameOf(composer),
          let b = sendButton(w, cf) else { fail("send_control_not_found") }
    // The bridge reads this line only when the run ends without a reply (a crash or its time limit). Without it the
    // run ended before the press, so nothing can have been sent.
    FileHandle.standardError.write(Data((pressMark + "\n").utf8))
    mouseClick(b, recheck: { if !verified() { fail("state_changed") } })
    out(["ok": true])
case "clear_composer":
    // Clears only if, in this same run, the same chat is open and the composer still holds exactly our text.
    guard !name.isEmpty, let w = window() else { fail("usage") }
    let s = chatState(w)
    guard chatIs(s), same(s?["composer_text"] as? String, text), let c = findFresh(w, { ident($0) == "chat_input_field" }) else { fail("state_changed") }
    AXUIElementSetAttributeValue(c, kAXValueAttribute as CFString, "" as CFString) == .success ? out(["ok": true]) : fail("ui_unavailable")
default: fail("usage")
}
