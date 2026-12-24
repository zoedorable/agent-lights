// Agent light: small lights for the Claude Code sessions on this Mac (README.md). A strip of its own floats just
// under the menu bar, centred on every display, one block of 8 dots per session side by side in a dark pill; the menu
// bar keeps one dot in the aggregate colour for the menu (on a laptop's built-in display the menu bar is often full,
// and the notch can push a status item out of sight). Reads the state dir hook.sh writes (one JSON file per session:
// state, since, label) once a second. The lights are modelled on a USB LED status strip (8 LEDs, a comet while an
// agent works, a double blink when it needs you, solid green when done):
//   red dots          waiting: blocked on a permission prompt or a question; a soft double blink every 4 s
//   green dots        done: the turn finished, your turn; steady (gone after AGENT_LIGHT_DONE_FADE, 3600 s)
//   cyan dots         working: a comet runs through the session's dots
//   dim grey dot      in the menu bar: no session drawn (the strip under it is gone then)
// Red first, then green, then cyan, oldest first within a state; at most 6 blocks under the menu bar, then "+N".
// Sessions with the same `group` in their files (AGENT_LIGHT_GROUP in their environment) are one block together. A
// session whose agent process is gone (`pid` and `started` in its file) is not drawn.
// AGENT_LIGHT_BAR=strip (the default with AGENT_LIGHT_EDGE=off) draws the menu bar strip instead of the dot: the 8
// dots shared out among the sessions (one session: all 8; three: 3, 3, 2), at most 8, then "+N". No sounds, no
// notifications.
// AGENT_LIGHT_HERDR=remote: the app also runs herdr.py from the state dir every AGENT_LIGHT_HERDR_INTERVAL (5)
// seconds, off the main thread, which writes the agents of saved herdr machines into the state dir through hook.sh;
// at quit it runs `herdr.py stop`, which takes them out again. Their files carry a `machine`, shown before the name.
// Build: swiftc -O -o AgentLight AgentLight.swift (Command Line Tools, no Xcode project).
// `AgentLight --selftest [dir]` prints the aggregate state of a state dir as one word, the menu bar item (`dot
// waiting`, or the strip's row: `waiting done working`, `+N` past the cap, `hollow` when empty), the row under the
// menu bar (`none` when nothing is drawn, `off`), the switches in effect and the menu's session lines, then exits.
import AppKit

let env = ProcessInfo.processInfo.environment
let args = CommandLine.arguments
let selftestAt = args.firstIndex(of: "--selftest")  // `--selftest [dir]` reads that dir instead of the state dir
let stateDir = selftestAt.flatMap { args.count > $0 + 1 ? args[$0 + 1] : nil } ?? env["AGENT_LIGHT_DIR"]
    ?? (NSHomeDirectory() as NSString).appendingPathComponent(".local/state/agent-light")

// a setting: the environment, else the first KEY=value line of the state dir's config (parsed, never run; the
// environment wins, as in hook.sh)
func setting(_ key: String) -> String? {
    if let value = env[key] { return value }
    let path = (stateDir as NSString).appendingPathComponent("config")
    let text = (try? String(contentsOfFile: path, encoding: .utf8)) ?? ""
    return text.split(whereSeparator: \.isNewline).first { $0.hasPrefix(key + "=") }
        .map { String($0.dropFirst(key.count + 1)) }
}

