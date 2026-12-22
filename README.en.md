<p align="center">
  <img src="desktop/assets/app_icon.png" width="140" height="140" alt="eNSP Clone app icon">
</p>

<p align="center">
  <a href="./README.md">简体中文</a> · <a href="./README.en.md"><b>English</b></a>
</p>

# eNSP Clone

<p align="center">
  <a href="https://github.com/CelesteCN/eNSP-Clone/actions/workflows/ci.yml"><img src="https://github.com/CelesteCN/eNSP-Clone/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://github.com/CelesteCN/eNSP-Clone/releases/latest"><img src="https://img.shields.io/github/v/release/CelesteCN/eNSP-Clone" alt="Release"></a>
  <a href="./LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue.svg" alt="License: MIT"></a>
</p>

An independent network simulation lab desktop project for Windows (installable in one step via the GitHub Releases online installer, or buildable from source; running directly from source still requires a WSL2/Linux backend environment, see "System Requirements"): place devices on a local topology canvas, open device consoles, configure VRP-style command lines, and complete network labs with low resource overhead. The project consists of a Tkinter desktop app, a FastAPI backend, Docker device orchestration, software switch/command-tree simulation, and an optional QEMU/KVM real-image runtime.

> **Unofficial statement**: This project is an independent open-source project and is not affiliated with, sponsored by, authorized by, or endorsed by Huawei Technologies Co., Ltd. or its affiliates. Names, trademarks, and products such as eNSP, VRP, and Huawei belong to their respective owners and are mentioned here only to describe compatibility targets. This project does not include or provide any vendor firmware, device images, proprietary documentation, or tools that bypass authorization.

## Documentation

- [Quick Start](docs/QUICKSTART.md): installation, running from source, and testing
- [FAQ](docs/FAQ.md)
- [Architecture](docs/ARCHITECTURE.md)
- [Changelog](CHANGELOG.md)
- [Device Compatibility Evidence Standard](docs/DEVICE_COMPATIBILITY_EVIDENCE_STANDARD.md)

## Screenshot

![eNSP Clone topology canvas: device shelf on the left, router / switch / AC / AP / STA topology on the canvas](docs/screenshots/topology-canvas.png)

## Current Status

