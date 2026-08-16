#!/usr/bin/env python3
"""
传输层与收发回路自检

用一对 socketpair 冒充打印机，把「组包 → 发送 → 读线程 → 解帧 → 上层接口」
整条链路跑通，不需要真机也不需要蓝牙。
"""

import socket
import struct
import sys
import threading
import time

from PIL import Image

from memobird import protocol, transport
from memobird.printer import MemobirdPrinter

FAILURES = []


def check(name, condition, detail=""):
    if condition:
        print(f"  [通过] {name}")
    else:
        print(f"  [失败] {name}  {detail}")
        FAILURES.append(name)


class FakePrinter:
    """
    另一端：解析收到的帧，按真机观察到的格式回包。

    回包格式取自 GO PRO 实测：
      握手 -> cmd 0x01 带一串设备信息 TLV
      打印 -> cmd 0x04 带 {0x0B 总包数, 0x0C 已收包号, 0x0E 结果, 0x06 错误码}
    """

    def __init__(self, sock):
        self.sock = sock
        self.buffer = b""
        self.received_images = bytearray()
        self.wakeup_blocks = 0
        self.print_frames = 0
        self.running = True
        self.thread = threading.Thread(target=self._loop, daemon=True)
        self.thread.start()

    def _loop(self):
        while self.running:
            try:
                data = self.sock.recv(4096)
            except OSError:
                break
            if not data:
                break
            self.buffer += data
            # 唤醒块是纯零，不是帧，先吃掉
            while self.buffer[:1] == b"\x00":
                zeros = len(self.buffer) - len(self.buffer.lstrip(b"\x00"))
                self.wakeup_blocks += zeros
                self.buffer = self.buffer[zeros:]
            frames, self.buffer = protocol.parse_frames(self.buffer)
            for f in frames:
                self._respond(f)

    def _send(self, data):
        """对端可能已经关了；关掉后的写入直接吞掉，免得刷一屏无关的回溯。"""
        try:
            self.sock.sendall(data)
        except OSError:
            self.running = False

    def _respond(self, f):
        if f.cmd == protocol.Cmd.HANDSHAKE:
            tlvs = (protocol.tlv(0xFF, b"\x07")
                    + protocol.tlv(1, bytes([10]))
                    + protocol.tlv(2, bytes([7]))
                    + protocol.tlv(3, b"\x01")
                    + protocol.tlv(4, bytes([79]))
                    + protocol.tlv(6, b"\x00")
                    + protocol.tlv(0x13, bytes([30])))
            self._send(protocol.frame(protocol.Cmd.HANDSHAKE, tlvs))
        elif f.cmd == protocol.Cmd.PRINT:
            self.print_frames += 1
            tlvs = f.tlvs()
            chunk = tlvs.get(protocol.Tag.IMAGE)
            if chunk:
                self.received_images += chunk
            total = tlvs.get(protocol.Tag.PKG_TOTAL, b"\x00\x00")
            index = tlvs.get(protocol.Tag.PKG_INDEX, b"\x00\x00")
            reply = (protocol.tlv(protocol.Tag.PKG_TOTAL, total)
                     + protocol.tlv(protocol.Tag.PKG_INDEX, index)
                     + protocol.tlv(0x0E, b"\x01")
                     + protocol.tlv(0x06, b"\x00"))
            self._send(protocol.frame(protocol.Cmd.PRINT, reply))
        elif f.cmd == protocol.Cmd.SET_CONFIG:
            self._send(protocol.frame(protocol.Cmd.SET_CONFIG,
                                      protocol.tlv(0x0E, b"\x01")))

    def stop(self):
        self.running = False
        try:
            self.sock.close()
        except OSError:
            pass


def make_pair():
    """造一台假打印机，返回 (printer 对象, 假打印机)。"""
    ours, theirs = socket.socketpair()
    fake = FakePrinter(theirs)
    printer = MemobirdPrinter("fake", width=384, packet_delay=0)
    printer._transport = transport.RfcommTransport(ours, "fake", 1)
    printer._start_reader()
    return printer, fake


print("=== 后端选择 ===")

check("串口名识别 COM3", transport.looks_like_serial_port("COM3"))
check("串口名识别 /dev/ttyUSB0", transport.looks_like_serial_port("/dev/ttyUSB0"))
check("蓝牙地址不当成串口",
      not transport.looks_like_serial_port("00:15:83:59:A2:6D"))