let doneFade = TimeInterval(setting("AGENT_LIGHT_DONE_FADE") ?? "") ?? 3600
let staleAfter: TimeInterval = 24 * 3600  // hook.sh removes these on its next run
// the switches, read once at start; a value other than the ones named is the default
let edgeOn = setting("AGENT_LIGHT_EDGE") != "off"  // the strip under the menu bar: top (default) or off
let barStrip = ["dot": false, "strip": true][setting("AGENT_LIGHT_BAR") ?? ""] ?? !edgeOn  // the menu bar's look
let capture = setting("AGENT_LIGHT_CAPTURE") == "1"  // 1: no request to leave the strip out of screen capture
let maxBlocks = 8  // the dots of a block (and of the menu bar's strip); also the sessions that strip draws
let edgeMax = 6  // sessions side by side under the menu bar
// geometry in points: `glow` is the room the halo needs around the strip, `sessionGap` the extra space between two
// sessions' dots
let dotD: CGFloat = 6, dotGap: CGFloat = 4.5, sessionGap: CGFloat = 3, glow: CGFloat = 4.5
// under the menu bar: `edgeGap` between two sessions' blocks, the pill around them (black at `pillAlpha`, corner
// radius `pillRadius`, padding `padY` by `padX`), its top `edgeDrop` under the menu bar
let edgeGap: CGFloat = 14, padX: CGFloat = 9, padY: CGFloat = 5, pillRadius: CGFloat = 8, edgeDrop: CGFloat = 4
// the pill's black, 0 (only the dots) to 1 (solid): AGENT_LIGHT_PILL in percent, 40 unless set
let pillAlpha: CGFloat = CGFloat(min(100, max(0, Int(setting("AGENT_LIGHT_PILL") ?? "") ?? 40))) / 100
// the strip under the menu bar against the menu bar's dot size, in percent: AGENT_LIGHT_SCALE, 110 unless set
let edgeScale: CGFloat = CGFloat(min(300, max(100, Int(setting("AGENT_LIGHT_SCALE") ?? "") ?? 110))) / 100
// animation: the comet moves `cometSpeed` dots a second with a tail of `cometTail` dots and pauses `cometPause` dots
// off the end; unlit dots of a working session stay at `dimLevel`
let cometSpeed = 7.0, cometTail = 3.0, cometPause = 2.0, dimLevel = 0.22
// the agents of saved herdr machines: AGENT_LIGHT_HERDR `remote` runs herdr.py every `herdrInterval` seconds (2 to
// 3600, 5 unless set); `off` (the default) never does
let herdrRemote = setting("AGENT_LIGHT_HERDR") == "remote"
let herdrInterval = TimeInterval(min(3600, max(2, Int(setting("AGENT_LIGHT_HERDR_INTERVAL") ?? "") ?? 5)))

enum Light: Int, Comparable {
    case idle = 0, working, done, waiting
    static func < (a: Light, b: Light) -> Bool { a.rawValue < b.rawValue }
    var word: String { ["idle", "working", "done", "waiting"][rawValue] }
    var words: String { ["finished", "working", "finished", "needs input"][rawValue] }  // the menu's
}

struct Session {
    let id: String  // the file name without .json: hook.sh's sanitised session id
    let label: String
    let state: String
    let since: TimeInterval
    var machine: String? = nil  // the herdr machine of a remote session (herdr.py); nil for one on this Mac
    var group: String? = nil  // AGENT_LIGHT_GROUP of the session's environment, reduced by hook.sh; nil without one
    // what this session contributes to the light; a done fades to idle after doneFade
    func light(now: TimeInterval) -> Light {
        switch state {
        case "waiting": return .waiting
        case "done": return now - since < doneFade ? .done : .idle
        case "working": return .working
        default: return .idle
        }
    }
}

// whether a session's agent process is gone, or its pid belongs to another process by now: the start time in the file
// is the text hook.sh got from ps, "Wed Dec 3 08:05:09 2025" in UTC. Any doubt (a time not in that form, a process
// that cannot be looked up) is no.
func gone(pid: Int32, started: String) -> Bool {
    guard pid > 0, started.contains(":") else { return false }
    var info = kinfo_proc()
    var size = MemoryLayout<kinfo_proc>.stride
    var mib = [CTL_KERN, KERN_PROC, KERN_PROC_PID, pid]
    guard sysctl(&mib, 4, &info, &size, nil, 0) == 0 else { return false }
    if size == 0 || Int32(info.kp_proc.p_stat) == SZOMB { return true }
    var at = info.kp_proc.p_starttime.tv_sec, utc = tm()
    gmtime_r(&at, &utc)
    let day = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"][Int(utc.tm_wday)]
    let month = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"][Int(utc.tm_mon)]
    let time = String(format: "%02d:%02d:%02d", utc.tm_hour, utc.tm_min, utc.tm_sec)
    return "\(day) \(month) \(utc.tm_mday) \(time) \(utc.tm_year + 1900)" != started
}

