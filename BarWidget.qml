import QtQuick
import Quickshell.Io
import qs.Commons
import qs.Commons as Commons
import qs.Ui

BarWidget {
  id: root
  moduleName: "cyberzensec.fan"

  // Live sensor state (also settable via `omarchy agent look plugin --set`).
  property bool autoRefresh: true
  property bool sensorFound: false
  property string hwmonPath: ""
  property string adapterName: ""
  property bool adapterIsEc: true
  property string cpuTempPath: ""
  property int rpm: 0
  property var fanMeta: []       // [{ path, label, num, is_gpu, adapter_fans }]
  property var fanValues: ({})   // { idx: rpmNumber }
  property var fanEverSpun: ({}) // { idx: true }
  property var tempMeta: []      // [{ path, label, kind }]
  property var tempValues: ({})  // { idx: celsiusNumber }
  property bool popupOpen: false

  // Processor & system telemetry (streamed by telemetry.py only while popup is open).
  property real cpuPct: -1
  property real cpuTempC: -999
  property real gpuPct: -1
  property real gpuTempC: -999
  property real npuPct: -1
  property real npuTempC: -999
  property real ssdTempC: -999
  property real ssdBps: -1
  property real ethTempC: -999
  property real ethBps: -1
  property bool ethUp: false
  property real wifiTempC: -999
  property real wifiBps: -1
  property bool wifiUp: true
  property real batTempC: -999
  property real batPowerW: -999

  readonly property bool hideWhenIdle: root.setting("hideWhenIdle", false) === true
  readonly property bool requireFan: root.setting("requireFan", false) === true
  readonly property bool showAllInBar: root.setting("showAllInBar", false) === true
  readonly property int maxRpm: Math.max(1000, Number(root.setting("maxRpm", 5000)) || 5000)
  readonly property int warnRpm: Math.max(500, Number(root.setting("warnRpm", 3000)) || 3000)
  readonly property int highRpm: Math.max(warnRpm, Number(root.setting("highRpm", 4000)) || 4000)

  readonly property bool spinning: sensorFound && rpm > 0
  readonly property bool highSpeed: sensorFound && rpm >= highRpm
  readonly property bool warnSpeed: sensorFound && rpm >= warnRpm && rpm < highRpm
  readonly property real speedRatio: sensorFound ? Math.max(0, Math.min(1, rpm / maxRpm)) : 0

  readonly property var visibleFans: {
    var out = []
    for (var i = 0; i < fanMeta.length; i++) {
      var f = fanMeta[i]
      if (!f) continue
      var v = fanValues[i]
      var hasVal = typeof v === "number" && isFinite(v)
      var r = hasVal ? Math.round(v) : 0
      var spun = !!fanEverSpun[i] || r > 0
      var adapterFans = Number(f.adapter_fans) || 1
      var isSuperio = f.is_superio === true
      var hasLabel = sanitizeText(f.label, "") !== ""
      // Always show every fan on non-SuperIO controllers (laptop ECs, Apple SMC,
      // AIO hubs, GPUs). On multi-header SuperIO motherboard chips, hide
      // unconnected unlabeled 0-RPM headers until they spin up.
      if (!isSuperio || adapterFans <= 2 || hasLabel || spun) {
        out.push({
          index: i,
          meta: f,
          rpm: r,
          hasVal: hasVal
        })
      }
    }
    return out
  }
  readonly property bool showFanList: sensorFound && visibleFans.length > 1

  readonly property bool hasNpu: npuPct >= 0 || npuTempC > -100
  readonly property bool hasGpu: gpuPct >= 0 || gpuTempC > -100
  readonly property bool showEthRow: ethUp
  readonly property bool showWifiRow: (wifiTempC > -100 || wifiBps >= 0) && (wifiUp || !ethUp)
  readonly property bool hasSystemSensors: ssdTempC > -100 || ssdBps >= 0 || showEthRow || showWifiRow || batTempC > -100 || batPowerW > -900

  readonly property string telemetryScript: {
    var url = String(Qt.resolvedUrl("telemetry.py"))
    return url.indexOf("file://") === 0 ? url.slice(7) : url
  }

  readonly property real maxTempC: {
    var best = -999
    if (cpuTempC > -100 && cpuTempC > best) best = cpuTempC
    if (gpuTempC > -100 && gpuTempC > best) best = gpuTempC
    if (npuTempC > -100 && npuTempC > best) best = npuTempC
    for (var i = 0; i < tempMeta.length; i++) {
      var v = tempValues[i]
      if (typeof v === "number" && isFinite(v) && v > best) best = v
    }
    return best
  }

  readonly property string barLabel: {
    if (!root.spinning || root.vertical) return "\u{F0210}"
    if (root.showAllInBar && root.showFanList) {
      var speeds = []
      for (var i = 0; i < root.visibleFans.length && speeds.length < 3; i++) {
        var vf = root.visibleFans[i]
        if (vf && vf.hasVal && vf.rpm > 0) {
          speeds.push(Commons.I18n.formatNumber(vf.rpm))
        }
      }
      if (speeds.length > 1) return "\u{F0210} " + speeds.join(" · ")
    }
    return "\u{F0210} " + Commons.I18n.formatNumber(root.rpm)
  }

  readonly property string tipText: {
    var hasTemp = root.maxTempC > -100
    if (!root.sensorFound) {
      return hasTemp
        ? strings.t("tooltip.passiveWithMax").arg(Commons.I18n.formatNumber(root.maxTempC, 1))
        : strings.t("tooltip.passive")
    }
    if (root.showFanList) {
      var parts = []
      for (var i = 0; i < root.visibleFans.length && i < 4; i++) {
        var vf = root.visibleFans[i]
        if (!vf) continue
        var name = root.fanDisplayName(vf.meta)
        var val = !vf.hasVal ? "—"
          : (vf.rpm > 0 ? strings.t("rpm").arg(Commons.I18n.formatNumber(vf.rpm)) : strings.t("silent"))
        parts.push(name + " " + val)
      }
      var listStr = parts.join(" · ")
      return hasTemp
        ? strings.t("tooltip.multiWithMax").arg(listStr).arg(Commons.I18n.formatNumber(root.maxTempC, 1))
        : strings.t("tooltip.multi").arg(listStr)
    }
    if (root.spinning) {
      if (hasTemp) {
        return strings.t("tooltip.runningWithMax")
          .arg(Commons.I18n.formatNumber(root.rpm))
          .arg(Commons.I18n.formatNumber(root.maxTempC, 1))
      }
      return strings.t("tooltip.running").arg(Commons.I18n.formatNumber(root.rpm))
    }
    if (hasTemp) {
      return strings.t("tooltip.idleWithMax").arg(Commons.I18n.formatNumber(root.maxTempC, 1))
    }
    return strings.t("tooltip.idle")
  }

  visible: (!requireFan || sensorFound) && (!hideWhenIdle || spinning || popupOpen)
  implicitWidth: visible ? button.implicitWidth : 0
  implicitHeight: visible ? button.implicitHeight : 0

  function close() {
    popupOpen = false
  }

  function sanitizeText(raw, fallback) {
    var cleaned = String(raw || "").replace(/[\r\n\t<>]+/g, " ").replace(/\s+/g, " ").trim()
    if (!cleaned) return fallback || ""
    return cleaned.length > 40 ? cleaned.slice(0, 40) : cleaned
  }

  function parseRpm(raw) {
    var n = parseInt(String(raw || "").trim(), 10)
    if (!isFinite(n) || n < 0 || n > 25000) return 0
    return n
  }

  function parseMilliC(raw) {
    var n = parseInt(String(raw || "").trim(), 10)
    if (!isFinite(n) || n < -40000 || n > 150000) return null
    return n / 1000.0
  }

  function safeBound(val, lo, hi, fallback) {
    if (val === null || val === undefined) return fallback
    var n = Number(val)
    if (!isFinite(n) || n < lo || n > hi) return fallback
    return n
  }

  function formatRate(bps) {
    if (bps < 0) return "—"
    if (bps >= 1000000000) return strings.t("rate.gb").arg(Commons.I18n.formatNumber(bps / 1000000000, 1))
    if (bps >= 1000000) return strings.t("rate.mb").arg(Commons.I18n.formatNumber(bps / 1000000, 1))
    return strings.t("rate.kb").arg(Commons.I18n.formatNumber(Math.round(bps / 1000), 0))
  }

  function fanDisplayName(meta) {
    if (!meta) return ""
    var lbl = sanitizeText(meta.label, "")
    if (lbl) return lbl
    var num = Number(meta.num) || 1
    var multiAdapters = meta.multi_adapters === true
    var adapterIdx = Number(meta.adapter_index) || 1
    var adapterFans = Number(meta.adapter_fans) || 1
    if (meta.is_gpu) {
      if (multiAdapters) {
        return adapterFans > 1
          ? strings.t("fan.gpuAdapterNum")
              .arg(Commons.I18n.formatNumber(adapterIdx))
              .arg(Commons.I18n.formatNumber(num))
          : strings.t("fan.gpuAdapter").arg(Commons.I18n.formatNumber(adapterIdx))
      }
      return adapterFans > 1
        ? strings.t("fan.gpuNum").arg(Commons.I18n.formatNumber(num))
        : strings.t("fan.gpu")
    }
    if (multiAdapters) {
      var adapterName = sanitizeText(meta.adapter, "")
      if (adapterName) {
        return adapterFans > 1
          ? strings.t("fan.adapterNum").arg(adapterName).arg(Commons.I18n.formatNumber(num))
          : strings.t("fan.adapter").arg(adapterName)
      }
    }
    return strings.t("fan.num").arg(Commons.I18n.formatNumber(num))
  }

  function recomputePeakRpm(valuesMap) {
    var peak = 0
    var found = false
    for (var i = 0; i < root.fanMeta.length; i++) {
      var v = valuesMap[i]
      if (typeof v === "number" && isFinite(v)) {
        found = true
        if (v > peak) peak = v
      }
    }
    if (found) root.rpm = Math.round(peak)
  }

  function recordFanRpm(idx, rpmVal) {
    var nextVals = {}
    for (var k in root.fanValues) nextVals[k] = root.fanValues[k]
    nextVals[idx] = rpmVal
    root.fanValues = nextVals

    if (rpmVal > 0 && !root.fanEverSpun[idx]) {
      var nextSpun = {}
      for (var s in root.fanEverSpun) nextSpun[s] = root.fanEverSpun[s]
      nextSpun[idx] = true
      root.fanEverSpun = nextSpun
    }
    recomputePeakRpm(nextVals)
  }

  function applyDiscoverOutput(raw) {
    if (!root.autoRefresh || !raw || raw.length > 32768) return
    try {
      var obj = JSON.parse(String(raw).trim())
      if (!obj || typeof obj !== "object") return

      var fans = []
      var initFanVals = {}
      var initSpun = {}
      if (Array.isArray(obj.fans)) {
        for (var i = 0; i < obj.fans.length && i < 12; i++) {
          var f = obj.fans[i]
          if (!f || typeof f !== "object" || !f.path) continue
          var idx = fans.length
          fans.push({
            path: String(f.path).trim(),
            label: sanitizeText(f.label, ""),
            num: safeBound(f.num, 1, 64, idx + 1),
            adapter: sanitizeText(f.adapter, ""),
            is_gpu: f.is_gpu === true,
            is_superio: f.is_superio === true,
            adapter_fans: safeBound(f.adapter_fans, 1, 64, 1),
            adapter_index: safeBound(f.adapter_index, 1, 64, 1),
            multi_adapters: f.multi_adapters === true
          })
          var r = safeBound(f.rpm, 0, 25000, -1)
          if (r >= 0) {
            initFanVals[idx] = Math.round(r)
            if (r > 0) initSpun[idx] = true
          }
        }
      }

      var temps = []
      if (Array.isArray(obj.temps)) {
        for (var j = 0; j < obj.temps.length && j < 8; j++) {
          var t = obj.temps[j]
          if (!t || typeof t !== "object" || !t.path) continue
          temps.push({
            path: String(t.path).trim(),
            label: sanitizeText(t.label, ""),
            kind: sanitizeText(t.kind, "ec")
          })
        }
      }

      root.hwmonPath = obj.hwmon_dir ? String(obj.hwmon_dir).trim() : ""
      root.adapterName = sanitizeText(obj.adapter_name, "")
      root.adapterIsEc = obj.adapter_is_ec !== false
      root.cpuTempPath = obj.cpu_temp_path ? String(obj.cpu_temp_path).trim() : ""
      root.fanMeta = fans
      root.fanValues = initFanVals
      root.fanEverSpun = initSpun
      root.tempMeta = temps
      root.sensorFound = fans.length > 0
      recomputePeakRpm(initFanVals)
      Qt.callLater(root.refreshAll)
    } catch (e) {
      // Ignore malformed discovery payload
    }
  }

  function applyTelemetryLine(line) {
    if (!root.autoRefresh || !line || line.length > 4096) return
    try {
      var obj = JSON.parse(line)
      if (!obj || typeof obj !== "object") return

      root.cpuPct = safeBound(obj.cpu_pct, 0, 100, -1)
      root.cpuTempC = safeBound(obj.cpu_temp, -40, 150, -999)
      root.gpuPct = safeBound(obj.gpu_pct, 0, 100, -1)
      root.gpuTempC = safeBound(obj.gpu_temp, -40, 150, -999)
      root.npuPct = safeBound(obj.npu_pct, 0, 100, -1)
      root.npuTempC = safeBound(obj.npu_temp, -40, 150, -999)
      root.ssdTempC = safeBound(obj.ssd_temp, -40, 150, -999)
      root.ssdBps = safeBound(obj.ssd_bps, 0, 100000000000, -1)
      root.ethTempC = safeBound(obj.eth_temp, -40, 150, -999)
      root.ethBps = safeBound(obj.eth_bps, 0, 100000000000, -1)
      root.ethUp = obj.eth_up === true
      root.wifiTempC = safeBound(obj.wifi_temp, -40, 150, -999)
      root.wifiBps = safeBound(obj.wifi_bps, 0, 100000000000, -1)
      root.wifiUp = obj.wifi_up !== false
      root.batTempC = safeBound(obj.bat_temp, -40, 150, -999)
      root.batPowerW = safeBound(obj.bat_power_w, -250, 250, -999)

      if (Array.isArray(obj.fan_rpms) && obj.fan_rpms.length > 0) {
        var nextFans = {}
        for (var fk in root.fanValues) nextFans[fk] = root.fanValues[fk]
        var nextSpun = null
        for (var fi = 0; fi < obj.fan_rpms.length && fi < 12; fi++) {
          var fr = safeBound(obj.fan_rpms[fi], 0, 25000, -1)
          if (fr >= 0) {
            var rounded = Math.round(fr)
            nextFans[fi] = rounded
            if (rounded > 0 && !root.fanEverSpun[fi]) {
              if (!nextSpun) {
                nextSpun = {}
                for (var sk in root.fanEverSpun) nextSpun[sk] = root.fanEverSpun[sk]
              }
              nextSpun[fi] = true
            }
          }
        }
        root.fanValues = nextFans
        if (nextSpun) root.fanEverSpun = nextSpun
      }

      if (obj.rpm !== null && obj.rpm !== undefined) {
        var r = safeBound(obj.rpm, 0, 25000, -1)
        if (r >= 0) root.rpm = Math.round(r)
      }

      if (Array.isArray(obj.ec_temps) && obj.ec_temps.length > 0) {
        var next = {}
        for (var k in root.tempValues) next[k] = root.tempValues[k]
        for (var i = 0; i < obj.ec_temps.length && i < 8; i++) {
          var tc = safeBound(obj.ec_temps[i], -40, 150, -999)
          if (tc > -100) next[i] = tc
        }
        root.tempValues = next
      }
    } catch (e) {
      // Ignore malformed lines
    }
  }

  function refreshFans() {
    if (!root.autoRefresh) return
    for (var i = 0; i < fanReaders.count; i++) {
      var reader = fanReaders.objectAt(i)
      if (reader) reader.reload()
    }
  }

  function refreshTemps() {
    if (!root.autoRefresh) return
    if (root.cpuTempPath !== "") cpuTempFile.reload()
    for (var i = 0; i < tempReaders.count; i++) {
      var reader = tempReaders.objectAt(i)
      if (reader) reader.reload()
    }
  }

  function refreshAll() {
    refreshFans()
    refreshTemps()
  }

  onPopupOpenChanged: {
    if (popupOpen) {
      refreshAll()
    } else if (root.autoRefresh) {
      // Drop popup-only processor temps so the idle bar tooltip doesn't stay
      // pinned to a stale peak after closing the card.
      root.gpuTempC = -999
      root.npuTempC = -999
      refreshAll()
    }
  }

  Component.onCompleted: {
    if (root.autoRefresh) discoverProc.running = true
  }

  Translations {
    id: strings
    directory: Qt.resolvedUrl("i18n")
  }

  // One-shot discovery at startup so hwmon numbering changes across reboots
  // are handled automatically with zero recurring subprocess spawns while idle.
  Process {
    id: discoverProc
    running: false
    command: ["python3", root.telemetryScript, "--discover"]
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: root.applyDiscoverOutput(text)
    }
  }

  // Runs ONLY while the popup card is open — streams CPU/GPU/NPU/SSD/network/
  // battery/fans/board telemetry once per second and exits cleanly on close.
  Process {
    id: telemetryProc
    running: root.popupOpen && root.autoRefresh
    command: root.hwmonPath !== ""
      ? ["python3", root.telemetryScript, root.hwmonPath]
      : ["python3", root.telemetryScript]
    stdout: SplitParser {
      onRead: function(line) { root.applyTelemetryLine(line) }
    }
  }

  FileView {
    id: cpuTempFile
    path: root.cpuTempPath
    printErrors: false
    onLoaded: {
      if (!root.autoRefresh || root.popupOpen) return
      var val = root.parseMilliC(cpuTempFile.text())
      if (val !== null) root.cpuTempC = val
    }
  }

  Instantiator {
    id: fanReaders
    model: root.fanMeta.length
    delegate: FileView {
      id: fanFile
      required property int index
      path: root.fanMeta[index] ? root.fanMeta[index].path : ""
      printErrors: false
      onLoaded: {
        if (!root.autoRefresh || root.popupOpen) return
        root.recordFanRpm(index, root.parseRpm(fanFile.text()))
      }
    }
  }

  Instantiator {
    id: tempReaders
    model: root.tempMeta.length
    delegate: FileView {
      id: tempFile
      required property int index
      path: root.tempMeta[index] ? root.tempMeta[index].path : ""
      printErrors: false
      onLoaded: {
        if (!root.autoRefresh || root.popupOpen) return
        var val = root.parseMilliC(tempFile.text())
        if (val !== null) {
          var next = {}
          for (var k in root.tempValues) next[k] = root.tempValues[k]
          next[index] = val
          root.tempValues = next
        }
      }
    }
  }

  // When the popup is closed, only read sysfs files via in-process FileView
  // (zero subprocess spawns). When open, telemetryProc drives updates every 1s.
  Timer {
    id: pollTimer
    interval: 3000
    repeat: true
    running: root.autoRefresh
      && !root.popupOpen
      && (root.fanMeta.length > 0 || root.cpuTempPath !== "" || root.tempMeta.length > 0)
      && root.visible
      && !root.underFullscreen
      && (!root.bar || (!root.bar.barHidden && !root.bar.sessionLocked))
    onTriggered: root.refreshAll()
  }

  WidgetButton {
    id: button
    anchors.fill: parent
    bar: root.bar
    text: root.barLabel
    tooltipText: root.popupOpen ? "" : root.tipText
    dimmed: !root.spinning && !root.popupOpen
    active: root.highSpeed
    activeColor: root.bar ? root.bar.urgent : Commons.Color.urgent
    onPressed: function(mouseButton) {
      if (mouseButton === Qt.RightButton) {
        root.refreshAll()
      } else {
        root.popupOpen = !root.popupOpen
      }
    }
  }

  PopupCard {
    id: popup
    anchorItem: root
    bar: root.bar
    owner: root
    open: root.popupOpen
    contentWidth: popup.fittedContentWidth(Style.space(288))
    contentHeight: popup.fittedContentHeight(column.implicitHeight)

    Column {
      id: column
      width: parent.width
      spacing: Style.spacing.lg

      // Header: Fan(s) / Thermals title on left, peak RPM / Silent / Passive on right
      Item {
        width: parent.width
        height: Math.max(headerLeft.implicitHeight, headerValue.implicitHeight)

        Row {
          id: headerLeft
          anchors.left: parent.left
          anchors.verticalCenter: parent.verticalCenter
          spacing: Style.spacing.md

          Text {
            textFormat: Text.PlainText
            anchors.verticalCenter: parent.verticalCenter
            text: "\u{F0210}"
            color: root.highSpeed ? Commons.Color.urgent
              : (root.spinning ? Commons.Color.accent : Util.alpha(Commons.Color.popups.text, 0.6))
            font.family: Style.font.family
            font.pixelSize: Style.font.icon
          }

          Text {
            textFormat: Text.PlainText
            anchors.verticalCenter: parent.verticalCenter
            text: !root.sensorFound ? strings.t("titleNoFan")
              : (root.showFanList ? strings.t("titlePlural") : strings.t("title"))
            color: Commons.Color.popups.text
            font.family: Style.font.family
            font.pixelSize: Style.font.subtitle
            font.bold: true
          }
        }

        Text {
          id: headerValue
          textFormat: Text.PlainText
          anchors.right: parent.right
          anchors.verticalCenter: parent.verticalCenter
          text: !root.sensorFound ? strings.t("noFan")
            : (root.spinning ? strings.t("rpm").arg(Commons.I18n.formatNumber(root.rpm)) : strings.t("silent"))
          color: root.highSpeed ? Commons.Color.urgent
            : (root.warnSpeed ? Commons.Color.warning
            : (root.spinning ? Commons.Color.accent : Util.alpha(Commons.Color.popups.text, 0.6)))
          font.family: Style.font.family
          font.pixelSize: Style.font.body
          font.bold: root.spinning
        }
      }

      // Single-fan speed meter bar (multi-fan systems show individual bars below)
      Rectangle {
        width: parent.width
        height: Style.space(4)
        radius: Math.min(height / 2, Style.cornerRadius)
        color: Util.alpha(Commons.Color.popups.text, 0.12)
        visible: root.sensorFound && !root.showFanList

        Rectangle {
          width: Math.round(parent.width * root.speedRatio)
          height: parent.height
          radius: parent.radius
          color: root.highSpeed ? Commons.Color.urgent
            : (root.warnSpeed ? Commons.Color.warning : Commons.Color.accent)

          Behavior on width {
            NumberAnimation {
              duration: Style.duration(180)
              easing.type: Easing.Bezier
              easing.bezierCurve: Style.easeOut
            }
          }
        }
      }

      // Individual fans list with per-fan animated speed bars (multi-fan systems)
      Column {
        id: fansCol
        width: parent.width
        spacing: Style.spacing.md
        visible: root.showFanList

        Repeater {
          model: root.visibleFans
          delegate: Column {
            required property var modelData
            readonly property int fanRpm: modelData.rpm
            readonly property bool fanSpinning: modelData.hasVal && fanRpm > 0
            readonly property bool fanHot: fanSpinning && fanRpm >= root.highRpm
            readonly property bool fanWarm: fanSpinning && fanRpm >= root.warnRpm && fanRpm < root.highRpm
            readonly property real fanRatio: fanSpinning ? Math.max(0, Math.min(1, fanRpm / root.maxRpm)) : 0

            width: fansCol.width
            spacing: Style.spacing.xs

            Item {
              width: parent.width
              height: Math.max(fanName.implicitHeight, fanSpeed.implicitHeight)

              Text {
                id: fanName
                textFormat: Text.PlainText
                anchors.left: parent.left
                anchors.right: fanSpeed.left
                anchors.rightMargin: Style.spacing.md
                anchors.verticalCenter: parent.verticalCenter
                elide: Text.ElideRight
                text: root.fanDisplayName(modelData.meta)
                color: Util.alpha(Commons.Color.popups.text, 0.88)
                font.family: Style.font.family
                font.pixelSize: Style.font.bodySmall
              }

              Text {
                id: fanSpeed
                textFormat: Text.PlainText
                anchors.right: parent.right
                anchors.verticalCenter: parent.verticalCenter
                text: !modelData.hasVal ? "—"
                  : (fanSpinning ? strings.t("rpm").arg(Commons.I18n.formatNumber(fanRpm)) : strings.t("silent"))
                color: fanHot ? Commons.Color.urgent
                  : (fanWarm ? Commons.Color.warning
                  : (fanSpinning ? Commons.Color.popups.text : Util.alpha(Commons.Color.popups.text, 0.5)))
                font.family: Style.font.family
                font.pixelSize: Style.font.bodySmall
                font.bold: fanHot || fanWarm
              }
            }

            Rectangle {
              width: parent.width
              height: Style.space(3)
              radius: Math.min(height / 2, Style.cornerRadius)
              color: Util.alpha(Commons.Color.popups.text, 0.1)

              Rectangle {
                width: Math.round(parent.width * fanRatio)
                height: parent.height
                radius: parent.radius
                color: fanHot ? Commons.Color.urgent
                  : (fanWarm ? Commons.Color.warning : Commons.Color.accent)

                Behavior on width {
                  NumberAnimation {
                    duration: Style.duration(180)
                    easing.type: Easing.Bezier
                    easing.bezierCurve: Style.easeOut
                  }
                }
              }
            }
          }
        }
      }

      // Divider
      Rectangle {
        width: parent.width
        height: Style.spacing.hairline
        color: Util.alpha(Commons.Color.popups.text, 0.14)
      }

      // Processors section: CPU, GPU, and optional NPU utilization % + temperature
      Column {
        id: processorsCol
        width: parent.width
        spacing: Style.spacing.md

        Text {
          textFormat: Text.PlainText
          text: strings.t("processors")
          color: Util.alpha(Commons.Color.popups.text, 0.6)
          font.family: Style.font.family
          font.pixelSize: Style.font.caption
          font.bold: true
        }

        Repeater {
          model: 3
          delegate: Column {
            required property int index
            readonly property string procName: index === 0 ? strings.t("cpu")
              : (index === 1 ? strings.t("gpu") : strings.t("npu"))
            readonly property real pctVal: index === 0 ? root.cpuPct
              : (index === 1 ? root.gpuPct : root.npuPct)
            readonly property real tempVal: index === 0 ? root.cpuTempC
              : (index === 1 ? root.gpuTempC : root.npuTempC)
            readonly property bool rowShown: index === 0
              || (index === 1 && root.hasGpu)
              || (index === 2 && root.hasNpu)
            readonly property bool hasPct: pctVal >= 0
            readonly property bool hasTemp: tempVal > -100
            readonly property real ratio: hasPct ? Math.max(0, Math.min(1, pctVal / 100.0)) : 0
            readonly property bool pctUrgent: hasPct && pctVal >= 90
            readonly property bool pctWarn: hasPct && pctVal >= 75 && pctVal < 90
            readonly property bool tempHot: hasTemp && tempVal >= 85
            readonly property bool tempWarm: hasTemp && tempVal >= 70 && tempVal < 85

            visible: rowShown
            width: processorsCol.width
            spacing: Style.spacing.xs

            Item {
              width: parent.width
              height: Math.max(procLabel.implicitHeight, procPct.implicitHeight, procTemp.implicitHeight)

              Text {
                id: procLabel
                textFormat: Text.PlainText
                anchors.left: parent.left
                anchors.verticalCenter: parent.verticalCenter
                text: procName
                color: Commons.Color.popups.text
                font.family: Style.font.family
                font.pixelSize: Style.font.bodySmall
                font.bold: true
              }

              Text {
                id: procPct
                textFormat: Text.PlainText
                anchors.right: procTemp.left
                anchors.rightMargin: Style.space(14)
                anchors.verticalCenter: parent.verticalCenter
                text: hasPct
                  ? strings.t("percent").arg(Commons.I18n.formatNumber(Math.round(pctVal), 0))
                  : "—"
                color: pctUrgent ? Commons.Color.urgent
                  : (pctWarn ? Commons.Color.warning : Util.alpha(Commons.Color.popups.text, 0.85))
                font.family: Style.font.family
                font.pixelSize: Style.font.bodySmall
                font.bold: pctUrgent || pctWarn
              }

              Text {
                id: procTemp
                textFormat: Text.PlainText
                anchors.right: parent.right
                anchors.verticalCenter: parent.verticalCenter
                width: Style.space(58)
                horizontalAlignment: Text.AlignRight
                text: hasTemp
                  ? strings.t("tempC").arg(Commons.I18n.formatNumber(tempVal, 1))
                  : "—"
                color: tempHot ? Commons.Color.urgent
                  : (tempWarm ? Commons.Color.warning : Commons.Color.popups.text)
                font.family: Style.font.family
                font.pixelSize: Style.font.bodySmall
                font.bold: tempHot || tempWarm
              }
            }

            Rectangle {
              width: parent.width
              height: Style.space(3)
              radius: Math.min(height / 2, Style.cornerRadius)
              color: Util.alpha(Commons.Color.popups.text, 0.1)

              Rectangle {
                width: Math.round(parent.width * ratio)
                height: parent.height
                radius: parent.radius
                color: pctUrgent ? Commons.Color.urgent
                  : (pctWarn ? Commons.Color.warning : Commons.Color.accent)

                Behavior on width {
                  NumberAnimation {
                    duration: Style.duration(180)
                    easing.type: Easing.Bezier
                    easing.bezierCurve: Style.easeOut
                  }
                }
              }
            }
          }
        }
      }

      // Divider
      Rectangle {
        width: parent.width
        height: Style.spacing.hairline
        color: Util.alpha(Commons.Color.popups.text, 0.14)
        visible: root.hasSystemSensors
      }

      // System sensors: SSD, Ethernet, Wi-Fi, Battery
      Column {
        id: systemCol
        width: parent.width
        spacing: Style.spacing.sm
        visible: root.hasSystemSensors

        Text {
          textFormat: Text.PlainText
          text: strings.t("system")
          color: Util.alpha(Commons.Color.popups.text, 0.6)
          font.family: Style.font.family
          font.pixelSize: Style.font.caption
          font.bold: true
        }

        // SSD
        Item {
          width: systemCol.width
          height: visible ? Math.max(ssdLabel.implicitHeight, ssdRate.implicitHeight, ssdTemp.implicitHeight) + Style.spacing.xxs : 0
          visible: root.ssdTempC > -100 || root.ssdBps >= 0
          readonly property bool hasTemp: root.ssdTempC > -100
          readonly property bool hasRate: root.ssdBps >= 0
          readonly property bool busy: root.ssdBps >= 50000000
          readonly property bool active: root.ssdBps >= 1000
          readonly property bool isHot: hasTemp && root.ssdTempC >= 75
          readonly property bool isWarm: hasTemp && root.ssdTempC >= 60 && root.ssdTempC < 75

          Text {
            id: ssdLabel
            textFormat: Text.PlainText
            anchors.left: parent.left
            anchors.verticalCenter: parent.verticalCenter
            text: strings.t("ssd")
            color: Util.alpha(Commons.Color.popups.text, 0.85)
            font.family: Style.font.family
            font.pixelSize: Style.font.bodySmall
          }

          Text {
            id: ssdRate
            textFormat: Text.PlainText
            visible: parent.hasRate
            anchors.right: ssdTemp.left
            anchors.rightMargin: Style.space(14)
            anchors.verticalCenter: parent.verticalCenter
            text: root.formatRate(root.ssdBps)
            color: parent.busy ? Commons.Color.accent
              : Util.alpha(Commons.Color.popups.text, parent.active ? 0.8 : 0.5)
            font.family: Style.font.family
            font.pixelSize: Style.font.bodySmall
          }

          Text {
            id: ssdTemp
            textFormat: Text.PlainText
            anchors.right: parent.right
            anchors.verticalCenter: parent.verticalCenter
            width: Style.space(58)
            horizontalAlignment: Text.AlignRight
            text: parent.hasTemp
              ? strings.t("tempC").arg(Commons.I18n.formatNumber(root.ssdTempC, 1))
              : "—"
            color: parent.isHot ? Commons.Color.urgent
              : (parent.isWarm ? Commons.Color.warning : Commons.Color.popups.text)
            font.family: Style.font.family
            font.pixelSize: Style.font.bodySmall
            font.bold: parent.isHot || parent.isWarm
          }
        }

        // Wired Ethernet (shown when a physical wired NIC link is up)
        Item {
          width: systemCol.width
          height: visible ? Math.max(ethLabel.implicitHeight, ethRate.implicitHeight, ethTemp.implicitHeight) + Style.spacing.xxs : 0
          visible: root.showEthRow
          readonly property bool hasTemp: root.ethTempC > -100
          readonly property bool hasRate: root.ethBps >= 0
          readonly property bool busy: root.ethBps >= 5000000
          readonly property bool active: root.ethBps >= 1000
          readonly property bool isHot: hasTemp && root.ethTempC >= 85
          readonly property bool isWarm: hasTemp && root.ethTempC >= 70 && root.ethTempC < 85

          Text {
            id: ethLabel
            textFormat: Text.PlainText
            anchors.left: parent.left
            anchors.verticalCenter: parent.verticalCenter
            text: strings.t("ethernet")
            color: Util.alpha(Commons.Color.popups.text, 0.85)
            font.family: Style.font.family
            font.pixelSize: Style.font.bodySmall
          }

          Text {
            id: ethRate
            textFormat: Text.PlainText
            visible: parent.hasRate
            anchors.right: ethTemp.left
            anchors.rightMargin: Style.space(14)
            anchors.verticalCenter: parent.verticalCenter
            text: root.formatRate(root.ethBps)
            color: parent.busy ? Commons.Color.accent
              : Util.alpha(Commons.Color.popups.text, parent.active ? 0.8 : 0.5)
            font.family: Style.font.family
            font.pixelSize: Style.font.bodySmall
          }

          Text {
            id: ethTemp
            textFormat: Text.PlainText
            anchors.right: parent.right
            anchors.verticalCenter: parent.verticalCenter
            width: Style.space(58)
            horizontalAlignment: Text.AlignRight
            text: parent.hasTemp
              ? strings.t("tempC").arg(Commons.I18n.formatNumber(root.ethTempC, 1))
              : "—"
            color: parent.isHot ? Commons.Color.urgent
              : (parent.isWarm ? Commons.Color.warning : Commons.Color.popups.text)
            font.family: Style.font.family
            font.pixelSize: Style.font.bodySmall
            font.bold: parent.isHot || parent.isWarm
          }
        }

        // Wi-Fi (hidden when inactive and wired Ethernet is up)
        Item {
          width: systemCol.width
          height: visible ? Math.max(wifiLabel.implicitHeight, wifiRate.implicitHeight, wifiTemp.implicitHeight) + Style.spacing.xxs : 0
          visible: root.showWifiRow
          readonly property bool hasTemp: root.wifiTempC > -100
          readonly property bool hasRate: root.wifiBps >= 0
          readonly property bool busy: root.wifiUp && root.wifiBps >= 5000000
          readonly property bool active: root.wifiUp && root.wifiBps >= 1000
          readonly property bool isHot: hasTemp && root.wifiTempC >= 85
          readonly property bool isWarm: hasTemp && root.wifiTempC >= 70 && root.wifiTempC < 85

          Text {
            id: wifiLabel
            textFormat: Text.PlainText
            anchors.left: parent.left
            anchors.verticalCenter: parent.verticalCenter
            text: strings.t("wifi")
            color: Util.alpha(Commons.Color.popups.text, 0.85)
            font.family: Style.font.family
            font.pixelSize: Style.font.bodySmall
          }

          Text {
            id: wifiRate
            textFormat: Text.PlainText
            visible: parent.hasRate || !root.wifiUp
            anchors.right: wifiTemp.left
            anchors.rightMargin: Style.space(14)
            anchors.verticalCenter: parent.verticalCenter
            text: root.wifiUp ? root.formatRate(root.wifiBps) : strings.t("wifi.off")
            color: parent.busy ? Commons.Color.accent
              : Util.alpha(Commons.Color.popups.text, parent.active ? 0.8 : 0.5)
            font.family: Style.font.family
            font.pixelSize: Style.font.bodySmall
          }

          Text {
            id: wifiTemp
            textFormat: Text.PlainText
            anchors.right: parent.right
            anchors.verticalCenter: parent.verticalCenter
            width: Style.space(58)
            horizontalAlignment: Text.AlignRight
            text: parent.hasTemp
              ? strings.t("tempC").arg(Commons.I18n.formatNumber(root.wifiTempC, 1))
              : "—"
            color: parent.isHot ? Commons.Color.urgent
              : (parent.isWarm ? Commons.Color.warning : Commons.Color.popups.text)
            font.family: Style.font.family
            font.pixelSize: Style.font.bodySmall
            font.bold: parent.isHot || parent.isWarm
          }
        }

        // Battery (live power + temperature)
        Item {
          width: systemCol.width
          height: visible ? Math.max(batLabel.implicitHeight, batPower.implicitHeight, batTemp.implicitHeight) + Style.spacing.xxs : 0
          visible: root.batTempC > -100 || root.batPowerW > -900
          readonly property bool hasTemp: root.batTempC > -100
          readonly property bool hasPower: root.batPowerW > -900
          readonly property bool isHot: hasTemp && root.batTempC >= 48
          readonly property bool isWarm: hasTemp && root.batTempC >= 40 && root.batTempC < 48
          readonly property string powerSign: root.batPowerW > 0.05 ? "+" : ""

          Text {
            id: batLabel
            textFormat: Text.PlainText
            anchors.left: parent.left
            anchors.verticalCenter: parent.verticalCenter
            text: strings.t("battery")
            color: Util.alpha(Commons.Color.popups.text, 0.85)
            font.family: Style.font.family
            font.pixelSize: Style.font.bodySmall
          }

          Text {
            id: batPower
            textFormat: Text.PlainText
            visible: parent.hasPower
            anchors.right: batTemp.left
            anchors.rightMargin: Style.space(14)
            anchors.verticalCenter: parent.verticalCenter
            text: strings.t("watts").arg(parent.powerSign + Commons.I18n.formatNumber(root.batPowerW, 1))
            color: root.batPowerW > 0.05 ? Commons.Color.accent : Util.alpha(Commons.Color.popups.text, 0.7)
            font.family: Style.font.family
            font.pixelSize: Style.font.bodySmall
          }

          Text {
            id: batTemp
            textFormat: Text.PlainText
            anchors.right: parent.right
            anchors.verticalCenter: parent.verticalCenter
            width: Style.space(58)
            horizontalAlignment: Text.AlignRight
            text: parent.hasTemp
              ? strings.t("tempC").arg(Commons.I18n.formatNumber(root.batTempC, 1))
              : "—"
            color: parent.isHot ? Commons.Color.urgent
              : (parent.isWarm ? Commons.Color.warning : Commons.Color.popups.text)
            font.family: Style.font.family
            font.pixelSize: Style.font.bodySmall
            font.bold: parent.isHot || parent.isWarm
          }
        }
      }

      // Divider
      Rectangle {
        width: parent.width
        height: Style.spacing.hairline
        color: Util.alpha(Commons.Color.popups.text, 0.14)
        visible: root.tempMeta.length > 0
      }

      // EC / Board Thermals section
      Column {
        id: thermalsCol
        width: parent.width
        spacing: Style.spacing.sm
        visible: root.tempMeta.length > 0

        Text {
          textFormat: Text.PlainText
          text: root.adapterIsEc ? strings.t("thermals") : strings.t("thermals.board")
          color: Util.alpha(Commons.Color.popups.text, 0.6)
          font.family: Style.font.family
          font.pixelSize: Style.font.caption
          font.bold: true
        }

        Repeater {
          model: root.tempMeta.length
          delegate: Item {
            required property int index
            readonly property var entry: root.tempMeta[index]
            readonly property var tempVal: root.tempValues[index]
            readonly property bool hasVal: typeof tempVal === "number" && isFinite(tempVal)
            readonly property string kind: entry && entry.kind ? String(entry.kind) : "ec"
            readonly property bool isHpEc: root.adapterName === "hp_omnibook_ec" && kind === "ec" && index >= 0 && index < 4
            readonly property real warnThresh: isHpEc && index === 3 ? 45 : (kind === "ram" ? 55 : 65)
            readonly property real hotThresh: isHpEc && index === 3 ? 55 : (kind === "ram" ? 70 : 80)
            readonly property bool isHot: hasVal && tempVal >= hotThresh
            readonly property bool isWarm: hasVal && tempVal >= warnThresh && tempVal < hotThresh

            width: thermalsCol.width
            height: Math.max(sensorLabel.implicitHeight, sensorTemp.implicitHeight) + Style.spacing.xxs

            Text {
              id: sensorLabel
              textFormat: Text.PlainText
              anchors.left: parent.left
              anchors.right: sensorTemp.left
              anchors.rightMargin: Style.spacing.md
              anchors.verticalCenter: parent.verticalCenter
              elide: Text.ElideRight
              text: kind === "chipset" ? strings.t("board.chipset")
                : (kind === "ram" ? strings.t("board.ram")
                : (isHpEc ? strings.t("ec.hp." + index)
                : (entry && entry.label ? entry.label : strings.t("thermistor").arg(Commons.I18n.formatNumber(index + 1)))))
              color: Util.alpha(Commons.Color.popups.text, 0.85)
              font.family: Style.font.family
              font.pixelSize: Style.font.bodySmall
            }

            Text {
              id: sensorTemp
              textFormat: Text.PlainText
              anchors.right: parent.right
              anchors.verticalCenter: parent.verticalCenter
              text: hasVal
                ? strings.t("tempC").arg(Commons.I18n.formatNumber(tempVal, 1))
                : "—"
              color: isHot ? Commons.Color.urgent
                : (isWarm ? Commons.Color.warning : Commons.Color.popups.text)
              font.family: Style.font.family
              font.pixelSize: Style.font.bodySmall
              font.bold: isHot || isWarm
            }
          }
        }
      }

      // Subtle footer with hwmon driver name
      Text {
        textFormat: Text.PlainText
        visible: root.adapterName !== ""
        text: root.adapterName
        color: Util.alpha(Commons.Color.popups.text, 0.45)
        font.family: Style.font.family
        font.pixelSize: Style.font.caption
      }
    }
  }
}