check("默认后端只会是 rfcomm 或 serial",
      transport.default_backend() in ("rfcomm", "serial"))

p = MemobirdPrinter("COM7")
check("COM 口地址自动选串口后端", p._pick_backend() == "serial")
p = MemobirdPrinter("00:15:83:59:A2:6D", backend="rfcomm")
check("显式指定后端优先", p._pick_backend() == "rfcomm")

if not transport.HAVE_RFCOMM:
    reason = transport.rfcomm_unavailable_reason()
    check("RFCOMM 不可用时给出解释", bool(reason), reason)


print("\n=== 握手回路 ===")

printer, fake = make_pair()
info = printer.handshake(timeout=5.0)
check("解析出固件版本 1.0", info.version == "1.0", info.version)
check("解析出浓度 7", info.print_deep == 7, str(info.print_deep))
check("解析出指示灯开", info.led_on is True)
check("电量 79 -> 64%", info.battery == 64, str(info.battery))
check("自动关机 30 分钟", info.shutdown == 30, str(info.shutdown))
check("未知的 0xFF 标签不影响解析", info.error_code == 0)


print("\n=== 图像打印回路 ===")

image = Image.new("RGB", (384, 300), (255, 255, 255))
for x in range(50, 200):
    for y in range(50, 120):
        image.putpixel((x, y), (0, 0, 0))

from memobird import imaging
expected = imaging.build_bmp(imaging.prepare(image, 384, dither=False))

progress = []
printer.print_image(image, dither=False, progress=lambda d, t: progress.append((d, t)))
time.sleep(0.5)

# 包数按数据长度算，不写死：48 字节/行 × 300 行 + 62 字节头 = 14462 -> 15 包
expected_packets = protocol.packet_count(expected)

check("唤醒块共 2048 字节", fake.wakeup_blocks == 2048, str(fake.wakeup_blocks))
check(f"发出 {expected_packets} 个数据帧",
      fake.print_frames == expected_packets, str(fake.print_frames))
check("进度回调次数与包数一致",
      len(progress) == expected_packets, str(len(progress)))
check("进度序号连续到位",
      progress[-1] == (expected_packets, expected_packets),
      str(progress[-1]) if progress else "无")
check("对端重组出的 BMP 与源数据逐字节一致",
      bytes(fake.received_images) == expected,
      f"{len(fake.received_images)} vs {len(expected)}")

printer.close()
fake.stop()


print("\n=== 浓度设置的读回校验 ===")


class StubbornPrinter(FakePrinter):
    """回 ACK 说成功，但浓度纹丝不动 —— 真机上新接口就是这德行。"""

    def __init__(self, sock, obey_tag):
        self.density = 7
        self.obey_tag = obey_tag
        super().__init__(sock)

    def _respond(self, f):
        if f.cmd == protocol.Cmd.SET_CONFIG:
            tag = f.payload[0] if f.payload else 0
            value = f.payload[3] if len(f.payload) > 3 else 0
            if tag == self.obey_tag:
                self.density = value
            # 不管听没听，一律回"成功"
            self._send(protocol.frame(protocol.Cmd.SET_CONFIG,
                                      protocol.tlv(0x0E, b"\x01")))
        elif f.cmd == protocol.Cmd.HANDSHAKE:
            tlvs = (protocol.tlv(1, bytes([10]))
                    + protocol.tlv(2, bytes([self.density]))
                    + protocol.tlv(3, b"\x01") + protocol.tlv(4, bytes([79]))
                    + protocol.tlv(6, b"\x00") + protocol.tlv(0x13, bytes([30])))
            self._send(protocol.frame(protocol.Cmd.HANDSHAKE, tlvs))
        else:
            super()._respond(f)


for obey, label in ((protocol.Setting.PRINT_DEEP, "只认老接口 0x02"),
                    (protocol.Setting.PRINT_DEEP_NEW, "只认新接口 0x19")):
    ours, theirs = socket.socketpair()
    fake = StubbornPrinter(theirs, obey)
    printer = MemobirdPrinter("fake", width=384, packet_delay=0)
    printer._transport = transport.RfcommTransport(ours, "fake", 1)
    printer._start_reader()
    actual = printer.set_density(9)
    check(f"{label}：仍能设成 9", actual == 9 and fake.density == 9,
          f"返回 {actual}，设备 {fake.density}")
    printer.close()
    fake.stop()


