# Memobird Bluetooth Protocol

Recovered from the official Android app `Memobird Pro 3.7.12` (`cn.memobird.study`,
versionCode 415), package `cn.memobird.gtx`. Verified against a MEMOBIRD GO PRO
running firmware 1.0.

All multi-byte integers are **little-endian**.

---

## 1. Transport

| | |
|---|---|
| Type | Bluetooth Classic **RFCOMM / SPP** — not BLE |
| Service UUID | `00001101-0000-1000-8000-00805F9B34FB` |
| Socket | insecure RFCOMM (`Memobird G2 C` is the one model that uses a secure socket) |
| Channel | 1 on every unit observed |

> The app class named `BleUtil` is misleading: it opens an RFCOMM socket. The app
> does contain real BLE code (`com.clj.fastble`, UUIDs `FFFF`/`FF01`/`FF02`), but
> that is Espressif **BluFi** — Wi-Fi provisioning for the Wi-Fi-capable models,
> unrelated to printing.

A GO PRO advertises three SDP records:

| Service name | Service Class ID List | Channel |
|---|---|---|
| `SerialPort` | `"Serial Port" (0x1101)` | **1** ← printing |
| `Apple Inc.` | UUID128 `…deca-fade…` (iAP) | 15 |
| `WeChat` | UUID128 `e5b152ed-…` | 8 |

The Apple and WeChat records also list Serial Port in their *Profile* Descriptor
List, so channel selection must key on the **Service Class ID List** specifically.

## 2. Framing

```
AA │ length (2, LE) │ command (1) │ payload │ checksum (1)

length   = 1 + len(payload)                 // the command byte counts
checksum = (-(sum of all preceding bytes)) & 0xFF
```

Equivalently: **the sum of every byte in the frame is 0 mod 256.**

Total frame size is `length + 4`. (The app's *receive* path reads `length + 5`,
which is a quirk of its own buffering; on the wire it is `length + 4`.)

The payload is a sequence of TLV elements:

```
tag (1) │ length (2, LE) │ value
```

## 3. Commands

| Command | Meaning |
|---|---|
| `0x01` | Handshake / read device info |
| `0x02` | Read status |
| `0x03` | Change a setting |
| `0x04` | **Print** |
| `0x05` | Firmware update |
| `0x06` | Icon update |
| `0x0A` | Printer state |
| `0x0B` | Label-paper status |
| `0x0C` / `0x0D` / `0x0E` | Custom icon / clear icon / set UserId |

## 4. Print payload tags (command `0x04`)

| Tag | Meaning |
|---|---|
| `0x0B` | Total packet count (2, LE) |
| `0x0C` | Current packet number, 1-based (2, LE) |
| `0x07` | Text data, **GBK** encoded |
| `0x08` | Image data — a slice of a 1bpp BMP file |
| `0x09` | QR code content, UTF-8 |
| `0x0A` | Built-in icon id (1 byte) |
| `0x0D` | Content type: `0` = text, `2` = QR code |
| `0x10` | Underline: `0x82` on, `0x00` off |
| `0x11` | Bold: `0x01` on, `0x00` off |
| `0x16` | Long-image mode |
| `0x17` | Suppress leading paper feed |
| `0x18` | Suppress trailing paper feed |

The three layout switches (`0x16`/`0x17`/`0x18`) appear **only when enabled**; when
off, the whole TLV is omitted rather than sent with a false value.

### Print sequence

1. Send **two 1024-byte all-zero blocks**, 100 ms apart. This wakes the printer;
   some models ignore everything until they arrive.
2. Split the content into **1024-byte** slices.
3. Send each slice as one frame, **50 ms apart**.

Tag order differs between content types, because the app builds them through
different helpers:

- Image: `0x0B` │ `0x0C` │ layout switches │ `0x08`
- Text:  `0x0B` │ layout switches │ `0x0C` │ `0x0D` `0x11` `0x10` `0x07`

### Completion acknowledgement

After the final slice the printer replies:

```
cmd=0x04   TLV{ 0x0B: total, 0x0C: received, 0x0E: result=1, 0x06: error=0 }
```

`0x0C == 0x0B` means the whole job arrived.

## 5. Settings (command `0x03`)

Payload is a single TLV: `tag │ 01 00 │ value`.

| Tag | Meaning |
|---|---|
| `0x02` | Print density (legacy interface) |
| `0x03` | Status LED |
| `0x13` | Auto-shutdown, minutes (10/30/60/120/180/240) |
| `0x19` | Print density (new interface) |
| `0x1A` | Battery value |

> **The acknowledgement lies.** Both density interfaces return `0x0E: 01`
> ("success"), but on GO PRO firmware 1.0 only the legacy tag `0x02` actually takes
> effect; tag `0x19` is accepted and silently ignored. Always write, then re-read
> tag `2` via a handshake to confirm. `set_density()` in this driver does exactly
> that and falls back to the other interface automatically.

## 6. Image format

The printer is fed a **complete 1bpp BMP file**:

- 62-byte header: 14 file header + 40 info header + 8 palette
- Rows padded to a 32-bit boundary
- Pixel decision uses the **red channel**: `red < 128` → `0` (black), else `1` (white)
- Row padding pixels are set to `1` (white)
- **MSB first**: `bit = 1 << (7 - (x & 7))`
- Palette: index 0 = black, index 1 = white
- `biHeight` is **positive**, yet rows are stored **top-down**

