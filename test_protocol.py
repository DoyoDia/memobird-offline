#!/usr/bin/env python3
"""
协议实现自检

对照 App 反编译代码里的逻辑，验证组包/解包/BMP 生成是否正确。
不需要连接真机，纯离线跑。
"""

import io
import struct
import sys

from PIL import Image

from memobird import protocol
from memobird.imaging import BMP_HEADER_SIZE, build_bmp, prepare, row_stride

FAILURES = []


def check(name, condition, detail=""):
    if condition:
        print(f"  [通过] {name}")
    else:
        print(f"  [失败] {name}  {detail}")
        FAILURES.append(name)


print("=== 帧结构 ===")

f = protocol.frame(protocol.Cmd.HANDSHAKE)
check("握手帧 = AA 01 00 01 <校验和>", f[:4] == b"\xaa\x01\x00\x01", f.hex(" "))
check("整帧校验和归零", sum(f) & 0xFF == 0, f"sum=0x{sum(f) & 0xFF:02X}")
check("握手帧总长 = 长度字段 + 4", len(f) == struct.unpack("<H", f[1:3])[0] + 4)

f = protocol.frame(0x04, b"\x0b\x02\x00\x05\x00")
check("带负载帧长度字段正确", struct.unpack("<H", f[1:3])[0] == 6, f.hex(" "))
check("带负载帧校验和归零", sum(f) & 0xFF == 0)

# 校验和算法：整帧相加应为 0
for cmd in (0x01, 0x03, 0x04, 0x0B):
    for payload in (b"", b"\x00", b"\xff" * 100, bytes(range(256))):
        fr = protocol.frame(cmd, payload)
        if sum(fr) & 0xFF != 0:
            check(f"校验和 cmd=0x{cmd:02X} len={len(payload)}", False)
            break
else:
    check("校验和算法在各种负载下都成立", True)


print("\n=== TLV ===")

t = protocol.tlv(0x08, b"abc")
check("TLV = 标签 + 2字节小端长度 + 值", t == b"\x08\x03\x00abc", t.hex(" "))

t = protocol.tlv(0x07, b"x" * 1000)
check("TLV 长度用小端", t[1:3] == struct.pack("<H", 1000), t[:4].hex(" "))


print("\n=== 打印指令 ===")

pkt = protocol.print_image_packet(b"\x01\x02", index=3, total=7)
check("图像包命令字为 0x04", pkt[3] == 0x04, hex(pkt[3]))
check("图像包校验和归零", sum(pkt) & 0xFF == 0)
payload = pkt[4:-1]
check("图像包负载顺序 总包数->当前包->图像数据",
      payload.startswith(b"\x0b\x02\x00\x07\x00" b"\x0c\x02\x00\x03\x00" b"\x08\x02\x00"),
      payload.hex(" "))

pkt = protocol.print_text_packet("你好".encode("gbk"), 1, 1, bold=True)
payload = pkt[4:-1]
check("文本包负载以总包数开头", payload.startswith(b"\x0b\x02\x00\x01\x00"), payload.hex(" "))
check("文本包含加粗 TLV(0x11)=01", b"\x11\x01\x00\x01" in payload, payload.hex(" "))
check("文本包含内容类型 TLV(0x0D)=00", b"\x0d\x01\x00\x00" in payload)
check("文本包含文本 TLV(0x07)", b"\x07\x04\x00" in payload, payload.hex(" "))

pkt = protocol.print_text_packet(b"x", 1, 1, underline=True)
check("下划线值为 0x82", b"\x10\x01\x00\x82" in pkt[4:-1])

pkt = protocol.print_qrcode_packet(b"https://example.com", 1, 1)
check("二维码内容类型 TLV(0x0D)=02", b"\x0d\x01\x00\x02" in pkt[4:-1])
check("二维码数据用 TLV(0x09)", b"\x09\x13\x00https" in pkt[4:-1])

pkt = protocol.print_icon_packet(47, 1, 1)
check("图标用 TLV(0x0A)", b"\x0a\x01\x00\x2f" in pkt[4:-1])