func readSessions(_ dir: String, now: TimeInterval) -> [Session] {
    let names = (try? FileManager.default.contentsOfDirectory(atPath: dir)) ?? []
    return names.filter { $0.hasSuffix(".json") && !$0.hasPrefix(".") }.compactMap { name in
        let path = (dir as NSString).appendingPathComponent(name)
        guard let data = FileManager.default.contents(atPath: path),
              let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let state = obj["state"] as? String, let since = (obj["since"] as? NSNumber)?.doubleValue,
              ["working", "waiting", "done"].contains(state), now - since < staleAfter else { return nil }
        if let pid = (obj["pid"] as? NSNumber)?.int32Value, let started = obj["started"] as? String,
           gone(pid: pid, started: started) { return nil }
        let machine = (obj["machine"] as? String).flatMap { $0.isEmpty ? nil : $0 }
        let group = (obj["group"] as? String).flatMap { $0.isEmpty ? nil : $0 }
        return Session(id: String(name.dropLast(5)), label: obj["label"] as? String ?? "session", state: state,
                       since: since, machine: machine, group: group)
    }
}

// what is drawn as one block: a session of its own, or all sessions of one group
struct Block {
    let group: String?  // nil: a session of its own
    var members: [Session]
    // a group is red while any member waits, else cyan while any works, green when all are finished, and gone once the
    // last finish has faded
    func light(now: TimeInterval) -> Light { dotLight(members.map { $0.light(now: now) }) }
    // since when, for the order within a state: the longest of the members in the block's state, for a finished group
    // the last finish
    func since(now: TimeInterval) -> TimeInterval {
        let light = light(now: now)
        let times = members.filter { $0.light(now: now) == light }.map(\.since)
        return (light == .done || light == .idle ? times.max() : times.min()) ?? 0
    }
    var id: String { group ?? members[0].id }
}

func blocks(_ sessions: [Session]) -> [Block] {
    var out: [Block] = [], at: [String: Int] = [:]
    for s in sessions {
        if let g = s.group, let i = at[g] {
            out[i].members.append(s)
        } else {
            if let g = s.group { at[g] = out.count }
            out.append(Block(group: s.group, members: [s]))
        }
    }
    return out
}

func aggregate(_ sessions: [Session], now: TimeInterval) -> Light {
    blocks(sessions).map { $0.light(now: now) }.max() ?? .idle
}

// the one dot in the menu bar, and a group's block: red while any session waits, else cyan while any still works, green
// only when every lit session is done. Not the row's first block: a finished session in front would turn the dot green
// while another is still working.
func dotLight(_ lights: [Light]) -> Light {
    for l in [Light.waiting, .working, .done] where lights.contains(l) { return l }
    return .idle
}

// most urgent first (waiting, done, working, then faded done), oldest first within a state, the id last so the
// order never flickers between two reads
func ordered(_ blocks: [Block], now: TimeInterval) -> [Block] {
    blocks.map { (block: $0, light: $0.light(now: now), since: $0.since(now: now)) }.sorted { a, b in
        if a.light != b.light { return a.light > b.light }
        return a.since != b.since ? a.since < b.since : a.block.id < b.block.id
    }.map(\.block)
}

// the lights drawn as blocks, in row order (faded done ones are not drawn)
func lit(_ sessions: [Session], now: TimeInterval) -> [Light] {
    ordered(blocks(sessions), now: now).map { $0.light(now: now) }.filter { $0 != .idle }
}

// a row: at most `cap` blocks, and how many more there are
func row(_ lights: [Light], cap: Int) -> (lights: [Light], more: Int) {
    (Array(lights.prefix(cap)), max(0, lights.count - cap))
}

// a row in words for --selftest: `waiting done working`, `+N` past the cap, `empty` when there is no block
func rowWords(_ row: (lights: [Light], more: Int), empty: String) -> String {
    if row.lights.isEmpty { return empty }
    return (row.lights.map(\.word) + (row.more > 0 ? ["+\(row.more)"] : [])).joined(separator: " ")
}

// "now", "4 min", "1 h 5 min"
func ago(_ seconds: TimeInterval) -> String {
    let m = Int(max(0, seconds)) / 60
    if m < 1 { return "now" }
    return m < 60 ? "\(m) min" : (m % 60 == 0 ? "\(m / 60) h" : "\(m / 60) h \(m % 60) min")
}