- **Completed stages**: M0 baseline, M1/M2 DSL audit and extensions, M3 view state, M4 command registry, M5 configuration/runtime boundary, M6 Profile governance, M8 legacy path retirement.
- **M7 test system and Golden Session**: status is **pending review**. Automated coverage is **5/7** (AR6700, NE40E, CE6800, S5700, AC6605), of which strict complete real-image evidence is **4/7** (NE40E, CE6800, S5700, AC6605; AR6700 remains a partial pass and does not count as strict real-device verification).
- **DEF-010 staged acceptance waiver (ADR-014 / W-002)**: real-device compatibility for AirEngine 9700 is **still unverified**, and the model mappings for USG6000F and USG6306F **still need confirmation**; DEF-010 status is `Deferred`, which does not block project progress, but **does not change the gate or verification facts**. The relevant gate still reports `INCOMPLETE` and exits with a non-zero status; the waiver must not be written up as passing real-device verification.
- **M9 protocol and data plane**: not started; some commands currently cover only the configuration/syntax layer, and per-command network/forwarding behavior assertions are still incomplete.
- **Real-image (KVM) runtime**: `qemu_ne40e`, `qemu_ce`, and `qemu_s5700` support list-based start/stop, console, memory admission, and resource statistics; they are currently not connected to topology links or packet capture, and the S5700 Web serial console is not yet implemented. Device images, kernels, and other assets must be prepared by the user.
- **Public repository and release channel**: source is public on GitHub: [CelesteCN/eNSP-Clone](https://github.com/CelesteCN/eNSP-Clone). The official 1.0.0 release channel is GitHub Releases: users only need to download `eNSP-Clone-Setup.exe`; the installer automatically downloads and verifies Payload parts smaller than 2 GiB, then merges, extracts, and installs, with no need to manually download parts or install Ubuntu, WSL, or VMware. The Git source repository stores only source and licenses, not Payload/parts/exe, device images, command-tree/help data, or raw Golden Session evidence. Licenses, third-party license texts (including pyte source export/replacement build), and CI/test entry points remain complete; offline installer mode remains compatible.

## Architecture Overview

```text
Windows 11 desktop (desktop/, Tkinter)
        │ HTTP / WebSocket
        ▼
WSL2 Linux backend (clone/app, FastAPI + Uvicorn)
        ├── Docker Engine ──► device containers (images provided by the user)
        ├── software switch/command-tree simulation (VRP-style CLI, VLAN, WLAN/AC/AP, etc.)
        ├── QEMU/KVM ───────► real-image devices (optional; images provided by the user)
        └── topology storage, packet capture, memory budget, and status queries
```

## Repository Structure

| Path | Description |
|---|---|
| `desktop/` | Windows desktop app: topology canvas, device shelf, consoles, print/packet capture UI, WSL runtime management, PyInstaller configuration, and asset generation scripts |
| `clone/app/` | FastAPI backend: device drivers, Docker and QEMU lifecycles, memory budget, Profile, and topology APIs |
| `clone/vrp_cmdtree/` | VRP command-tree engine, specs, and test source; whether command-tree/help snapshots are distributed with the public repository is pending authorization confirmation |
| `clone/web/` | Browser-side auxiliary UI source; `vendor/` contains verified versions of xterm.js 5.5.0 and FitAddon 0.10.0 (MIT) with their license files |
| `clone/scripts/` | Linux/WSL2 environment preparation and regression scripts |
| `installer/` | Windows online/offline installer and uninstaller source, Release part builder and verification tools (no installer payload data) |
| `tools/` | Profile sync, compatibility/governance checks, unified tests, documentation link checks, and security scan tools |
| `THIRD_PARTY_LICENSES/` | Third-party license texts for backend/desktop dependencies and Python/Tcl/Tk, plus pyte 0.8.2 corresponding source and replacement build instructions |
| `GOVERNANCE.md` / `TRADEMARK.md` | Project governance, release rules, and trademark/unofficial statements |
| `desktop/assets/` | Deterministically generated device icons, toolbar icons, and cursors |
| `docs/` | Project documentation and governance records (internal reports and raw evidence are not included in the public snapshot by default) |

## Repository Scope and Data Boundaries

This repository does not include the following, and they will not be force-added or packaged as whole directories via Git:

- Device firmware, Docker device images, QEMU images, kernel images, and large installer payloads; the Git source repository does not store binary installers. Installers and parts are published only as GitHub Releases assets (not written to Git history);
- Raw Golden Session capture logs, vendor command-tree/help snapshots, and spec data (the project owner decided on 2026-12-20 to keep these in the private governance/evidence repository);
- User data, lab topologies, packet capture files, local PDF/ZIP files, backups, `work/`, `dist/`, caches, and virtual environments;
- Third-party xterm.js files in `clone/web/vendor/` are MIT-licensed; exact versions (xterm 5.5.0, addon-fit 0.10.0) and license texts were verified and included in the public snapshot; see [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md).

Users must prepare device images and related data from legitimate sources themselves and comply with applicable vendor and third-party licenses. Full functionality can be obtained through the GitHub Releases online installer; the public Git source snapshot itself does not include the private command tree/evidence or device images and cannot independently run full labs.

## System Requirements

- Windows 11 x64 with hardware virtualization enabled (VT-x / AMD-V).
- WSL2 with a Linux distribution; running the Docker device path requires Docker Engine installed inside WSL2 and the backend running as root.
- When using the real-image (KVM) path, WSL2 needs a usable `/dev/kvm`, `qemu-system-x86_64`, and `qemu-img`.
- Python 3.14 is the unified verification version for the current backend and desktop app (backend verification environment Python 3.14.4, desktop packaging environment Python 3.14.6; see component versions in `THIRD_PARTY_NOTICES.md`).
- Disk and memory depend on the number of device images; the repository does not bundle images and cannot provide a fixed minimum memory guarantee.

> **Difference between installation and running from source**: For installation, Windows 11 x64 users only need to download and run `eNSP-Clone-Setup.exe` from GitHub Releases; the installer automatically checks and prepares WSL2/Virtual Machine Platform, a dedicated distribution, and bundled components, requesting administrator privileges and guiding a reboot when necessary, with no manual installation of Ubuntu, Docker, VMware, or WSL2 configuration required. Running the backend directly from source still depends on WSL2/Linux and the corresponding development environment (see "System Requirements"). Vendor content in device images and command-tree/Profile data still needs to be prepared by users under valid authorization.

## Install from GitHub Releases

1. Open the GitHub Releases page (https://github.com/CelesteCN/eNSP-Clone/releases) and download only `eNSP-Clone-Setup.exe`.
2. Double-click to run. The installer checks Windows 11 x64, disk space, and virtualization/WSL status; when needed, it requests administrator privileges to enable Windows features and prompts for a reboot, then resumes automatically after reboot.
3. The installer automatically downloads `eNSP-Clone-Payload.part001` to `part003` from the same Release, supporting resumable downloads, retries, per-part and full-payload SHA-256 verification, disk-space checks, and rollback on failure; no manual extraction or installation of Ubuntu, WSL, or VMware is required.
4. Optional asset verification: `manifest.json` and `SHA256SUMS.txt` list SHA-256 hashes for all parts and the installer; `THIRD_PARTY_LICENSES.zip` provides complete third-party licenses and pyte source.

Offline installation remains compatible: place `eNSP-Clone-Setup.exe` and `eNSP-Clone-Payload.dat` in the same directory and run it (or explicitly pass `--offline`).

## Build Desktop App from Source

Prepare a virtual environment in the Windows `desktop/` directory (requires internet access to install Python packages):

```bat
cd desktop
py -3 -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
build.bat
```

Output is `desktop\dist\eNSP-Clone.exe`. `desktop\requirements.txt` pins the build dependency versions verified in development; `desktop\build.bat` uses `desktop\eNSP-Clone.spec` to collect `assets/`, `print_job.ps1`, `offline_profiles.json`, and third-party licenses and pyte source. In the app, "Tools → Licenses and Third-Party Notices..." can view and export these files; `eNSP-Clone.exe --export-licenses=<directory>` can also export the complete licenses and pyte source without a GUI.

Rebuilding with a modified pyte (LGPL-3.0 replacement mechanism): set the `ENSP_PYTE_SOURCE` environment variable to a directory containing the `pyte/` package (or directly to the `pyte` package directory), then run `desktop\build.bat`. See [`THIRD_PARTY_LICENSES/README.md`](THIRD_PARTY_LICENSES/README.md).

Regenerate original icons and cursors (requires Pillow):

```bash
python desktop/make_dev_icons.py
python desktop/make_ui_icons.py
python desktop/make_cursor.py
python desktop/make_fiber_cursor.py
```

All assets are drawn from scratch by scripts; see [`desktop/assets/README.md`](desktop/assets/README.md).

## Run Backend from Source (WSL2 / Linux)

The backend must run in the Linux kernel where the Docker daemon lives; real connection labs require root privileges:

```bash
cd clone
python3 -m venv .venv
.venv/bin/pip install -r requirements.lock.txt
sudo ENS_CLONE_DATA=/var/lib/ensp-clone \
  .venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8010
```

`clone/requirements.lock.txt` is the complete version lock exported from the verified WSL2 runtime environment; `clone/requirements.txt` keeps minimum version ranges for development reference.

For UI-only viewing/development debugging, demo mode can be used on Windows (does not start containers):

```powershell
$env:ENS_CLONE_DEMO = "1"
uvicorn app.main:app --port 8010
```

Note: full operation requires command-tree/Profile data and legitimately prepared device images; the current public snapshot does not include excluded data files. `clone/scripts/setup_linux.sh` in the repository is an optional WSL2 environment setup script; read the script before running it.

## Tests and Checks

Run the unified test entry point and security scan from the repository root (some tests require complete command-tree data/private evidence; the public snapshot skips them automatically with a notice):

```bash
# Syntax compilation, dependency boundaries, offline Profile sync, and currently available checks/desktop unit tests
python3 tools/run_tests.py

# Include UI smoke tests (requires a desktop display environment and desktop dependencies; used locally/CI on Windows)
python3 tools/run_tests.py --ui

# High-confidence secret/token/private-key scan
python3 tools/security_scan.py
```

In the full private repository, gates such as `clone/vrp_cmdtree/tests/test_all.py` and `tools/check_governance_docs.py` can also be run per the contribution guide; the current public snapshot does not include these data/evidence files.

Golden Session / M7 gates depend on private evidence data; the current record is automated 5/7, strict real-image 4/7, and `golden_session.py --gate` remains `INCOMPLETE` with exit code 1. This result reflects the real evidence gap in DEF-010 and must not be made "green" by changing thresholds or describing synthetic samples as real verification.

## Current Known Limitations

- Real-device compatibility for AirEngine 9700 is unverified; mappings for USG6000F and USG6306F are unconfirmed (DEF-010 Deferred, W-002 waiver).
- Real-image (KVM) devices currently support only start/stop, console, memory admission, and resource statistics; they do not participate in topology links or packet capture. Topology links and packet capture target the Docker/software device path.
- Some VRP commands have only configuration/syntax-layer implementations; per-command network/forwarding assertions are handled by the M9 protocol and data plane phase.
- Device firmware, images, command-tree/help snapshots, and raw evidence are not distributed with this repository; ensure you have legitimate usage rights when preparing assets yourself.
- **The public source snapshot is not independently runnable**: full functionality is installed through GitHub Releases `eNSP-Clone-Setup.exe`; the Git source repository does not include the private command tree/evidence or device images, and running from source requires preparing a WSL2/Linux backend environment according to "System Requirements".

## Contributing

- Contribution guide: [`CONTRIBUTING.md`](CONTRIBUTING.md)
- Code of conduct: [`CODE_OF_CONDUCT.md`](CODE_OF_CONDUCT.md)
- Private security reports: [`SECURITY.md`](SECURITY.md)
- Device compatibility evidence standard: [`docs/DEVICE_COMPATIBILITY_EVIDENCE_STANDARD.md`](docs/DEVICE_COMPATIBILITY_EVIDENCE_STANDARD.md)
- Project governance and release rules: [`GOVERNANCE.md`](GOVERNANCE.md)
- Pre-release checks and artifact verification process (including GitHub Releases online part assets): [`RELEASING.md`](RELEASING.md)
- Trademark and unofficial statements: [`TRADEMARK.md`](TRADEMARK.md)
- Please use the templates in `.github/ISSUE_TEMPLATE/` when submitting issues, and do not paste firmware images, passwords, license files, personal paths, or unmasked packet captures in public issues.

## License

The project itself uses the **MIT License**, copyright holder `eNSP Clone contributors` (see [`LICENSE`](LICENSE)). Third-party component licenses are in [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md), and license texts are in [`THIRD_PARTY_LICENSES/`](THIRD_PARTY_LICENSES/README.md).

## Security and Compliance

- Do not include real names, personal paths, device images, vendor proprietary documentation, account information, or keys in issues, logs, or commits.
- Report security vulnerabilities privately via the GitHub Security Advisories channel described in [`SECURITY.md`](SECURITY.md); do not publicly submit exploit details.
- If you find material in this repository that should not be public, personal data, or third-party content, report it privately via the maintainer's GitHub contact channel.
- Questions about trademarks, command-tree/device data, icons, and third-party component licensing do not constitute legal advice; the current public scope follows the project owner's 2026-12-20 decision (MIT License, command tree and evidence remain private, project name unchanged).
