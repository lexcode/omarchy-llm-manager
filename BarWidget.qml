import QtQuick
import Quickshell
import Quickshell.Io
import qs.Commons
import qs.Commons as Commons
import qs.Ui

// Bar pill for the local llama-server (the same one ~/ai/run-llm.sh starts).
//
// Left click opens a card to start/stop it, pick the model and where it runs
// (the choices come from this machine's hardware), and read the electricity it
// has used. Right click starts or stops it straight away.
//
// All the real work is in tools/llmctl.py: it finds the server, reads each
// GPU's power, and meters energy into a state file, so totals survive a shell
// reload. This file only polls it: every 3 s while the server runs or the card
// is open, otherwise a light check every 15 s that only looks for the process
// (so a server started from a terminal still shows up).
BarWidget {
  id: root
  moduleName: "lexcode.llm-manager"
  implicitWidth: button.implicitWidth
  implicitHeight: button.implicitHeight

  Commons.Translations { id: strings; directory: Qt.resolvedUrl("i18n") }

  readonly property string tool: Qt.resolvedUrl("tools/llmctl.py").toString().replace("file://", "")
  readonly property real unitPrice: {
    var p = parseFloat(String(settings && settings.unitPrice !== undefined ? settings.unitPrice : "0.3727").replace(",", "."))
    return isFinite(p) && p >= 0 ? p : 0.3727
  }
  readonly property string currency: settings && settings.currency !== undefined ? String(settings.currency) : "€"
  readonly property int extraWatts: settings && settings.extraWatts !== undefined ? Number(settings.extraWatts) : 30
  readonly property int autoStopMinutes: settings && settings.autoStopMinutes !== undefined ? Number(settings.autoStopMinutes) : 30
  readonly property bool keepAwake: settings && settings.keepAwake !== undefined ? settings.keepAwake === true || settings.keepAwake === "true" : true
  readonly property string barLabel: settings && settings.barLabel ? String(settings.barLabel) : "Watts"

  property var info: ({ running: false, energy: null, gpus: [] })
  property bool popupOpen: false
  property string pending: ""        // "start" | "stop" while an action runs
  property string chosenMode: ""     // user's pick in the card; "" = follow saved
  property string chosenModel: ""    // model picked in the card until status confirms it
  property bool notifyWhenReady: false
  property double nowMs: Date.now()

  readonly property bool running: info.running === true
  readonly property string mode: chosenMode !== "" ? chosenMode : (info.preferredMode || "")
  readonly property string modelId: chosenModel !== "" ? chosenModel : (info.modelId || "")
  readonly property var modeInfo: (info.modes || []).filter(function(m) { return m.id === root.mode })[0] || null
  // Running, but on another mode or model than the one picked: offer a restart. A mode whose
  // iGPU is too small for the model runs on the CPU, so "cpu" is what it looks like running.
  readonly property bool modeMatches: !info.mode || mode === info.mode
    || (info.mode === "cpu" && !!modeInfo && !!modeInfo.cpuFallback)
  // Context slider: the pick shows at once, until status reports it saved.
  property int chosenCtx: 0
  property bool ctxDone: false        // the save of chosenCtx has finished, well or not
  readonly property var ctxInfo: info.context || null
  readonly property var ctxSteps: ctxInfo ? ctxInfo.steps : []
  readonly property int ctxValue: chosenCtx > 0 ? chosenCtx : (ctxInfo ? ctxInfo.value : 0)
  readonly property int ctxLimitIndex: ctxInfo ? Math.max(0, ctxSteps.indexOf(ctxInfo.limit)) : 0
  readonly property int ctxIndex: {
    var idx = 0
    for (var i = 0; i < ctxSteps.length; i++) if (ctxSteps[i] <= ctxValue) idx = i
    return idx
  }
  // Red (only once the limit is measured, not guessed) when the pick is at the most the free memory can hold, or past it (memory got used since).
  readonly property bool ctxAtLimit: !!ctxInfo && !ctxInfo.estimate && !!ctxInfo.memoryBound && ctxSteps.length > 1 && (ctxIndex >= ctxLimitIndex || ctxValue > ctxInfo.limit)
  // Running but loading (free memory not yet taken) or only guessed: no number to vouch for.
  readonly property bool ctxUnsure: running && !!ctxInfo && (ctxInfo.estimate || info.health !== "ready")
  function tokens(n) { return n >= 1048576 ? (n / 1048576) + "M" : Math.round(n / 1024) + "K" }
  function pickCtx(n) {
    if (n === ctxValue) return
    chosenCtx = n
    ctxDone = false
    act(["ctx", String(n)])
  }
  readonly property bool needsRestart: running && (!modeMatches
    || (!!info.runningModel && modelId !== "" && modelId !== info.runningModel)
    || (!!ctxInfo && !!ctxInfo.running && ctxValue !== ctxInfo.running))
  readonly property string phase: {
    if (pending === "stop") return "stopping"
    if (!running) return pending === "start" ? "starting" : "off"
    return info.health || "starting"
  }
  readonly property var energy: info.energy || ({ sessionWh: 0, lastSessionWh: 0, todayWh: 0, monthWh: 0, totalWh: 0, week: [] })

  function close() { popupOpen = false }

  function money(wh) {
    var c = wh / 1000 * unitPrice
    return currency + Commons.I18n.formatNumber(c, c > 0 && c < 1 ? 3 : 2)
  }
  function kwh(wh) {
    if (wh < 1000) return strings.t("energy.wh").arg(Commons.I18n.formatNumber(wh, 0))
    return strings.t("energy.kwh").arg(Commons.I18n.formatNumber(wh / 1000, wh < 10000 ? 2 : 1))
  }
  function duration(s) {
    s = Math.max(0, Math.floor(s))
    var h = Math.floor(s / 3600), m = Math.floor(s % 3600 / 60)
    return h > 0 ? h + "h " + m + "m" : (m > 0 ? m + "m" : s + "s")
  }
  // Seconds left before auto-stop, or -1 when it doesn't apply.
  readonly property int autoStopLeft: (running && autoStopMinutes > 0 && info.idleSeconds !== undefined)
    ? Math.max(0, autoStopMinutes * 60 - info.idleSeconds) : -1
  // Busy = loading, answering, or answered within the last 2 minutes (so the
  // gap between an agent's requests doesn't let the PC suspend mid-task).
  readonly property bool busy: running && (phase === "starting" || phase === "loading"
    || (info.idleSeconds !== undefined && info.idleSeconds < 120))

  function uptime() {
    if (!info.startedAt) return ""
    var s = Math.max(0, Math.floor(nowMs / 1000 - info.startedAt))
    var h = Math.floor(s / 3600), m = Math.floor(s % 3600 / 60)
    return h > 0 ? h + "h " + m + "m" : m + "m"
  }

  function poll() {
    if (statusProc.running) return
    var light = !running && !popupOpen && pending === ""
    statusProc.afterCtx = ctxDone       // a status already running may not see the save
    statusProc.command = ["python3", tool, "status", "--extra-watts", String(extraWatts)].concat(light ? ["--light"] : [])
    statusProc.running = true
  }

  // Actions run one at a time, in the order they were asked for. `mode` and `model` can take
  // a while (they size the context for Pi), so a click that lands meanwhile waits its turn
  // instead of being dropped while the card already shows it.
  property var queue: []
  function act(args) { run(["python3", tool].concat(args)) }
  function run(command) {
    if (actionProc.running) { queue = queue.concat([command]); return }
    actionProc.command = command
    actionProc.running = true
  }

  function start() {
    pending = "start"
    notifyWhenReady = true
    act(["start", mode])
  }
  function stop() {
    pending = "stop"
    notifyWhenReady = false
    act(["stop"])
  }
  function toggle() { if (running) stop(); else start() }
  function restart() {
    pending = "start"
    notifyWhenReady = true
    run(["sh", "-c", 'python3 "$1" stop && python3 "$1" start "$2"', "sh", tool, mode])
  }

  function pickMode(m) {
    chosenMode = m
    if (!running) act(["mode", m])
  }
  // Takes effect at the next start; while running, the card offers a restart.
  function pickModel(id) {
    if (id === modelId) return
    chosenModel = id
    act(["model", id])
  }

  onPopupOpenChanged: if (popupOpen) { nowMs = Date.now(); poll() }
  Component.onCompleted: poll()

  Process {
    id: statusProc
    property bool afterCtx: false
    stdout: StdioCollector {
      onStreamFinished: {
        var parsed
        try { parsed = JSON.parse(String(text || "")) } catch (e) { return }
        var wasReady = root.info.health === "ready"
        // The light check while off leaves out what it would need the GPUs for; keep the last values.
        if (parsed.light)
          ["modes", "preferredMode", "models", "modelId", "model", "modelLocked", "context"].forEach(function(k) {
            if (parsed[k] === undefined && root.info[k] !== undefined) parsed[k] = root.info[k]
          })
        root.info = parsed
        root.nowMs = Date.now()
        if (root.pending === "start" && parsed.running) root.pending = ""
        if (root.pending === "stop" && !parsed.running) root.pending = ""
        if (root.chosenMode !== "" && root.chosenMode === parsed.preferredMode && !parsed.running) root.chosenMode = ""
        if (root.chosenModel !== "" && root.chosenModel === parsed.modelId) root.chosenModel = ""
        if (statusProc.afterCtx && root.ctxDone) { root.chosenCtx = 0; root.ctxDone = false }
        if (root.autoStopMinutes > 0 && parsed.running && parsed.health === "ready" && root.pending === ""
            && parsed.idleSeconds !== undefined && parsed.idleSeconds >= root.autoStopMinutes * 60) {
          var w = parsed.watts || 0
          root.stop()
          Quickshell.execDetached(["notify-send", "-a", "LLM Manager", "Local LLM",
                                   strings.t("notify.autostopped").arg(root.autoStopMinutes).arg(root.money(w))])
        }
        if (parsed.health === "ready" && !wasReady && root.notifyWhenReady) {
          root.notifyWhenReady = false
          Quickshell.execDetached(["notify-send", "-a", "LLM Manager", "-i", "dialog-information",
                                   "Local LLM", strings.t("notify.ready").arg(parsed.model || strings.t("title")).arg(parsed.port)])
        }
      }
    }
  }

  Process {
    id: actionProc
    onExited: function(exitCode) {
      // A model switch that failed (not downloaded, unknown) mustn't stay shown as picked.
      var c = actionProc.command
      if (exitCode !== 0 && c[2] === "model" && root.chosenModel === c[3]) root.chosenModel = ""
      if (c[2] === "ctx" && c[3] === String(root.chosenCtx)) root.ctxDone = true
      if (root.queue.length > 0) {
        var next = root.queue[0]
        root.queue = root.queue.slice(1)
        Qt.callLater(root.run, next)        // after the process has fully wound down
        return
      }
      root.poll()
      // A start that dies during loading (out of memory, bad flag) leaves no
      // process behind; give it a moment, then drop the spinner state.
      if (root.pending === "start") failCheck.restart()
    }
  }

  // Holds a systemd sleep inhibitor for as long as it runs; stopping the
  // process releases it. Only "sleep": the screen still locks on idle.
  Process {
    id: inhibitor
    running: root.keepAwake && root.busy
    command: ["systemd-inhibit", "--what=sleep", "--who=LLM Manager",
              "--why=llama-server is working", "--mode=block", "sleep", "infinity"]
  }

  Timer {
    id: failCheck
    interval: 4000
    onTriggered: if (root.pending === "start" && !root.running) {
      root.pending = ""
      if (root.notifyWhenReady) {
        root.notifyWhenReady = false
        Quickshell.execDetached(["notify-send", "-u", "critical", "-a", "LLM Manager", "Local LLM",
                                 strings.t("notify.failed")])
      }
    }
  }

  Timer {
    interval: (root.running || root.popupOpen || root.pending !== "") ? 3000 : 15000
    running: true
    repeat: true
    onTriggered: root.poll()
  }

  IpcHandler {
    target: root.moduleName
    function start(): void { root.start() }
    function stop(): void { root.stop() }
    function toggle(): void { root.toggle() }
    function open(): void { root.popupOpen = true }
    function close(): void { root.popupOpen = false }
  }

  // ---- bar pill --------------------------------------------------------------

  readonly property color tone: phase === "ready" ? Commons.Color.accent
    : phase === "error" ? Commons.Color.urgent
    : phase === "off" ? Commons.Color.muted
    : (bar ? bar.barForeground : Commons.Color.foreground)

  readonly property string label: {
    if (!running) return ""
    if (barLabel === "Icon only") return ""
    if (barLabel === "Cost today") return money(energy.todayWh)
    return info.watts !== undefined && info.watts !== null ? Math.round(info.watts) + "W" : ""
  }

  WidgetButton {
    id: button
    anchors.fill: parent
    bar: root.bar
    labelVisible: false
    hasVisualContent: true
    fixedWidth: root.vertical ? -1 : pill.implicitWidth + Style.spaceReal(horizontalMargin) * 2
    fixedHeight: root.vertical ? pill.implicitHeight + Style.spaceReal(verticalPadding) * 2 : -1
    tooltipText: root.popupOpen ? "" : (root.running
      ? strings.t("tooltip.on").arg(strings.t("state." + root.phase))
          .arg(Math.round(root.info.watts || 0)).arg(root.money(root.energy.todayWh))
      : strings.t("tooltip.off"))
    onPressed: function(b) {
      if (b === Qt.RightButton) root.toggle()
      else root.popupOpen = !root.popupOpen
    }

    Row {
      id: pill
      anchors.centerIn: parent
      spacing: root.label !== "" ? Style.space(4) : 0
      Text {
        anchors.verticalCenter: parent.verticalCenter
        textFormat: Text.PlainText
        text: "󰧑" // md-brain
        color: root.tone
        font.family: root.bar ? root.bar.fontFamily : Style.font.family
        font.pixelSize: Style.font.icon
        SequentialAnimation on opacity {
          running: root.phase === "starting" || root.phase === "loading" || root.phase === "stopping"
          loops: Animation.Infinite
          onRunningChanged: if (!running) parent.opacity = 1
          NumberAnimation { to: 0.35; duration: Style.duration(700); easing.type: Easing.InOutSine }
          NumberAnimation { to: 1; duration: Style.duration(700); easing.type: Easing.InOutSine }
        }
      }
      Text {
        anchors.verticalCenter: parent.verticalCenter
        visible: root.label !== ""
        textFormat: Text.PlainText
        text: root.label
        color: root.tone
        font.family: root.bar ? root.bar.fontFamily : Style.font.family
        font.pixelSize: Style.font.bodySmall
      }
    }
  }

  // ---- card --------------------------------------------------------------------

  component Label: Text {
    textFormat: Text.PlainText
    color: Commons.Color.popups.text
    font.family: Style.font.family
    font.pixelSize: Style.font.body
  }
  component Dim: Label {
    opacity: 0.65
    font.pixelSize: Style.font.caption
  }
  component Section: Label {
    text: ""
    opacity: 0.65
    font.pixelSize: Style.font.caption
    font.bold: true
    font.letterSpacing: 1
  }

  PopupCard {
    id: popup
    anchorItem: root
    bar: root.bar
    owner: root
    open: root.popupOpen
    contentWidth: popup.fittedContentWidth(Style.space(420))
    contentHeight: popup.fittedContentHeight(column.implicitHeight)

    Column {
      id: column
      width: parent.width
      spacing: Style.space(12)

      // header
      Row {
        width: parent.width
        spacing: Style.space(10)
        Label {
          anchors.verticalCenter: parent.verticalCenter
          text: "󰧑"
          color: root.tone
          font.pixelSize: Style.font.display
        }
        Column {
          anchors.verticalCenter: parent.verticalCenter
          width: parent.width - Style.space(50)
          Label { text: strings.t("title"); font.pixelSize: Style.font.subtitle; font.bold: true }
          Dim {
            width: parent.width
            elide: Text.ElideRight
            text: {
              var parts = [strings.t("state." + root.phase)]
              if (root.running && root.uptime() !== "") parts.push(strings.t("uptime").arg(root.uptime()))
              if (root.running && root.info.tokensPerSecond)
                parts.push(strings.t("speed").arg(Commons.I18n.formatNumber(root.info.tokensPerSecond, 1)))
              return parts.join(" · ")
            }
          }
          Dim {
            visible: inhibitor.running
            text: "󰅶 " + strings.t("keepawake.on")
          }
          Dim {
            visible: root.phase === "ready"
            text: root.autoStopMinutes <= 0 ? strings.t("autostop.off")
              : root.info.idleSeconds === 0 ? strings.t("autostop.busy")
              : root.autoStopLeft >= 0 ? strings.t("autostop.in").arg(root.duration(root.autoStopLeft)) : ""
          }
        }
      }

      Dim {
        width: parent.width
        visible: !root.running && root.pending === "" && !!root.info.lastError
        wrapMode: Text.Wrap
        color: Commons.Color.urgent
        opacity: 1
        text: root.info.lastError || ""
      }

      // actions
      Row {
        spacing: Style.space(6)
        Button {
          bordered: true
          iconText: root.running ? "󰓛" : "󰐊"
          text: strings.t(root.running ? "action.stop" : "action.start")
          enabled: root.pending === ""
          opacity: enabled ? 1 : 0.5
          onClicked: root.toggle()
        }
        Button {
          bordered: true
          visible: root.phase === "ready"
          iconText: "󰻞"
          text: strings.t("action.openChat")
          onClicked: { Quickshell.execDetached(["xdg-open", "http://127.0.0.1:" + (root.info.port || 8888)]); root.close() }
        }
        Button {
          bordered: true
          iconText: "󰧭"
          text: strings.t("action.openLog")
          onClicked: {
            Quickshell.execDetached(["xdg-terminal-exec", "--app-id=org.omarchy.llm-log", "--", "tail", "-n", "200", "-F",
                                     Quickshell.env("HOME") + "/ai/server.log"])
            root.close()
          }
        }
      }

      // model: the downloaded ones (Get more models adds to them)
      Column {
        width: parent.width
        spacing: Style.space(6)
        visible: (root.info.models || []).length > 0
        Section { text: strings.t("model").toUpperCase() }
        Repeater {
          model: root.info.models || []
          Item {
            width: column.width
            height: modelRow.implicitHeight
            Row {
              id: modelRow
              spacing: Style.space(8)
              Rectangle {
                anchors.verticalCenter: parent.verticalCenter
                width: Style.space(7); height: width; radius: width / 2
                color: modelData.id === root.modelId ? Commons.Color.accent : "transparent"
                border.color: modelData.id === root.modelId ? Commons.Color.accent : Commons.Color.muted
                border.width: 1
              }
              Label { text: modelData.name }
              Dim {
                anchors.verticalCenter: parent.verticalCenter
                visible: !modelData.fits
                text: strings.t("model.tooBig")
              }
            }
            MouseArea {
              anchors.fill: parent
              enabled: root.pending === "" && !root.info.modelLocked && (root.info.models || []).length > 1
              cursorShape: enabled ? Qt.PointingHandCursor : Qt.ArrowCursor
              onClicked: root.pickModel(modelData.id)
            }
          }
        }
        Dim {
          width: parent.width
          wrapMode: Text.Wrap
          visible: !!root.info.modelLocked
          text: strings.t("model.locked")
        }
        Button {
          bordered: true
          iconText: "󰇚"
          text: strings.t("model.more")
          // The installer lists what fits, downloads the one picked and makes it the model to run.
          onClicked: {
            Quickshell.execDetached(["xdg-terminal-exec", "--app-id=org.omarchy.llm-models", "--", "bash", "-c",
                                     '"$0"; read -rp "Press Enter to close"', root.tool.replace("tools/llmctl.py", "install.sh")])
            root.close()
          }
        }
      }

      // where it runs
      Column {
        width: parent.width
        spacing: Style.space(6)
        Section { text: strings.t("gpus").toUpperCase() }
        ButtonGroup {
          value: root.mode
          enabled: root.pending === ""
          // The choices come from the machine: "all" only with two or more discrete GPUs,
          // one per GPU, and "cpu" always.
          options: (root.info.modes || []).map(function(m) {
            return { value: m.id,
                     label: m.id === "all" ? strings.t("mode.all") : m.id === "cpu" ? strings.t("mode.cpu") : m.name }
          })
          onChanged: function(v) { root.pickMode(v) }
        }
        // The picked model on the picked hardware: too big, or an iGPU that will hand it to the CPU.
        Dim {
          width: parent.width
          wrapMode: Text.Wrap
          visible: !!root.modeInfo && (!root.modeInfo.fits || !!root.modeInfo.cpuFallback)
          color: root.modeInfo && !root.modeInfo.fits ? Commons.Color.urgent : Commons.Color.popups.text
          opacity: 1
          text: !root.modeInfo ? "" : strings.t(root.modeInfo.cpuFallback ? "mode.cpuFallback" : "mode.tooBig")
        }
        Row {
          visible: root.needsRestart
          spacing: Style.space(8)
          Button {
            bordered: true
            iconText: "󰑓"
            text: strings.t("action.restart")
            enabled: root.pending === ""
            onClicked: root.restart()
          }
        }
        Repeater {
          model: root.info.gpus || []
          Row {
            width: column.width
            spacing: Style.space(8)
            Rectangle {
              anchors.verticalCenter: parent.verticalCenter
              width: Style.space(7); height: width; radius: width / 2
              color: modelData.inUse ? Commons.Color.accent : "transparent"
              border.color: modelData.inUse ? Commons.Color.accent : Commons.Color.muted
              border.width: 1
            }
            Label { width: Style.space(90); text: modelData.name }
            Dim {
              anchors.verticalCenter: parent.verticalCenter
              width: Style.space(70)
              text: modelData.watts !== null ? strings.t("power.value").arg(Math.round(modelData.watts)) : "—"
            }
            Dim {
              anchors.verticalCenter: parent.verticalCenter
              text: modelData.vramTotalMiB
                ? strings.t("vram").arg(Commons.I18n.formatNumber(modelData.vramUsedMiB / 1024, 1))
                                   .arg(Commons.I18n.formatNumber(modelData.vramTotalMiB / 1024, 0))
                : ""
            }
          }
        }
      }

      // context: how much the model can read at once. The slider's top follows the memory that
      // is free right now; it turns red when the pick reaches what this machine can hold.
      Column {
        width: parent.width
        spacing: Style.space(6)
        visible: root.ctxSteps.length > 1
        Section { text: strings.t("context").toUpperCase() }
        Row {
          spacing: Style.space(8)
          Label {
            text: strings.t("context.value").arg(root.tokens(root.ctxValue))
            font.bold: true
            color: root.ctxAtLimit ? Commons.Color.urgent : Commons.Color.popups.text
          }
          Dim {
            anchors.verticalCenter: parent.verticalCenter
            text: strings.t("context.cache").arg(Commons.I18n.formatNumber(root.ctxValue * (root.ctxInfo ? root.ctxInfo.kibPerToken : 0) / 1048576, 1))
                  + (root.ctxInfo && root.ctxInfo.availMiB && !root.ctxUnsure ? "  /  " + strings.t("context.free").arg(Commons.I18n.formatNumber(root.ctxInfo.availMiB / 1024, 1)) : "")
          }
        }
        PanelSlider {
          id: ctxSlider
          bar: root.bar
          width: parent.width
          integer: true
          minimum: 0
          maximum: Math.max(1, root.ctxSteps.length - 1)
          step: 1
          tickCount: root.ctxSteps.length
          value: root.ctxIndex
          enabled: root.pending === "" && !(root.ctxInfo && root.ctxInfo.locked)
          opacity: enabled ? 1 : 0.5
          fillColor: root.ctxAtLimit ? Commons.Color.urgent : Commons.Color.accent
          knobColor: root.ctxAtLimit ? Commons.Color.urgent : Commons.Color.accent
          // The slider can't go past what fits; the pick stops at the limit.
          onMoved: function(v) { if (v > root.ctxLimitIndex) liveValue = root.ctxLimitIndex }
          onReleased: function(v) { root.pickCtx(root.ctxSteps[Math.min(Math.round(v), root.ctxLimitIndex)]) }
        }
        Row {
          width: parent.width
          Dim { width: parent.width / 2; text: root.ctxSteps.length ? root.tokens(root.ctxSteps[0]) : "" }
          Dim {
            width: parent.width / 2
            horizontalAlignment: Text.AlignRight
            text: root.ctxSteps.length ? root.tokens(root.ctxSteps[root.ctxSteps.length - 1]) : ""
          }
        }
        Dim {
          width: parent.width
          wrapMode: Text.Wrap
          visible: root.ctxAtLimit
          color: Commons.Color.urgent
          opacity: 1
          text: strings.t(root.ctxInfo && root.ctxValue > root.ctxInfo.limit ? "context.over" : "context.limit")
                  .arg(root.ctxInfo ? root.tokens(root.ctxInfo.limit) : "")
        }
        Dim {
          width: parent.width
          wrapMode: Text.Wrap
          // When memory is what stops the knob, say where.
          text: {
            var c = root.ctxInfo
            if (!c) return ""
            if (c.locked) return strings.t("context.locked")
            if (root.ctxUnsure) return strings.t("context.applies")
            if (c.memoryBound && c.estimate) return strings.t("context.estimateFits").arg(root.tokens(c.limit))
            if (c.memoryBound && !root.ctxAtLimit) return strings.t("context.hintFits").arg(root.tokens(c.limit))
            return strings.t(c.estimate ? "context.estimate" : "context.hint")
          }
        }
        Button {
          bordered: true
          visible: !!root.ctxInfo && !!root.ctxInfo.chosen && !root.ctxInfo.locked
          iconText: "󰁪"
          text: strings.t("context.auto")
          enabled: root.pending === ""
          onClicked: { root.chosenCtx = 0; root.act(["ctx", "auto"]) }
        }
      }

      // electricity
      Column {
        width: parent.width
        spacing: Style.space(6)
        Section { text: strings.t("energy").toUpperCase() }

        Row {
          visible: root.running && root.info.watts !== undefined && root.info.watts !== null
          spacing: Style.space(8)
          Label {
            text: strings.t("power.value").arg(Math.round(root.info.watts || 0))
            font.pixelSize: Style.font.title
            font.bold: true
          }
          Dim {
            anchors.baseline: parent.children[0].baseline
            text: strings.t("energy.perHour").arg(root.money(root.info.watts || 0))
          }
        }

        Column {
          width: parent.width
          spacing: Style.space(3)
          Repeater {
            model: [
              { key: root.running ? "energy.session" : "energy.lastSession",
                wh: root.running ? root.energy.sessionWh : root.energy.lastSessionWh },
              { key: "energy.today", wh: root.energy.todayWh },
              { key: "energy.month", wh: root.energy.monthWh },
              { key: "energy.total", wh: root.energy.totalWh }
            ]
            Row {
              width: column.width
              Label { width: parent.width * 0.45; text: strings.t(modelData.key) }
              Dim {
                width: parent.width * 0.3
                anchors.verticalCenter: parent.verticalCenter
                text: root.kwh(modelData.wh)
              }
              Label {
                width: parent.width * 0.25
                horizontalAlignment: Text.AlignRight
                text: root.money(modelData.wh)
                font.bold: true
              }
            }
          }
        }

        // last 7 days
        Dim { text: strings.t("energy.week"); topPadding: Style.space(4) }
        Row {
          id: week
          width: parent.width
          height: Style.space(56)
          spacing: Style.space(6)
          readonly property var days: root.energy.week || []
          readonly property real peak: Math.max.apply(null, days.map(function(d) { return d.wh }).concat([1]))
          Repeater {
            model: week.days
            Column {
              width: (week.width - week.spacing * 6) / 7
              anchors.bottom: parent.bottom
              spacing: Style.space(2)
              Rectangle {
                width: parent.width
                height: Math.max(2, (week.height - Style.space(16)) * modelData.wh / week.peak)
                radius: Style.space(2)
                color: index === 6 ? Commons.Color.accent : Commons.Color.muted
                opacity: modelData.wh > 0 ? 1 : 0.3
                MouseArea {
                  id: barHover
                  anchors.fill: parent
                  hoverEnabled: true
                }
                PanelToolTip {
                  visible: barHover.containsMouse
                  text: modelData.date + " · " + root.kwh(modelData.wh) + " · " + root.money(modelData.wh)
                }
              }
              Dim {
                width: parent.width
                horizontalAlignment: Text.AlignHCenter
                text: Qt.locale(Commons.I18n.formatLocale).dayName(new Date(modelData.date + "T12:00:00").getDay(), Locale.NarrowFormat)
              }
            }
          }
        }

        Dim {
          width: parent.width
          wrapMode: Text.Wrap
          text: strings.t(root.info.powerEstimated ? "energy.note.estimated" : "energy.note")
                  .arg(root.extraWatts).arg(root.currency + Commons.I18n.formatNumber(root.unitPrice, 4))
        }
      }
    }
  }
}