// the menu's name for each session: the folder name, after `box: ` for a session on the herdr machine `box`, and
// where two share a name, the session id's first 4 characters
func names(_ sessions: [Session]) -> [String] {
    let base = sessions.map { s in s.machine.map { "\($0): \(s.label)" } ?? s.label }
    var count: [String: Int] = [:]
    for b in base { count[b, default: 0] += 1 }
    return zip(sessions, base).map { s, b in count[b, default: 0] > 1 ? "\(b) (\(s.id.prefix(4)))" : b }
}

// a group's counts, "1 needs input, 6 working, 8 finished", without the states no member is in; a faded one is finished
func counts(_ group: Block, now: TimeInterval) -> String {
    let words = group.members.map { $0.light(now: now).words }
    return [Light.waiting, .working, .done].map(\.words).compactMap { w in
        let n = words.filter { $0 == w }.count
        return n > 0 ? "\(n) \(w)" : nil
    }.joined(separator: ", ")
}

// one menu line per block, in row order: "my-project: needs input, 6 min" for a session, "my-group: 1 needs input, 6
// working" for a group, and under a group's line one like a session's for each member that waits (`member`)
func menuLines(_ sessions: [Session], now: TimeInterval) -> [(light: Light, text: String, member: Bool)] {
    let rows = ordered(blocks(sessions), now: now)
    let waiting = rows.map { row in  // a group's members that wait, oldest first
        row.group == nil ? [] : ordered(row.members.filter { $0.light(now: now) == .waiting }
            .map { Block(group: nil, members: [$0]) }, now: now).map { $0.members[0] }
    }
    // only the sessions that get a line of their own count for a name that two share
    var named = names(zip(rows, waiting).flatMap { $0.group == nil ? $0.members : $1 })[...]
    func line(_ s: Session, member: Bool) -> (light: Light, text: String, member: Bool) {
        (s.light(now: now), "\(named.removeFirst()): \(s.light(now: now).words), \(ago(now - s.since))", member)
    }
    return zip(rows, waiting).flatMap { row, waiting in
        guard let group = row.group else { return [line(row.members[0], member: false)] }
        return [(row.light(now: now), "\(group): \(counts(row, now: now))", false)]
            + waiting.map { line($0, member: true) }
    }
}

if selftestAt != nil {
    let now = Date().timeIntervalSince1970
    let sessions = readSessions(stateDir, now: now)
    let lights = lit(sessions, now: now)
    print(aggregate(sessions, now: now).word)
    print(barStrip ? rowWords(row(lights, cap: maxBlocks), empty: "hollow") : "dot \(dotLight(lights).word)")
    print(edgeOn ? rowWords(row(lights, cap: edgeMax), empty: "none") : "off")
    print("edge=\(edgeOn ? "top" : "off") bar=\(barStrip ? "strip" : "dot") capture=\(capture ? 1 : 0)"
          + " herdr=\(herdrRemote ? "remote" : "off")")
    for line in menuLines(sessions, now: now) { print((line.member ? "  " : "") + line.text) }
    exit(0)
}

// the status strip's colours (cyan #26d8ff working, red #ff2d20 needs you, green #30d158 done) on a dark menu bar (and
// on the dark pill under it); a slightly deeper cyan and green on a light one so they keep their contrast
func hex(_ dark: UInt32, _ light: UInt32) -> NSColor {
    func c(_ v: UInt32) -> NSColor {
        NSColor(srgbRed: CGFloat((v >> 16) & 0xff) / 255, green: CGFloat((v >> 8) & 0xff) / 255,
                blue: CGFloat(v & 0xff) / 255, alpha: 1)
    }
    return NSColor(name: nil) { $0.bestMatch(from: [.aqua, .darkAqua]) == .darkAqua ? c(dark) : c(light) }
}

func colour(_ light: Light) -> NSColor {
    switch light {
    case .waiting: return hex(0xff4638, 0xf02315)  // on dark a step brighter than the strip's red
    case .done: return hex(0x30d158, 0x1fb84a)  // steady and all eight lit: the strip's own green, no extra glow
    case .working: return hex(0x58e4ff, 0x00a9e0)
    case .idle: return .secondaryLabelColor
    }
}