pkt = protocol.print_image_packet(b"z", 1, 1, long_picture=True, no_footer=True)
check("长图开关 TLV(0x16)", b"\x16\x01\x00\x00" in pkt[4:-1])
check("页尾开关 TLV(0x18)", b"\x18\x01\x00\x00" in pkt[4:-1])
pkt = protocol.print_image_packet(b"z", 1, 1)
check("开关关闭时整条 TLV 省略", b"\x16" not in pkt[4:-1] and b"\x18" not in pkt[4:-1])


print("\n=== 设置指令 ===")

f = protocol.cmd_set_density(9, new_interface=True)
check("新浓度接口用标签 0x19", f[4] == 0x19, hex(f[4]))
check("浓度值写入正确", f[7] == 9, hex(f[7]))
f = protocol.cmd_set_density(5)
check("老浓度接口用标签 0x02(默认)", f[4] == 0x02)
f = protocol.cmd_set_auto_shutdown(30)
check("自动关机用标签 0x13", f[4] == 0x13)
check("自动关机分钟数正确", f[7] == 30)


print("\n=== 分包 ===")

check("空数据 0 包", protocol.packet_count(b"") == 0)
check("1 字节 1 包", protocol.packet_count(b"x") == 1)
check("1024 字节 1 包", protocol.packet_count(b"x" * 1024) == 1)
check("1025 字节 2 包", protocol.packet_count(b"x" * 1025) == 2)
check("3000 字节 3 包", protocol.packet_count(b"x" * 3000) == 3)
parts = list(protocol.chunks(b"x" * 2500))
check("分片长度依次为 1024/1024/452",
      [len(p) for p in parts] == [1024, 1024, 452], str([len(p) for p in parts]))
check("唤醒块是 2 个 1024 字节全零",
      protocol.wakeup_packets() == [b"\x00" * 1024] * 2)


print("\n=== 响应解析 ===")

# 造一帧握手响应：版本=54, 浓度=5, LED=1, 电量原始值=80, 错误码=0, 关机=30
tlvs = (protocol.tlv(1, bytes([54])) + protocol.tlv(2, bytes([5]))
        + protocol.tlv(3, bytes([1])) + protocol.tlv(4, bytes([80]))
        + protocol.tlv(6, bytes([0])) + protocol.tlv(0x13, bytes([30])))
resp_frame = protocol.frame(protocol.Cmd.HANDSHAKE, tlvs)

frames, rest = protocol.parse_frames(resp_frame)
check("解出 1 帧", len(frames) == 1, str(len(frames)))
check("无剩余字节", rest == b"", rest.hex())
if frames:
    info = protocol.DeviceInfo(frames[0].tlvs())
    check("固件版本 5.4", info.version == "5.4", info.version)
    check("浓度 5", info.print_deep == 5)
    check("LED 开", info.led_on is True)
    check("自动关机 30", info.shutdown == 30)
    check("电量原始值 80 -> 73%", info.battery == 100 - (83 - 80) * 9, str(info.battery))

# 粘包 / 前面有垃圾字节
merged = b"\x99\x99" + resp_frame + resp_frame
frames, rest = protocol.parse_frames(merged)
check("跳过垃圾字节并解出 2 帧", len(frames) == 2, str(len(frames)))

# 半包：应该原样留在缓冲里等后续数据
frames, rest = protocol.parse_frames(resp_frame[:10])
check("半包不误判", len(frames) == 0 and len(rest) == 10, f"{len(frames)} {len(rest)}")


print("\n=== 打印宽度 ===")

check("GO Pro (706) = 384 点", protocol.print_width_for(706) == 384)
check("GO PRO C (712) = 384 点", protocol.print_width_for(712) == 384)
check("G4 (702) = 576 点", protocol.print_width_for(702) == 576)
check("G4HD (708) = 576 点", protocol.print_width_for(708) == 576)
check("TeenHD (728) = 576 点", protocol.print_width_for(728) == 576)


print("\n=== BMP 生成 ===")

