# omarchy-fan

An [Omarchy](https://omarchy.org/) shell bar plugin showing live laptop fan speed in the bar with a themed popup card for CPU, GPU, NPU, SSD, Wi-Fi, battery, and embedded controller (EC) thermals.

![Bar indicator](assets/bar-spinning.png)

![Popup card](assets/popup.png)

## Features

- **Minimal bar indicator:** shows a subtle dimmed fan icon (`󰈐`) at `0 RPM` (or hides completely with `hideWhenIdle`), expands to show live RPM when spinning, and highlights in your theme's urgent color at high speeds.
- **Zero idle subprocess overhead:** while the popup is closed, no background helper runs — only a lightweight in-process `FileView` read of `fan1_input` every 3 seconds (paused automatically when locked, fullscreen, or bar-hidden).
- **Live telemetry popup (runs only while open):**
  - **Fan:** live RPM and animated speed bar (auto-discovers any readable `hwmon*/fan1_input`; degrades cleanly to passive thermals mode on fanless machines).
  - **Processors:** CPU (`/proc/stat`), GPU (AMD `gpu_busy_percent` or DRM `fdinfo` across Qualcomm `msm`, Intel `i915`/`xe`, `amdgpu`, `panthor`/`panfrost`, `asahi`), and optional NPU (auto-hides on machines without an NPU; supports Qualcomm Hexagon via `hexstat` on `PATH` or `OMARCHY_FAN_HEXSTAT`).
  - **System:** NVMe/SATA/MMC SSD throughput + temperature, Wi-Fi throughput + temperature, and battery power draw/charge wattage + temperature.
  - **EC Thermals:** board thermistors exposed by your EC `hwmon` driver (with friendly `Board SoC / RAM / VRM / Chassis` labels on `hp_omnibook_ec` and native kernel labels everywhere else).
- **Native Omarchy look & i18n:** follows your active Omarchy theme colors, fonts, spacing, corner radius, motion preferences, and locale number formatting live.

## Install

```bash
omarchy plugin add https://github.com/CyberZenSec/omarchy-fan.git --before omarchy.power --yes
```

Or install into the default `right` bar section:

```bash
omarchy plugin add https://github.com/CyberZenSec/omarchy-fan.git --enable
```

## Configuration

All options can be customized per-widget via `omarchy bar set`:

| Option | Default | Description |
| --- | --- | --- |
| `hideWhenIdle` | `false` | Hide the bar icon completely when fan speed is `0 RPM` |
| `requireFan` | `false` | Hide the widget on systems without a `fan1_input` sensor |
| `maxRpm` | `5000` | Full-scale RPM for the speed bar in the popup |
| `warnRpm` | `3000` | Warning tint threshold in the popup |
| `highRpm` | `4000` | Urgent tint threshold in the bar and popup |

Examples:

```bash
omarchy bar set cyberzensec.fan hideWhenIdle true --json
omarchy bar set cyberzensec.fan maxRpm 6000 --json
omarchy bar move cyberzensec.fan --before omarchy.audio
```

## Update / Remove

```bash
omarchy plugin update cyberzensec.fan
omarchy plugin remove cyberzensec.fan
```

## License

MIT