// how the menu bar strip's 8 dots are shared out: as even as it goes, the extra ones to the most urgent sessions (3
// sessions: 3, 3, 2)
func share(_ sessions: Int) -> [Int] {
    guard sessions > 0 else { return [] }
    let n = min(sessions, maxBlocks)
    return (0..<n).map { maxBlocks / n + ($0 < maxBlocks % n ? 1 : 0) }
}

// brightness (0...1) of dot `j` of a session's `count` dots at time `t` (seconds)
func level(_ light: Light, dot j: Int, of count: Int, at t: Double) -> Double {
    switch light {
    case .idle: return 0.4
    case .done: return 1
    case .waiting:  // two short dips at the start of every 4 s, all dots together
        let x = t.truncatingRemainder(dividingBy: 4)
        return (x < 0.18 || (x >= 0.36 && x < 0.54)) ? 0.25 : 1
    case .working:
        if count < 2 { return 0.675 + 0.325 * cos(2 * Double.pi * t / 3) }  // one dot cannot carry a comet: it breathes
        let span = Double(count) + cometTail + cometPause
        let head = (t * cometSpeed).truncatingRemainder(dividingBy: span)
        let behind = head - Double(j)  // how far the head is past this dot
        guard behind >= 0, behind < cometTail else { return dimLevel }
        return max(dimLevel, 1 - behind / cometTail)
    }
}

// one dot: lit in the light's colour at `level` (halo and a brighter centre), or for idle a dim flat dot
func drawDot(_ light: Light, in rect: NSRect, level: Double) {
    let path = NSBezierPath(ovalIn: rect)
    let a = CGFloat(level)
    if light == .idle {
        colour(.idle).withAlphaComponent(a).setFill()
        path.fill()
        return
    }
    let base = (colour(light).usingColorSpace(.sRGB) ?? colour(light))
    NSGraphicsContext.saveGraphicsState()
    let halo = NSShadow()
    let calm = light == .done  // eight steady dots side by side: less halo and a less white centre, or they run together
    halo.shadowColor = base.withAlphaComponent((calm ? 0.55 : 1) * a * a)  // the halo falls off faster than the dot
    halo.shadowBlurRadius = calm ? glow * 0.6 : glow
    halo.shadowOffset = .zero
    halo.set()
    base.withAlphaComponent(a).setFill()
    path.fill()
    NSGraphicsContext.restoreGraphicsState()
    let bright = (base.blended(withFraction: calm ? 0.45 : 0.7, of: .white) ?? base).withAlphaComponent(a)
    NSGradient(colors: [bright, base.withAlphaComponent(a)], atLocations: [0, 0.8],
               colorSpace: .sRGB)?.draw(in: path, relativeCenterPosition: NSPoint(x: 0, y: 0.25))
}

// blocks of dots side by side from (x, y): `counts[i]` dots lit as `lights[i]` at time `t`, `between` points from
// one block's last dot to the next one's first; the menu bar strip and the strip under it both draw with this
func drawBlocks(_ lights: [Light], _ counts: [Int], x: CGFloat, y: CGFloat, between: CGFloat, at t: Double) {
    var x = x
    for (light, count) in zip(lights, counts) {
        for j in 0..<count {
            drawDot(light, in: NSRect(x: x, y: y, width: dotD, height: dotD),
                    level: level(light, dot: j, of: count, at: t))
            x += dotD + dotGap
        }
        x += between - dotGap
    }
}

func blocksWidth(_ counts: [Int], between: CGFloat) -> CGFloat {
    let dots = CGFloat(counts.reduce(0, +))
    return dots * dotD + (dots - CGFloat(counts.count)) * dotGap + CGFloat(max(0, counts.count - 1)) * between
}

// the `+N` after the last block under the menu bar: small grey text on the dark pill
func moreText(_ more: Int) -> NSAttributedString {
    NSAttributedString(string: "+\(more)", attributes: [
        .font: NSFont.monospacedDigitSystemFont(ofSize: 10, weight: .medium),
        .foregroundColor: NSColor(white: 1, alpha: 0.55),
    ])
}

// the pill under the menu bar for `blocks` sessions and `more` past the cap
func edgeSize(_ blocks: Int, more: Int) -> NSSize {
    let text = more > 0 ? edgeGap / 2 + ceil(moreText(more).size().width) : 0
    let width = blocksWidth(Array(repeating: maxBlocks, count: blocks), between: edgeGap)
    return NSSize(width: ((2 * padX + width + text) * edgeScale).rounded(.up),
                  height: ((dotD + 2 * padY) * edgeScale).rounded(.up))
}