That last point contradicts the BMP specification, under which a positive height
means bottom-up. The printer expects it anyway, and printing confirms the image
comes out upright — so the quirk must be reproduced, not corrected. A side effect
is that opening the generated BMP in an image viewer shows it upside down.

For ordinary image printing `biXPelsPerMeter`, `biYPelsPerMeter` and both
`bfReserved` fields are zero. The app repurposes them when splitting long images
into segments.

## 7. Handshake response (command `0x01`)

| Tag | Meaning |
|---|---|
| `0x01` | Firmware version ×10 (`0x0A` → 1.0) |
| `0x02` | Current print density |
| `0x03` | LED state (`1` = on) |
| `0x04` | Raw battery value |
| `0x06` | Error code |
| `0x13` | Auto-shutdown minutes |
| `0x0F` | Serial / timestamp string (32 bytes, NUL-padded) |
| `0x14` | Paper feed revolutions (8 bytes) |
| `0xFF` | Undocumented; observed value `07`. The app skips it too |

Observed response, 83 bytes (`0x4F + 4`), with the serial redacted:

```
aa 4f 00 01 │ ff 01 00 07 │ 01 01 00 0a │ 02 01 00 07 │ 03 01 00 01 │ 04 01 00 4f
            │ 05 01 00 01 │ 06 01 00 00 │ 13 01 00 1e │ 14 08 00 1c 03 00 …
            │ 0f 20 00 "<19-digit serial>" 00×13 │ 51
```

Decoded: firmware 1.0, density 7, LED on, battery raw 79, no error, auto-shutdown
30 minutes, 796 feed revolutions.

### Battery percentage

The raw value maps to a percentage through one of three per-model curves. GO PRO C,
Teen and the YDO series use `getNewElectricValue()`:

```
76…83  → 100 - (83 - raw) * 9
75/74/73/72 → 33 / 28 / 22 / 15
≤71    → 10
```

### Device state codes

`0` normal · `1` out of paper · `2` overheated · `3` out of paper and overheated ·
`4` low battery · `5` battery normal

## 8. Models

`deviceType` values, from `res/raw/paper_deep_config.txt` in the APK (unencrypted).

| Type | Model | Type | Model |
|---|---|---|---|
| 206 | G2 C | 712 | MEMOBIRD GO PRO C |
| 210 | Toaster | 713 | YDO032 |
| 212 | Toaster_InterestPartner | 721 | MEMOBIRD Teen |
| 401 | MEMOBIRD GT1 | 722 | YDO041 |
| 701 | MEMOBIRD GO | 723 | MEMOBIRD G4HD C |
| 702 | MEMOBIRD G4 | 724 | Baidu Translate Printer |
| 703 | YD G4 | 725 | YDO042 |
| 704 | MEMOBIRD G5SE | 726 | Memobird Teen |
| 706 | MEMOBIRD GO Pro | 727 | Baidu Translate-Printer |
| 707 | JIANYIBEE G4HD | 728 | MEMOBIRD TeenHD |
| 708 | MEMOBIRD G4HD | 801 | MEMOBIRD T1 |
| 710 | G5SEJz | 802 | MEMOBIRD T1HD |
| 711 | YDO022 | | |

Print width is **576 dots** for types 210, 212, 501, 702, 703, 704, 707, 708, 710,
723 and 728; **384 dots** for everything else.

Density presets, also from that file: GO Pro `3 / 5 / 9`, Teen `15 / 21 / 25 / 27 / 30`,
G4HD C `20 / 22 / 26`.

## 9. Implementation notes

Three transport-level traps, all worked around in `memobird/printer.py`:

1. **Running `sdptool` immediately before connecting guarantees `EBUSY`.** The SDP
   query holds an L2CAP link, and no amount of backoff gets around it. Connect to
   channel 1 directly and only fall back to SDP if that fails.
2. **Socket timeouts apply to sends as well as receives.** A short timeout set for
   the reader thread will make `sendall` fail on 1024-byte slices once the RFCOMM
   buffer fills. Use a generous timeout and poll with `select` instead.
3. **The printer may not answer a handshake while paper is still feeding.** Retry.

## 10. Method

`classes.dex` in the APK is a 360 Jiagu shell — four stub classes
(`com.qihoo.*`, `com.stub.*`) followed by an ~11.99 MB encrypted payload beginning
at offset 49748 with magic `71 68 00 01` (`qh`).

The payload opens with a TLV metadata table obfuscated by a plain `XOR 0xC6`
(tag `0x2B10`; keys `activity`, `allowedsig`, `apk-md5`, `checksum`, …), which
yields the launcher activity `cn.memobird.study.ui.login.StartupPage`. Entropy
analysis of the body shows ≈8.0 over the first 2.29 MB and ≈5.5 afterwards; the
low-entropy region is *unencrypted* Dalvik bytecode, hand-verified as valid
`code_item` structures. The string table is genuinely encrypted, though — and every
UUID and command constant lives there. Brute-forcing all 256 single-byte XOR keys
and all 256 additive offsets against known descriptors such as `Lcn/memobird`
produced no hits, so static unpacking was abandoned and the dex was dumped
dynamically.

None of the 22 native libraries contain BLE UUIDs. `libBmpJniUtilDither.so` does
image processing only (`doDither`, `createRawMonochromeData`, `convertGray`, …);
this project substitutes Pillow's Floyd–Steinberg dithering.

The existing open-source Memobird projects (`pymemobird`, `memobird_agent`, and
others) are all wrappers around the discontinued cloud API and were of no use here.
