<p align="center">
  <img src="assets/icon.png" alt="memobird-offline" width="120">
</p>

<h1 align="center">memobird-offline</h1>

Offline Bluetooth driver for **Memobird (咕咕机) pocket thermal printers**.

Memobird printers were designed around a cloud service. That service is gone — the
official app can no longer log in, and the hardware is bricked by dependency alone.
This project reimplements the printer's Bluetooth protocol so the devices keep
working with no account, no server, and no internet.

The protocol was recovered from the official Android app and is documented in full
in **[PROTOCOL.md](PROTOCOL.md)** — as far as we can tell, the first public
description of it.

**Status:** verified end-to-end on real hardware (MEMOBIRD GO PRO, firmware 1.0).
Handshake, device info, image printing, built-in-font text, QR codes and density
control all confirmed against the physical printer.

[中文说明](README.zh-CN.md)

---

## Quick start

Windows users can skip straight to a prebuilt GUI: download `memobird-offline.exe`
from [Releases](../../releases) — single file, no Python required.

From source:

```bash
pip install pillow          # add pyserial on Windows/macOS
```

```bash
python3 mbprint.py scan                            # find your printer
python3 mbprint.py info  AA:BB:CC:DD:EE:FF         # firmware, battery, density
python3 mbprint.py image AA:BB:CC:DD:EE:FF cat.jpg # print an image
python3 mbprint.py text  AA:BB:CC:DD:EE:FF "hello" # print text
python3 mbprint.py qr    AA:BB:CC:DD:EE:FF "https://example.com"

python3 mbprint.py density  AA:BB:CC:DD:EE:FF 9    # print density
python3 mbprint.py led      AA:BB:CC:DD:EE:FF off  # status LED
python3 mbprint.py shutdown AA:BB:CC:DD:EE:FF 60   # auto-shutdown minutes
```

Every device setting is written and then **read back to confirm** — the
printer's "success" reply cannot be trusted (see PROTOCOL.md).

Or use the GUI, which previews the exact dot pattern that will be printed:

```bash
python3 mbgui.py
```

Or use it as a library:

```python
from PIL import Image
from memobird import MemobirdPrinter

with MemobirdPrinter("AA:BB:CC:DD:EE:FF", width=384) as printer:
    print(printer.handshake())          # firmware, battery, density, ...
    printer.set_density(9)
    printer.print_image(Image.open("cat.jpg"))
    printer.print_text_as_image("offline!", font_size=28, align="center")
    printer.print_qrcode("https://example.com")
```

## Requirements

A real Bluetooth adapter. These printers speak **Bluetooth Classic RFCOMM/SPP**,
not BLE — a Wi-Fi-only card will not work, however capable it is otherwise.
Any cheap CSR8510 or RTL8761B USB dongle is enough.

### Linux

Connects directly over RFCOMM; no pairing needed beforehand.

```bash
sudo apt install bluez          # provides hcitool / sdptool
sudo systemctl start bluetooth
pip install pillow
```

> **Anaconda's Python will not work.** It is built without Bluetooth support, so
> `socket.AF_BLUETOOTH` does not exist and the failure looks like a missing
> adapter. Use the system interpreter — `/usr/bin/python3 mbprint.py …`. The
> driver detects this case and says so.

### Windows / macOS

`AF_BLUETOOTH` does not exist there, so the connection goes through the virtual
serial port the OS creates for a paired SPP device.

1. Pair the printer in the system Bluetooth settings.
2. Windows assigns two COM ports — use the **outgoing** one.
3. Pass that port name instead of an address: `mbprint.py info COM3`.

```bash
pip install pillow pyserial
```

Windows users can also grab the prebuilt GUI from
[Releases](../../releases) — a single .exe, no Python needed.

## Supported devices

All Memobird Bluetooth models share one protocol, including the rebadged
NetEase Youdao (`YDO0xx`) and Baidu translator printers.

| Print width | Models |
|---|---|
| **384 dots** | GO, GO Pro, GO PRO C, G2 C, GT1, Teen, YDO022/032/041/042, Baidu Translate Printer |
| **576 dots** | G4, G4HD, G4HD C, G5SE, YD G4, JIANYIBEE G4HD, TeenHD, Toaster |

Pass `--width 576` for the wide models. The full `deviceType` table, including
per-model density ranges, is in [PROTOCOL.md](PROTOCOL.md).

Only GO PRO has been tested on real hardware so far. Reports from other models
are very welcome — please open an issue.

## Layout

| Path | Purpose |
|---|---|
| `memobird/protocol.py` | Frame/TLV encoding and decoding. Pure logic, no I/O |
| `memobird/imaging.py` | Image → 1bpp BMP, text rendering |
| `memobird/transport.py` | RFCOMM (Linux) and serial (Windows/macOS) backends |
| `memobird/printer.py` | Connection handling and the high-level printing API |
| `mbprint.py` | Command-line interface |
| `mbgui.py` | Tkinter GUI with print preview |
| `test_protocol.py` | Offline self-check of the protocol codec |
| `test_transport.py` | Loopback test of the full send/receive path |
| `PROTOCOL.md` | Full protocol specification |
| `tools/decode_btsnoop.py` | Android HCI log decoder, for extending the protocol |
| `tools/probe_ble.py` | BLE probe, for the Wi-Fi models' provisioning path |

```bash
python3 test_protocol.py     # 60+ checks on framing, TLVs and BMP layout
python3 test_transport.py    # drives a fake printer over a socketpair
```

Neither needs hardware. Both run in CI on Linux and Windows.

## How it was reverse engineered

The APK is packed with 360 Jiagu, so `classes.dex` contains only four stub
classes; the real code sits after it as an ~12 MB encrypted blob (magic `qh\0\1`).
Its metadata header is obfuscated with a plain `XOR 0xC6`, and a large tail region
turned out to be *unencrypted* Dalvik bytecode — but the string table, where every
UUID and command constant lives, is genuinely encrypted. Static unpacking was
therefore a dead end, and the dex was recovered dynamically instead.

From there the protocol falls out of the `cn.memobird.gtx` package. Two details
were worth the trip:

- The class named `BleUtil` does not use BLE. It opens an RFCOMM socket. The app's
  actual BLE code is Espressif BluFi, used only for Wi-Fi provisioning on other
  models — an inviting wrong turn.
- Images are sent as complete 1bpp BMP files whose `biHeight` is **positive while
  the rows are stored top-down**, which contradicts the BMP specification. The
  printer expects exactly that, so the quirk has to be reproduced rather than fixed.

Full details, including the on-wire captures, are in [PROTOCOL.md](PROTOCOL.md).

## Legal

This is an independent, clean-room reimplementation written for interoperability
and repair: the printers are useless otherwise. It contains no code from the
official application, and this repository does not distribute the APK, its
decompiled sources, or any extracted binary.

Trademarks belong to their respective owners. Not affiliated with or endorsed by
Memobird.

## License

MIT — see [LICENSE](LICENSE).