// the strip under the menu bar on one screen: the dark pill with a full block of maxBlocks dots per session
final class EdgeView: NSView {
    var lights: [Light] = []
    var more = 0
    var t = 0.0  // the animation clock, the same as the menu bar's

    override func draw(_ dirtyRect: NSRect) {
        NSColor(white: 0, alpha: pillAlpha).setFill()
        NSBezierPath(roundedRect: bounds, xRadius: pillRadius * edgeScale, yRadius: pillRadius * edgeScale).fill()
        let scale = NSAffineTransform()  // everything inside the pill is laid out at the bar's size, then enlarged
        scale.scale(by: edgeScale)
        scale.concat()
        let counts = Array(repeating: maxBlocks, count: lights.count)
        drawBlocks(lights, counts, x: padX, y: padY, between: edgeGap, at: t)
        guard more > 0 else { return }
        let text = moreText(more)
        text.draw(at: NSPoint(x: padX + blocksWidth(counts, between: edgeGap) + edgeGap / 2,
                              y: (bounds.height / edgeScale - text.size().height) / 2))
    }
}

// a line in app.log (the LaunchAgent's StandardErrorPath)
func warn(_ text: String) {
    FileHandle.standardError.write(Data("\(Date()) \(text)\n".utf8))
}

// herdr.py from the state dir, one run at a time (README.md, "Sessions on other machines"). It runs on a queue of its
// own, never on the main thread, except the stop at quit. herdr.py kills its herdr calls after their own timeout; the
// timeout here is a backstop. It prints nothing; what it writes to stderr lands in app.log.
final class HerdrRunner: @unchecked Sendable {  // `current` and `busy` only under `lock`
    let script = (stateDir as NSString).appendingPathComponent("herdr.py")
    let queue = DispatchQueue(label: "io.github.agent-light.herdr")
    private let lock = NSLock()
    private var current: Process?
    private var busy = false

    // a poll on the queue, unless the previous one is still under way; `then` on the main thread once it is over
    func poll(then: @escaping @Sendable () -> Void) {
        lock.lock()
        defer { lock.unlock() }
        guard !busy else { return }
        busy = true
        queue.async {
            self.run("poll", timeout: 120)
            self.lock.lock()
            self.busy = false
            self.lock.unlock()
            DispatchQueue.main.async(execute: then)
        }
    }

    // at quit: a poll under way is stopped, then `herdr.py stop` ends the remote sessions
    func stop() {
        lock.lock()
        if let p = current, p.isRunning { p.terminate() }
        lock.unlock()
        run("stop", timeout: 15)
    }

    // `/usr/bin/env python3 -I herdr.py <verb>`, waited for at most `timeout` seconds
    func run(_ verb: String, timeout: TimeInterval) {
        guard FileManager.default.fileExists(atPath: script) else { return }
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/usr/bin/env")
        p.arguments = ["python3", "-I", script, verb]
        p.environment = env.merging(["AGENT_LIGHT_DIR": stateDir]) { _, new in new }
        p.standardInput = FileHandle.nullDevice
        p.standardOutput = FileHandle.nullDevice
        let finished = DispatchSemaphore(value: 0)
        p.terminationHandler = { _ in finished.signal() }
        do {
            try p.run()
        } catch {
            warn("herdr.py \(verb): \(error.localizedDescription)")
            return
        }
        lock.lock()
        current = p
        lock.unlock()
        if finished.wait(timeout: .now() + timeout) == .timedOut {
            p.terminate()
            warn("herdr.py \(verb): stopped after \(Int(timeout)) s")
        }
        lock.lock()
        if current === p { current = nil }
        lock.unlock()
    }
}

@MainActor
final class AppDelegate: NSObject, NSApplicationDelegate, NSMenuDelegate {
    let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
    var lights: [Light] = []  // every block drawn, in row order; each strip takes its own cap of them
    var panels: [NSPanel] = []  // the strip under the menu bar, one per screen
    var laidOut = (blocks: -1, more: -1)  // what the panels were last laid out for
    var phase = 0.0  // animation clock, seconds
    let herdr = HerdrRunner()
    var quitOnTerm: DispatchSourceSignal?  // AGENT_LIGHT_HERDR=remote: SIGTERM quits through applicationWillTerminate

