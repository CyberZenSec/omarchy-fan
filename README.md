# omarchy-fan

An [Omarchy](https://omarchy.org/) shell bar plugin showing live system fan speed in the bar with a themed popup card for CPU, GPU, NPU, SSD, network, battery, and board/EC thermals.

![Fan & Thermals preview](preview.png)

## Features

- **Minimal bar indicator:** shows a subtle dimmed fan icon (`󰈐`) at `0 RPM` (or hides completely with `hideWhenIdle`), expands to show live peak RPM when spinning, and highlights in your theme's urgent color at high speeds.
- **Zero idle subprocess overhead:** after a single startup discovery pass, no background helper runs while the popup is closed — only lightweight in-process `FileView` reads every 3 seconds (paused automatically when locked, fullscreen, or bar-hidden).
- **Live telemetry popup (runs only while open):**
  - **Fans:** auto-discovers all readable `hwmon*/fan*_input` channels across motherboard SuperIO/EC controllers (`nct6775`, `it87`, `hp_omnibook_ec`, `thinkpad`, `dell_smm`, `macsmc_hwmon`, `asus-nb-wmi`, `framework_laptop`, etc.) and discrete GPUs (`amdgpu`, `nouveau`, etc.), preferring motherboard/EC controllers over GPU adapters. Shows a single fan header on single-fan laptops, per-fan live RPM + animated speed bars (and per-fan hover tooltip) whenever multiple fans are present, keeps all EC/laptop/GPU fans visible even at `0 RPM` while filtering unconnected unlabeled SuperIO headers, and degrades cleanly to passive thermals mode on fanless machines.
  - **Processors:** CPU (`/proc/stat`), GPU (AMD `gpu_busy_percent` or DRM `fdinfo` across Qualcomm `msm`, Intel `i915`/`xe`, `amdgpu`, `panthor`/`panfrost`, `asahi`), and optional NPU (auto-hides on machines without an NPU; supports Qualcomm Hexagon via `hexstat` on `PATH` or `OMARCHY_FAN_HEXSTAT`).
  - **System:** combined NVMe/SATA/MMC SSD throughput + hottest drive temperature, active wired Ethernet and/or Wi-Fi throughput + NIC temperature, and system battery wattage + temperature (ignoring peripheral device batteries like wireless mice).
  - **Board / EC Thermals:** board thermistors from your EC or SuperIO driver (filtering disabled/calibration channels, with friendly `Board SoC / RAM / VRM / Chassis` labels on `hp_omnibook_ec`) plus dedicated chipset (`prom21_xhci`, `pch_*`) and DDR5/SPD RAM (`spd5118`, `jc42`) sensors when present.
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
| `requireFan` | `false` | Hide the widget on systems without a fan sensor |
| `showAllInBar` | `false` | Show up to 3 spinning fan speeds inline in horizontal bars (`2,450 · 1,850`) instead of only peak RPM |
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