print("\n=== 指示灯与自动关机 ===")


class SettingsPrinter(FakePrinter):
    """把三项设置都记在身上，握手时如实回报。"""

    def __init__(self, sock, deaf_tags=()):
        self.density = 7
        self.led = 1
        self.shutdown = 30
        self.deaf_tags = set(deaf_tags)   # 这些标签只回 ACK，不真改
        super().__init__(sock)

    def _respond(self, f):
        if f.cmd == protocol.Cmd.SET_CONFIG:
            tag = f.payload[0] if f.payload else 0
            value = f.payload[3] if len(f.payload) > 3 else 0
            if tag not in self.deaf_tags:
                if tag == protocol.Setting.PRINT_DEEP:
                    self.density = value
                elif tag == protocol.Setting.DEVICE_LED:
                    self.led = value
                elif tag == protocol.Setting.AUTO_SHUTDOWN:
                    self.shutdown = value
            self._send(protocol.frame(protocol.Cmd.SET_CONFIG,
                                      protocol.tlv(0x0E, b"\x01")))
        elif f.cmd == protocol.Cmd.HANDSHAKE:
            tlvs = (protocol.tlv(1, bytes([10]))
                    + protocol.tlv(2, bytes([self.density]))
                    + protocol.tlv(3, bytes([self.led]))
                    + protocol.tlv(4, bytes([79]))
                    + protocol.tlv(6, b"\x00")
                    + protocol.tlv(0x13, bytes([self.shutdown])))
            self._send(protocol.frame(protocol.Cmd.HANDSHAKE, tlvs))
        else:
            super()._respond(f)


def with_settings_printer(deaf_tags=()):
    ours, theirs = socket.socketpair()
    fake = SettingsPrinter(theirs, deaf_tags)
    pr = MemobirdPrinter("fake", width=384, packet_delay=0)
    pr._transport = transport.RfcommTransport(ours, "fake", 1)
    pr._start_reader()
    return pr, fake


printer, fake = with_settings_printer()
check("关指示灯", printer.set_led(False) is False and fake.led == 0, str(fake.led))
check("开指示灯", printer.set_led(True) is True and fake.led == 1, str(fake.led))
check("自动关机设为 60", printer.set_auto_shutdown(60) == 60 and fake.shutdown == 60,
      str(fake.shutdown))
check("自动关机设为 10", printer.set_auto_shutdown(10) == 10, str(fake.shutdown))

for bad in (0, 256, -5):
    try:
        printer.set_auto_shutdown(bad)
        check(f"自动关机拒绝越界值 {bad}", False, "没有报错")
    except ValueError:
        check(f"自动关机拒绝越界值 {bad}", True)
printer.close()
fake.stop()

# 设备装聋作哑：回 ACK 但不改 —— 必须报错，不能假装成功
printer, fake = with_settings_printer(deaf_tags={protocol.Setting.DEVICE_LED})
try:
    printer.set_led(False)
    check("指示灯没生效时应报错", False, "静悄悄地成功了")
except Exception as exc:
    check("指示灯没生效时报错而非假装成功", "未生效" in str(exc), str(exc))
printer.close()
fake.stop()

printer, fake = with_settings_printer(deaf_tags={protocol.Setting.AUTO_SHUTDOWN})
try:
    printer.set_auto_shutdown(60)
    check("自动关机没生效时应报错", False, "静悄悄地成功了")
except Exception as exc:
    check("自动关机没生效时报错而非假装成功", "未生效" in str(exc), str(exc))
printer.close()
fake.stop()


print("\n=== 断线处理 ===")

printer, fake = make_pair()
fake.stop()
time.sleep(0.3)
try:
    printer.handshake(timeout=1.0, retries=1)
    check("对端断开后握手应报错", False, "没有抛异常")
except Exception as exc:
    check("对端断开后握手报错而非卡死", True)
printer.close()


print()
if FAILURES:
    print(f"!!! {len(FAILURES)} 项未通过：{FAILURES}")
    sys.exit(1)
print("全部通过。")