    func applicationDidFinishLaunching(_ note: Notification) {
        let menu = NSMenu()
        menu.delegate = self
        menu.autoenablesItems = false  // session lines stay enabled so their coloured blocks are not dimmed
        item.menu = menu
        item.button?.imagePosition = .imageLeft
        refresh()
        // one read per second; the lights redraw 20 times a second only while something moves (a comet or a blink)
        Timer.scheduledTimer(withTimeInterval: 1, repeats: true) { _ in MainActor.assumeIsolated { self.refresh() } }
        Timer.scheduledTimer(withTimeInterval: 0.05, repeats: true) { _ in
            MainActor.assumeIsolated {
                guard self.lights.contains(.working) || self.lights.contains(.waiting) else { return }
                self.phase += 0.05
                self.draw()
            }
        }
        // a display added, removed or rearranged, the menu bar or the Dock changed: lay the strip out again
        NotificationCenter.default.addObserver(forName: NSApplication.didChangeScreenParametersNotification,
                                               object: nil, queue: .main) { _ in
            MainActor.assumeIsolated {
                self.layout()
                self.draw()
            }
        }
        if herdrRemote {
            pollHerdr()
            Timer.scheduledTimer(withTimeInterval: herdrInterval, repeats: true) { _ in
                MainActor.assumeIsolated { self.pollHerdr() }
            }
            // launchd's SIGTERM (logout, an upgrade, uninstall) quits like Quit does, so the remote sessions are ended
            // in applicationWillTerminate rather than left behind with a push still timed
            signal(SIGTERM, SIG_IGN)
            let term = DispatchSource.makeSignalSource(signal: SIGTERM, queue: .main)
            term.setEventHandler { MainActor.assumeIsolated { NSApp.terminate(nil) } }
            term.resume()
            quitOnTerm = term
        } else if FileManager.default.fileExists(atPath: (stateDir as NSString).appendingPathComponent("herdr.state")) {
            // switched off since a run that did not end its remote sessions: herdr.py ends them, calling no herdr
            let runner = herdr
            runner.queue.async { runner.run("stop", timeout: 30) }
        }
    }

    func pollHerdr() {
        herdr.poll { MainActor.assumeIsolated { self.refresh() } }
    }

    func applicationWillTerminate(_ note: Notification) {
        if herdrRemote { herdr.stop() }
    }

    func refresh() {
        let now = Date().timeIntervalSince1970
        lights = lit(readSessions(stateDir, now: now), now: now)
        let edge = row(lights, cap: edgeMax)
        if edgeOn && (edge.lights.count, edge.more) != laidOut { layout() }
        item.button?.title = barStrip && lights.count > maxBlocks ? "+\(lights.count - maxBlocks)" : ""
        item.button?.font = NSFont.monospacedDigitSystemFont(ofSize: NSFont.smallSystemFontSize, weight: .regular)
        draw()
    }

    // one borderless panel per screen that never takes focus or a click, on every space and over full-screen apps
    func makePanel() -> NSPanel {
        let panel = NSPanel(contentRect: .zero, styleMask: [.borderless, .nonactivatingPanel], backing: .buffered,
                            defer: false)
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = false
        panel.level = .statusBar
        panel.collectionBehavior = [.canJoinAllSpaces, .stationary, .fullScreenAuxiliary, .ignoresCycle]
        panel.ignoresMouseEvents = true
        panel.hidesOnDeactivate = false  // the app is never active
        panel.canHide = false  // another app's Hide Others leaves it
        panel.isReleasedWhenClosed = false
        panel.animationBehavior = .none
        // by default asks to be left out of screen sharing and screenshots; macOS may still capture it
        panel.sharingType = capture ? .readOnly : .none
        panel.appearance = NSAppearance(named: .darkAqua)  // the strip's colours on the dark pill
        panel.contentView = EdgeView()
        return panel
    }