check("384 宽的行跨度 = 48 字节", row_stride(384) == 48, str(row_stride(384)))
check("100 宽补齐到 16 字节", row_stride(100) == 16, str(row_stride(100)))

img = Image.new("RGB", (384, 10), (255, 255, 255))
bmp = build_bmp(img)
check("BMP 以 'BM' 开头", bmp[:2] == b"BM")
check("bfOffBits = 62", struct.unpack("<I", bmp[10:14])[0] == 62)
check("头部正好 62 字节", BMP_HEADER_SIZE == 62)
check("biBitCount = 1", struct.unpack("<H", bmp[28:30])[0] == 1)
check("biWidth = 384", struct.unpack("<i", bmp[18:22])[0] == 384)
check("biHeight 写正数(与 App 一致)", struct.unpack("<i", bmp[22:26])[0] == 10)
check("调色板 索引0=黑 索引1=白",
      bmp[54:62] == bytes([0, 0, 0, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF]), bmp[54:62].hex(" "))
check("总长 = 62 + 行跨度*高", len(bmp) == 62 + 48 * 10, str(len(bmp)))
check("bfSize 字段与实际一致", struct.unpack("<I", bmp[2:6])[0] == len(bmp),
      f"{struct.unpack('<I', bmp[2:6])[0]} vs {len(bmp)}")
check("全白图 -> 像素位全为 1", set(bmp[62:]) == {0xFF}, str(sorted(set(bmp[62:])))[:60])

img = Image.new("RGB", (384, 10), (0, 0, 0))
bmp = build_bmp(img)
check("全黑图 -> 像素位全为 0", set(bmp[62:]) == {0x00}, str(sorted(set(bmp[62:])))[:60])

# 补齐区必须是白色：宽度 10 -> 行跨度 4 字节 = 32 位
# 第 0~9 位是黑(0)，第 10~31 位是补齐的白(1)
#   字节0 = 位 0~7   全黑          -> 0x00
#   字节1 = 位 8~15  两黑六白      -> 0b00111111 = 0x3F
#   字节2/3 = 位 16~31 全白        -> 0xFF 0xFF
img = Image.new("RGB", (10, 1), (0, 0, 0))
bmp = build_bmp(img)
row = bmp[62:66]
check("行尾补齐填白", row == bytes([0x00, 0x3F, 0xFF, 0xFF]), row.hex(" "))

# MSB 优先：最左边的像素对应最高位
img = Image.new("RGB", (8, 1), (0, 0, 0))
img.putpixel((0, 0), (255, 255, 255))
bmp = build_bmp(img)
check("位序 MSB 优先", bmp[62] == 0x80, hex(bmp[62]))

# Pillow 应该能把生成的 BMP 读回来（结构合法性的独立验证）
img = Image.new("RGB", (384, 20), (255, 255, 255))
img.putpixel((5, 5), (0, 0, 0))
bmp = build_bmp(img)
try:
    reread = Image.open(io.BytesIO(bmp))
    reread.load()
    check("Pillow 能解析生成的 BMP", reread.size == (384, 20), str(reread.size))
except Exception as exc:
    check("Pillow 能解析生成的 BMP", False, str(exc))


print("\n=== 图像预处理 ===")

src = Image.new("RGB", (800, 400), (128, 128, 128))
out = prepare(src, 384)
check("缩放到打印宽度", out.width == 384, str(out.width))
check("等比缩放高度", out.height == 192, str(out.height))
check("输出只有纯黑纯白",
      set(out.convert("L").getdata()) <= {0, 255},
      str(sorted(set(out.convert("L").getdata()))[:5]))

rgba = Image.new("RGBA", (384, 10), (0, 0, 0, 0))
out = prepare(rgba, 384, dither=False)
check("透明背景铺白底", set(out.convert("L").getdata()) == {255},
      str(sorted(set(out.convert("L").getdata()))))


print()
if FAILURES:
    print(f"!!! {len(FAILURES)} 项未通过：{FAILURES}")
    sys.exit(1)
print("全部通过。")