    // the strip under the menu bar: centred on each screen, its top edgeDrop points under the menu bar (or under the
    // notch where the menu bar hides itself, else under the screen's top); ordered out while no session is drawn
    func layout() {
        guard edgeOn else { return }
        let edge = row(lights, cap: edgeMax)
        laidOut = (edge.lights.count, edge.more)
        let screens = NSScreen.screens
        while panels.count < screens.count { panels.append(makePanel()) }
        while panels.count > screens.count { panels.removeLast().close() }
        let size = edgeSize(edge.lights.count, more: edge.more)
        for (panel, screen) in zip(panels, screens) {
            guard !edge.lights.isEmpty else { panel.orderOut(nil); continue }
            let f = screen.frame
            let bar = f.maxY - screen.visibleFrame.maxY
            let top = f.maxY - (bar > 0 ? bar : screen.safeAreaInsets.top) - edgeDrop
            panel.setFrame(NSRect(x: (f.midX - size.width / 2).rounded(), y: top - size.height, width: size.width,
                                  height: size.height), display: false)
            panel.orderFrontRegardless()
        }
    }

    // the menu bar item, drawn here rather than a template image so the colours stay (the dynamic colours resolve
    // against the menu bar's appearance, light or dark, when the image is drawn), and the strip under the menu bar
    func draw() {
        let t = phase
        let image: NSImage
        if barStrip {
            let shown = lights.isEmpty ? [Light.idle] : Array(lights.prefix(maxBlocks))
            let counts = share(shown.count)
            let width = blocksWidth(counts, between: dotGap + sessionGap) + 2 * glow
            image = NSImage(size: NSSize(width: width, height: dotD + 2 * glow), flipped: false) { _ in
                drawBlocks(shown, counts, x: glow, y: glow, between: dotGap + sessionGap, at: t)
                return true
            }
        } else {  // one dot in the aggregate colour: it breathes while working, blinks while waiting
            let light = dotLight(lights)
            image = NSImage(size: NSSize(width: dotD + 2 * glow, height: dotD + 2 * glow), flipped: false) { _ in
                drawDot(light, in: NSRect(x: glow, y: glow, width: dotD, height: dotD),
                        level: level(light, dot: 0, of: 1, at: t))
                return true
            }
        }
        image.isTemplate = false
        item.button?.image = image
        let (shown, more) = row(lights, cap: maxBlocks)
        let said = shown.isEmpty ? "no session" : shown.map(\.words).joined(separator: ", ")
        item.button?.toolTip = "Claude Code: \(said)" + (more > 0 ? " and \(more) more" : "")
        let edge = row(lights, cap: edgeMax)
        for view in panels.compactMap({ $0.contentView as? EdgeView }) {
            (view.lights, view.more, view.t) = (edge.lights, edge.more, t)
            view.needsDisplay = true
        }
    }

    // a small block for a menu line, in the session's colour (a faded done one hollow)
    func menuBlock(_ light: Light) -> NSImage {
        let image = NSImage(size: NSSize(width: 12, height: 10), flipped: false) { rect in
            let r = rect.insetBy(dx: 1, dy: 0.5)
            if light == .idle {
                let path = NSBezierPath(roundedRect: r.insetBy(dx: 0.5, dy: 0.5), xRadius: 2.5, yRadius: 2.5)
                colour(.idle).setStroke()
                path.stroke()
            } else {
                colour(light).setFill()
                NSBezierPath(roundedRect: r, xRadius: 3, yRadius: 3).fill()
            }
            return true
        }
        image.isTemplate = false
        return image
    }

    // the menu is rebuilt each time it opens: one line per session or group in the row's order, then Quit
    func menuNeedsUpdate(_ menu: NSMenu) {
        menu.removeAllItems()
        let now = Date().timeIntervalSince1970
        let lines = menuLines(readSessions(stateDir, now: now), now: now)
        if lines.isEmpty {
            menu.addItem(withTitle: "No sessions", action: nil, keyEquivalent: "").isEnabled = false
        }
        for line in lines {
            let row = menu.addItem(withTitle: line.text, action: nil, keyEquivalent: "")
            row.image = menuBlock(line.light)
            row.indentationLevel = line.member ? 1 : 0
        }
        menu.addItem(.separator())
        menu.addItem(withTitle: "Quit", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
    }
}

MainActor.assumeIsolated {  // top-level code runs on the main thread
    let app = NSApplication.shared
    app.setActivationPolicy(.accessory)  // no Dock icon
    let delegate = AppDelegate()
    app.delegate = delegate
    app.run()
}
